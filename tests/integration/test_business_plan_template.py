"""Integration tests for business-plan-template.hwpx."""

import json
import pathlib

import pytest

import openhanji
from openhanji.document import ParagraphStyle

FIXTURE = (
    pathlib.Path(__file__).parent.parent
    / "test_files" / "hwpx" / "lab_business-plan-template.hwpx"
)


@pytest.fixture(scope="module")
def doc():
    return openhanji.open(FIXTURE)


@pytest.fixture(scope="module")
def doc_with_images():
    return openhanji.open(FIXTURE, with_images=True)


class DescribeStructure:

    def it_parses_without_error(self, doc):
        from openhanji.document import Document
        assert isinstance(doc, Document)

    def it_has_38_paragraphs(self, doc):
        assert len(doc.paragraphs) == 38

    def it_has_67_tables_including_xml_and_ole_chart_data(self, doc):
        assert len(doc.tables) == 67

    def it_has_106_blocks(self, doc):
        assert len(doc.blocks) == 106

    def it_has_one_image(self, doc):
        assert len(doc.images) == 1

    def it_block_indices_are_sequential(self, doc):
        assert [b.index for b in doc.blocks] == list(range(len(doc.blocks)))

    def it_has_header(self, doc):
        assert len(doc.headers) == 1

    def it_has_footer(self, doc):
        assert len(doc.footers) == 1


class DescribeHeadings:

    def it_retains_32_source_outline_headings(self, doc):
        headings = [p for p in doc.paragraphs if p.style != ParagraphStyle.BODY]
        assert len(headings) == 32

    def it_retains_source_heading_levels(self, doc):
        styles = {p.style for p in doc.paragraphs if p.style != ParagraphStyle.BODY}
        assert ParagraphStyle.HEADING3 in styles
        assert ParagraphStyle.HEADING2 in styles

    def it_has_korean_text(self, doc):
        import re
        ko = re.compile(r"[가-힣]")
        all_text = " ".join(p.text for p in doc.paragraphs)
        assert ko.search(all_text)


class DescribeRunTextInvariant:

    def it_holds_for_all_paragraphs(self, doc):
        for para in doc.paragraphs:
            if para.runs:
                assert para.text == "".join(r.text for r in para.runs)

    def it_holds_for_all_cell_paragraphs(self, doc):
        from openhanji.document import Paragraph
        for tbl in doc.tables:
            for row in tbl.rows:
                for cell in row.cells:
                    for block in cell.blocks:
                        if isinstance(block, Paragraph) and block.runs:
                            assert block.text == "".join(r.text for r in block.runs)


class DescribeImages:

    def it_default_image_has_no_data(self, doc):
        assert all(img.data is None for img in doc.images)

    def it_with_images_loads_binary(self, doc_with_images):
        assert any(img.data is not None for img in doc_with_images.images)

    def it_with_images_data_is_bytes(self, doc_with_images):
        for img in doc_with_images.images:
            if img.data is not None:
                assert isinstance(img.data, bytes)

    def it_with_images_emits_data_uri_in_markdown(self, doc_with_images):
        md = doc_with_images.to_markdown()
        assert "data:" in md and "base64," in md


class DescribeOutputFormats:

    def it_to_json_flat_body_length_matches_blocks(self, doc):
        data = json.loads(doc.to_json())
        assert len(data["body"]) == len(doc.blocks)

    def it_to_json_structured_sections_blocks_sum_matches(self, doc):
        data = json.loads(doc.to_json(mode="structured"))
        total = sum(len(s["blocks"]) for s in data["sections"])
        assert total == len(doc.blocks)

    def it_to_markdown_is_non_empty(self, doc):
        assert doc.to_markdown().strip()

    def it_to_markdown_has_hash_headings(self, doc):
        assert any(line.startswith("#") for line in doc.to_markdown().splitlines())

    def it_to_text_is_non_empty(self, doc):
        assert doc.to_text().strip()


class DescribeStrictMode:

    def it_reads_recognized_embedded_charts_in_strict_mode(self):
        assert openhanji.open(FIXTURE, strict=True).report.status == "complete"

    def it_preserves_each_xml_and_ole_chart_occurrence_in_default_mode(self):
        doc = openhanji.open(FIXTURE)
        charts = [t for t in doc.tables if (t.caption or "").startswith("Chart data")]
        assert len(charts) == 6
        assert len({t.source_ref for t in charts}) == 6
        caches = {"xml": [], "ole": []}
        for table in charts:
            data = table.semantic
            kind = "ole" if "/OOXMLChartContents" in data["source_part"] else "xml"
            caches[kind].append(json.dumps(
                {key: data[key] for key in ("chart_type", "title", "series")},
                sort_keys=True,
            ))
        assert len(caches["ole"]) == len(caches["xml"]) == 3
        assert sorted(caches["ole"]) == sorted(caches["xml"])
        assert charts[0].rows[1].cells[0].text == "매출"
        assert charts[0].rows[1].cells[2].text == "55000"


class DescribeHeadingDetection:

    def it_none_mode_produces_no_headings(self):
        doc = openhanji.open(FIXTURE, heading_detection="none")
        assert all(p.style == ParagraphStyle.BODY for p in doc.paragraphs)

    def it_none_mode_block_count_unchanged(self):
        assert len(openhanji.open(FIXTURE).blocks) == len(
            openhanji.open(FIXTURE, heading_detection="none").blocks
        )

    def it_structural_mode_headings_leq_auto(self):
        auto = sum(
            1 for p in openhanji.open(FIXTURE).paragraphs
            if p.style != ParagraphStyle.BODY
        )
        struct = sum(
            1 for p in openhanji.open(
                FIXTURE, heading_detection="structural"
            ).paragraphs
            if p.style != ParagraphStyle.BODY
        )
        assert struct <= auto
