"""Regression tests for parser fixes:
- para.text preserves leading/trailing whitespace from runs
- _has_text recurses into nested cell blocks
- stored formatting without inferred heading semantics
"""

import pathlib
import zipfile

import pytest

import openhanji
from openhanji.document import Cell, Document, Paragraph, ParagraphStyle, Row, Table

TEST_FILES = pathlib.Path(__file__).parent.parent / "test_files"
FONT_FIXTURE = TEST_FILES / "hwpx" / "sxa_font-heading-heuristics.hwpx"
BASIC = TEST_FILES / "hwpx" / "sxa_owpml-structure-coverage.hwpx"


class DescribeParaTextWhitespace:

    def it_preserves_leading_whitespace(self):
        doc = openhanji.open(FONT_FIXTURE)
        # " 앞에 공백이 있는 단락" has one leading space
        para = next(p for p in doc.paragraphs if "앞에 공백" in p.text)
        assert para.text.startswith(" ")

    def it_preserves_double_indent(self):
        doc = openhanji.open(FONT_FIXTURE)
        para = next(p for p in doc.paragraphs if "두 칸 들여쓰기" in p.text)
        assert para.text.startswith("  ")

    def it_matches_run_join(self):
        doc = openhanji.open(FONT_FIXTURE)
        for para in doc.paragraphs:
            joined = "".join(r.text for r in para.runs)
            assert para.text == joined, (
                f"para.text={para.text!r} != run join={joined!r}"
            )

    def it_does_not_strip_trailing_whitespace(self):
        doc = openhanji.open(BASIC)
        # this document has no trailing-space runs, but para.text must match run join
        for para in doc.paragraphs:
            joined = "".join(r.text for r in para.runs)
            assert para.text == joined


class DescribeStoredHeadingMetadata:

    def it_retains_large_font_text_as_body(self):
        doc = openhanji.open(FONT_FIXTURE)
        paragraph = next(p for p in doc.paragraphs if "대분류 제목" in p.text)
        assert paragraph.style == ParagraphStyle.BODY
        assert paragraph.runs[0].font_size is not None

    def it_retains_medium_font_text_as_body(self):
        doc = openhanji.open(FONT_FIXTURE)
        paragraph = next(p for p in doc.paragraphs if "중분류 제목" in p.text)
        assert paragraph.style == ParagraphStyle.BODY

    def it_preserves_all_unmarked_paragraphs_as_body(self):
        assert all(p.style == ParagraphStyle.BODY for p in openhanji.open(FONT_FIXTURE).paragraphs)

    def it_preserves_structural_outline_headings(self):
        assert any(p.style == ParagraphStyle.HEADING1 for p in openhanji.open(BASIC).paragraphs)

    def it_exports_unmarked_text_without_generated_heading_prefixes(self):
        md = openhanji.open(FONT_FIXTURE).to_markdown()
        assert "# 1. 대분류 제목" not in md
        assert "## 1.1 중분류 제목" not in md
        assert "1. 대분류 제목" in md


class DescribeHasTextRecursion:

    def it_does_not_warn_for_nested_table_only_document(self, caplog):
        import logging
        # Build a document whose only text is inside a nested table
        inner_cell = Cell(blocks=[Paragraph(text="내부 텍스트", index=0)])
        inner_table = Table(rows=[Row(cells=[inner_cell])], index=0)
        outer_cell = Cell(blocks=[inner_table])
        outer_table = Table(rows=[Row(cells=[outer_cell])], index=0)
        doc = Document(body=[outer_table])

        with caplog.at_level(logging.WARNING, logger="openhanji"):
            # Simulate what _parse_body does after walking
            from openhanji.parsers.hwpx import HwpxParser
            parser = HwpxParser()
            has_text = parser._has_text(doc.blocks)

        assert has_text is True

    def it_returns_false_for_truly_empty_document(self):
        from openhanji.parsers.hwpx import HwpxParser
        empty_cell = Cell(blocks=[])
        table = Table(rows=[Row(cells=[empty_cell])], index=0)
        doc = Document(body=[table])
        assert HwpxParser()._has_text(doc.blocks) is False

    def it_finds_text_in_paragraph_blocks_directly(self):
        from openhanji.parsers.hwpx import HwpxParser
        doc = Document(body=[Paragraph(text="hello", index=0)])
        assert HwpxParser()._has_text(doc.blocks) is True


# ---------------------------------------------------------------------------
# Parametrized heuristic coverage — inline XML, no document file
# ---------------------------------------------------------------------------

def _make_heuristic_hwpx(
    tmp_path: pathlib.Path,
    font_face: str,
    font_size_hwpunit: int,  # height in 1/100 pt (e.g. 1800 = 18pt)
    bold: bool,
    text: str,
    name: str = "para.hwpx",
) -> pathlib.Path:
    """Build a minimal HWPX whose single paragraph uses the given charPr."""
    bold_val = "1" if bold else "0"
    header = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"'
        ' version="1.5" secCnt="1">'
        '<hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/>'
        '<hh:refList>'
        '<hh:fontfaces itemCnt="1">'
        '<hh:fontface lang="HANGUL" fontCnt="1">'
        f'<hh:font id="0" face="{font_face}"/>'
        '</hh:fontface>'
        '</hh:fontfaces>'
        '<hh:charProperties itemCnt="1">'
        f'<hh:charPr id="0" height="{font_size_hwpunit}" bold="{bold_val}">'
        '<hh:fontRef hangul="0" latin="0"/>'
        '</hh:charPr>'
        '</hh:charProperties>'
        '<hh:paraProperties itemCnt="1">'
        '<hh:paraPr id="0"/>'
        '</hh:paraProperties>'
        '<hh:styles itemCnt="0"/>'
        '</hh:refList>'
        '</hh:head>'
    )
    section = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
        ' xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
        '<hp:p paraPrIDRef="0">'
        '<hp:run charPrIDRef="0">'
        f'<hp:t>{text}</hp:t>'
        '</hp:run>'
        '</hp:p>'
        '</hs:sec>'
    )
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Contents/header.xml", header)
        zf.writestr("Contents/section0.xml", section)
    return path


class DescribeFormattingWithoutHeadingInference:
    @pytest.mark.parametrize(
        ("font_face", "size_pt", "bold", "text", "expected"),
        [
            ("HY헤드라인M", 20, False, "제목",        ParagraphStyle.BODY),
            ("HY헤드라인M", 18, False, "제목",        ParagraphStyle.BODY),
            ("HY헤드라인M", 16, False, "제목",        ParagraphStyle.BODY),
            ("HY헤드라인M", 15, False, "제목",        ParagraphStyle.BODY),
            ("HY헤드라인M", 13, False, "소제목",      ParagraphStyle.BODY),
            ("HY헤드라인M", 12, False, "소소제목",    ParagraphStyle.BODY),
            ("HY헤드라인M", 10, False, "본문 주석",   ParagraphStyle.BODY),
            ("맑은 고딕",   18, True,  "굵은 제목",   ParagraphStyle.BODY),
            ("맑은 고딕",   16, True,  "굵은 부제목", ParagraphStyle.BODY),
            ("맑은 고딕",   18, False, "큰 본문",     ParagraphStyle.BODY),
            ("맑은 고딕",   16, False, "큰 본문",     ParagraphStyle.BODY),
            ("HY헤드라인M", 11, True,  "작은 주석",   ParagraphStyle.BODY),
            ("맑은 고딕",   10, True,  "기본 본문",   ParagraphStyle.BODY),
            ("HY헤드라인M", 18, False, "가" * 121,   ParagraphStyle.BODY),
            ("맑은 고딕",   18, True,  "나" * 121,   ParagraphStyle.BODY),
        ],
    )
    def it_classifies_correctly(
        self,
        tmp_path: pathlib.Path,
        font_face: str,
        size_pt: float,
        bold: bool,
        text: str,
        expected: ParagraphStyle,
    ) -> None:
        path = _make_heuristic_hwpx(
            tmp_path,
            font_face=font_face,
            font_size_hwpunit=int(size_pt * 100),
            bold=bold,
            text=text,
        )
        doc = openhanji.open(path)
        assert len(doc.paragraphs) == 1
        assert doc.paragraphs[0].style == expected, (
            f"font={font_face!r} size={size_pt}pt bold={bold} "
            f"text={text[:20]!r} → got {doc.paragraphs[0].style}, want {expected}"
        )
