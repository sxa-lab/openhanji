"""Synthetic coverage for structured controls and independently scoped fields."""

import zipfile

import pytest

import openhanji
from openhanji.document import ImageRef, Paragraph, Table, flatten_drawings


def paragraph(text):
    return f"<p><run><t>{text}</t></run></p>"


def table(content):
    return f"<tbl><tr><tc><subList>{content}</subList></tc></tr></tbl>"


def load(tmp_path, content, **options):
    path = tmp_path / "coverage.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml", f"<sec>{content}</sec>")
    return openhanji.open(path, **options)


@pytest.mark.parametrize("location", ["body", "cell", "header", "footer"])
def test_drawing_keeps_nested_blocks(tmp_path, location):
    content = (
        "<p><run><t>before</t><container><rect><drawText><subList>"
        + paragraph("box first")
        + table(paragraph("inner cell"))
        + '<p><run><pic caption="figure"/></run></p>'
        + paragraph("box last")
        + "</subList></drawText></rect></container><t>after</t></run></p>"
    )
    if location == "cell":
        content = table(content)
    elif location in ("header", "footer"):
        content = f"<p><run><ctrl><{location}><subList>{content}</subList></{location}></ctrl></run></p>"
    doc = load(tmp_path, content)
    section = doc.sections[0]
    blocks = section.blocks
    if location == "cell":
        blocks = blocks[0].rows[0].cells[0].blocks
    elif location in ("header", "footer"):
        blocks = getattr(section, location + "s")
    blocks = list(flatten_drawings(blocks))
    assert [type(b) for b in blocks] == [
        Paragraph,
        Paragraph,
        Table,
        ImageRef,
        Paragraph,
        Paragraph,
    ]
    assert [b.text for b in blocks if isinstance(b, Paragraph)] == [
        "before",
        "box first",
        "box last",
        "after",
    ]
    assert blocks[2].rows[0].cells[0].paragraphs[0].text == "inner cell"


BEGIN = (
    '<ctrl><fieldBegin type="HYPERLINK" id="link"><parameters>'
    '<stringParam name="Path">https://example.com</stringParam>'
    "</parameters></fieldBegin></ctrl>"
)
END = '<ctrl><fieldEnd beginIDRef="link"/></ctrl>'


def test_link_continues_across_paragraphs_without_leaking_into_cells(tmp_path):
    doc = load(
        tmp_path,
        "<p><run>"
        + BEGIN
        + "<t>first</t></run></p>"
        + table(paragraph("cell"))
        + "<p><run><t>second</t>"
        + END
        + "<t>plain</t></run></p>",
    )
    assert (
        next(r for r in doc.paragraphs[0].runs if r.text).href == "https://example.com"
    )
    assert doc.paragraphs[1].runs[0].href == "https://example.com"
    assert doc.paragraphs[1].runs[-1].href is None
    assert doc.tables[0].rows[0].cells[0].paragraphs[0].runs[0].href is None


def test_equation_script_is_preserved(tmp_path):
    doc = load(
        tmp_path,
        "<p><run><equation><script>x = {-b +- sqrt {b^2-4ac}} over {2a}</script></equation></run></p>",
    )
    assert doc.paragraphs[0].text == "[수식: x = {-b +- sqrt {b^2-4ac}} over {2a}]"


def test_hancom_note_spelling_inside_ctrl_preserves_tables(tmp_path):
    doc = load(
        tmp_path,
        '<p><run><t>body</t><ctrl><footNote number="1">'
        "<subList>"
        + paragraph("note text")
        + table(paragraph("note cell"))
        + "</subList></footNote></ctrl></run></p>",
    )
    assert "note text" in doc.to_text()
    assert "note cell" in doc.to_text()
    assert len(list(doc.iter_tables())) == 1
    assert doc.paragraphs[0].runs[1].semantic["type"] == "footnote"


def test_header_body_footer_images_have_distinct_ids(tmp_path):
    image = '<p><run><pic caption="picture"/></run></p>'
    doc = load(
        tmp_path,
        "<header><subList>"
        + image
        + "</subList></header>"
        + image
        + "<footer><subList>"
        + image
        + "</subList></footer>",
    )
    section = doc.sections[0]
    images = section.headers + section.blocks + section.footers
    assert len({image.image_seq for image in images}) == 3


def test_cell_link_scope_is_independent_of_next_cell(tmp_path):
    first = "<p><run>" + BEGIN + "<t>one</t></run></p>" + paragraph("two")
    doc = load(
        tmp_path,
        "<tbl><tr><tc>" + first + "</tc><tc>" + paragraph("three") + "</tc></tr></tbl>",
    )
    cells = doc.tables[0].rows[0].cells
    assert all(
        next(r for r in p.runs if r.text).href == "https://example.com"
        for p in cells[0].paragraphs
    )
    assert cells[1].paragraphs[0].runs[0].href is None


@pytest.mark.parametrize("strict", [False, True])
def test_zip_expansion_limit(tmp_path, strict):
    options = openhanji.ParseOptions(limits=openhanji.ResourceLimits(part_bytes=32))
    with pytest.raises(openhanji.NotSupportedError, match="part byte limit"):
        load(tmp_path, paragraph("a" * 100), strict=strict, options=options)


def test_xml_depth_limit(tmp_path):
    with pytest.raises(openhanji.NotSupportedError, match="XML depth"):
        load(tmp_path, "<wrap>" * 130 + paragraph("deep") + "</wrap>" * 130)


def test_embedded_object_is_reported(tmp_path, caplog):
    doc = load(tmp_path, "<p><run><ole/></run></p>")
    assert "[embedded object]" in doc.to_text()
    assert "ole" in caplog.text
    with pytest.raises(openhanji.UnknownRecordError, match="ole"):
        load(tmp_path, "<p><run><ole/></run></p>", strict=True)


def test_document_type_declaration_rejected(tmp_path):
    path = tmp_path / "doctype.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<!DOCTYPE sec [<!ENTITY a "expanded">]><sec><p><run><t>&a;</t></run></p></sec>',
        )
    with pytest.raises(openhanji.NotSupportedError, match="DTD"):
        openhanji.open(path)


def test_cached_chart_values_preserve_sparse_point_indexes(tmp_path):
    path = tmp_path / "chart.hwpx"
    chart = (
        "<chartSpace><chart><plotArea><barChart><ser>"
        "<tx><v>Revenue</v></tx><cat><strLit>"
        '<pt idx="0"><v>A</v></pt><pt idx="2"><v>C</v></pt>'
        "</strLit></cat><val><numLit>"
        '<pt idx="0"><v>10</v></pt><pt idx="2"><v>30</v></pt>'
        "</numLit></val></ser></barChart></plotArea></chart></chartSpace>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><chart chartIDRef="Chart/chart1.xml"/></run></p></sec>',
        )
        archive.writestr("Chart/chart1.xml", chart)
    doc = openhanji.open(path, strict=True)
    rows = [[cell.text for cell in row.cells] for row in doc.tables[0].rows]
    assert rows == [
        ["Series", "Category", "Value"],
        ["Revenue", "A", "10"],
        ["Revenue", "C", "30"],
    ]


def test_table_caption_preserved(tmp_path):
    content = table(paragraph("cell")).replace(
        "</tbl>",
        "<caption><subList>" + paragraph("caption text") + "</subList></caption></tbl>",
    )
    doc = load(tmp_path, content)
    assert doc.tables[0].caption == "caption text"
    assert "caption text" in doc.to_markdown()
    assert "caption text" in doc.to_text()


def test_header_table_survives_every_exporter(tmp_path):
    doc = load(
        tmp_path,
        "<header><subList>"
        + table(paragraph("header cell"))
        + "</subList></header>"
        + paragraph("body"),
    )
    for output in (
        doc.to_text(),
        doc.to_markdown(),
        doc.to_json(mode="flat"),
        doc.to_json(mode="structured"),
    ):
        assert "header cell" in output


def test_automatic_decimal_number_preserves_suffix(tmp_path):
    doc = load(
        tmp_path,
        '<p><run><ctrl><autoNum num="4"><autoNumFormat type="DIGIT" prefixChar="(" suffixChar=")"/></autoNum></ctrl><t>note</t></run></p>',
    )
    assert doc.paragraphs[0].text == "(4)note"


@pytest.mark.parametrize("span", ["0", "-1", "not-a-number"])
def test_invalid_cell_span_is_corruption(tmp_path, span):
    content = (
        '<tbl><tr><tc><cellSpan colSpan="'
        + span
        + '"/>'
        + paragraph("cell")
        + "</tc></tr></tbl>"
    )
    with pytest.raises(openhanji.CorruptedFileError):
        load(tmp_path, content)


def test_malformed_chart_does_not_discard_surrounding_text(tmp_path):
    path = tmp_path / "bad-chart.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><t>before</t><chart chartIDRef="Chart/chart.xml"/><t>after</t></run></p></sec>',
        )
        archive.writestr("Chart/chart.xml", "<bad")
    doc = openhanji.open(path)
    assert "before" in doc.to_text() and "after" in doc.to_text()
    with pytest.raises(openhanji.CorruptedFileError):
        openhanji.open(path, strict=True)


@pytest.mark.parametrize(
    "name",
    [
        "lab_business-plan-template.hwpx",
        "lab_cv-headings-lists-equation-footer.hwpx",
        "lab_fax-hancom.hwpx",
        "lab_marketing-plan.hwpx",
        "lab_service-proposal.hwpx",
        "sxa_business-plan-90p-19tbl-7img.hwpx",
        "sxa_font-heading-heuristics.hwpx",
        "sxa_header-footer-ctrl.hwpx",
        "sxa_hyperlink-field.hwpx",
        "sxa_owpml-structure-coverage.hwpx",
    ],
)
def test_source_text_nodes_appear_in_plain_text(name):
    # Content-presence check, independent of block counts or parser helpers.
    # This does not establish occurrence counts or visual reading order.
    import re
    import xml.etree.ElementTree as ET
    from pathlib import Path

    path = Path(__file__).parents[1] / "test_files" / "hwpx" / name
    text = re.sub(r"\s+", "", openhanji.open(path).to_text())
    with zipfile.ZipFile(path) as archive:
        for part in archive.namelist():
            if not part.startswith("Contents/section") or not part.endswith(".xml"):
                continue
            for elem in ET.fromstring(archive.read(part)).iter():
                if elem.tag.rsplit("}", 1)[-1] == "t":
                    source = re.sub(r"\s+", "", "".join(elem.itertext()))
                    if source:
                        assert source in text
