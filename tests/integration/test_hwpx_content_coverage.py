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
        content = (
            f"<p><run><ctrl><{location}><subList>{content}</subList>"
            f"</{location}></ctrl></run></p>"
        )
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
        "<p><run><equation><script>x = {-b +- sqrt {b^2-4ac}} over {2a}"
        "</script></equation></run></p>",
    )
    assert doc.paragraphs[0].text == "[수식: x = {-b +- sqrt {b^2-4ac}} over {2a}]"


@pytest.mark.parametrize(
    "content,display,script",
    [
        ("<script> x + y </script><t>preview</t>", "[수식: x + y]", " x + y "),
        ("<t>preview</t>", "[수식: preview]", ""),
        ("", "[수식]", ""),
    ],
)
def test_equation_display_preserves_only_stored_scripts_as_expressions(
    tmp_path, content, display, script
):
    doc = load(tmp_path, f"<p><run><equation>{content}</equation></run></p>")
    (run,) = doc.paragraphs[0].runs
    assert run.text == display
    assert run.semantic["expression"] == script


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
            '<!DOCTYPE sec [<!ENTITY a "expanded">]>'
            '<sec><p><run><t>&a;</t></run></p></sec>',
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
    from openhanji.converters.charts import chart_to_table

    assert not doc.tables
    table = chart_to_table(doc.charts[0])
    rows = [[cell.text for cell in row.cells] for row in table.rows]
    assert rows == [
        ["Series", "Category", "Value"],
        ["Revenue", "A", "10"],
        ["Revenue", "C", "30"],
    ]


@pytest.mark.parametrize("header", [0, 1])
@pytest.mark.parametrize("inline", [True, False])
def test_table_caption_preserved(tmp_path, header, inline):
    text = "<t>caption text</t>" if inline else ""
    title = "fallback" if inline else "caption text"
    note = paragraph(
        'source<deleteBegin Id="1" TcId="8"/> note<deleteEnd Id="1" TcId="8"/>'
    )
    content = (
        f'<tbl title="{title}"><caption><subList><p><run>{text}'
        f"<ctrl><footNote><subList>{note}</subList></footNote></ctrl>"
        f'</run></p></subList></caption><tr><tc header="{header}"><subList>'
        + paragraph("cell")
        + "</subList></tc></tr></tbl>"
    )
    doc = load(tmp_path, content, strict=True)
    before = doc.to_json(schema_version=2)
    separator = "" if inline else "\n"
    for view in ("final", "original", "all"):
        expected = "source" if view == "final" else "source note"
        assert doc.to_text(revision_view=view) == (
            f"caption text{separator}[footnote: {expected}]\ncell"
        )
        markdown = doc.to_markdown(revision_view=view)
        assert "fallback" not in markdown
        assert markdown.count("caption text") == markdown.count("source") == 1
        assert (
            markdown.index("caption text")
            < markdown.index(expected)
            < markdown.index("cell")
        )
        assert ("source note" in markdown) == (view != "final")
    assert doc.tables[0].caption == "caption text"
    assert doc.to_json(schema_version=2) == before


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
        '<p><run><ctrl><autoNum num="4"><autoNumFormat type="DIGIT" '
        'prefixChar="(" suffixChar=")"/></autoNum></ctrl>'
        '<t>note</t></run></p>',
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
            '<sec><p><run><t>before</t><chart chartIDRef="Chart/chart.xml"/>'
            '<t>after</t></run></p></sec>',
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


def test_uncached_chart_keeps_available_values_and_formulas_without_evaluation(
    tmp_path,
):
    path = tmp_path / "uncached.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><t>before</t><chart chartIDRef="Chart/chart.xml"/>'
            "<t>after</t></run></p></sec>",
        )
        archive.writestr(
            "Chart/chart.xml",
            "<chartSpace><chart><plotArea><scatterChart><ser>"
            "<xVal><numRef><f>1+2</f></numRef></xVal>"
            '<yVal><numLit><pt idx="4"><v>9</v></pt></numLit></yVal>'
            "</ser></scatterChart></plotArea></chart></chartSpace>",
        )
    doc = openhanji.open(path)
    data = doc.charts[0].data
    assert data["supported"] is False
    assert data["series"][0]["formulas"]["x"] == ["1+2"]
    assert data["series"][0]["x"] == {} and data["series"][0]["y"] == {"4": "9"}
    assert data["source_part"] == "Chart/chart.xml"
    assert doc.to_text() == "before\nafter"
    assert doc.report.status == "partial"


def test_repeated_uncached_charts_have_independent_formulas(tmp_path):
    path = tmp_path / "repeated.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run>"
            + '<chart chartIDRef="Chart/chart.xml"/>' * 2
            + "</run></p></sec>",
        )
        archive.writestr(
            "Chart/chart.xml",
            "<chartSpace><chart><plotArea><barChart>"
            "<ser><val><numRef><f>Sheet!A1</f></numRef></val></ser>"
            "</barChart></plotArea></chart></chartSpace>",
        )
    doc = openhanji.open(path)
    first, second = doc.charts
    first.data["series"][0]["formulas"]["values"].append("changed")
    assert second.data["series"][0]["formulas"]["values"] == ["Sheet!A1"]


def test_chart_metadata_expansion_has_a_byte_budget(tmp_path):
    from openhanji import ParseOptions, ResourceLimits
    from openhanji.exceptions import NotSupportedError

    path = tmp_path / "bounded.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run>"
            + '<chart chartIDRef="Chart/chart.xml"/>' * 20
            + "</run></p></sec>",
        )
        archive.writestr(
            "Chart/chart.xml",
            "<chartSpace><chart><plotArea><barChart><ser>"
            "<val><numRef><f>" + "A" * 500 + "</f></numRef></val>"
            "</ser></barChart></plotArea></chart></chartSpace>",
        )
    with zipfile.ZipFile(path) as archive:
        budget = sum(part.file_size for part in archive.infolist()) + 1000
    with pytest.raises(NotSupportedError, match="Chart metadata expansion"):
        openhanji.open(
            path, options=ParseOptions(limits=ResourceLimits(document_bytes=budget))
        )


def test_chart_part_aliases_never_select_between_case_colliding_parts(tmp_path):
    path = tmp_path / "ambiguous.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><t>body</t>"
            '<chart chartIDRef="Chart/CHART.xml"/></run></p></sec>',
        )
        archive.writestr("Chart/chart.xml", "<chartSpace/>")
        archive.writestr("Chart/Chart.xml", "<chartSpace/>")
    doc = openhanji.open(path)
    assert doc.to_text() == "body[chart]" and doc.report.status == "partial"
    with pytest.raises(openhanji.CorruptedFileError, match="Ambiguous HWPX part"):
        openhanji.open(path, strict=True)


def test_cached_chart_links_embedded_workbook_without_reading_or_evaluating_it(
    tmp_path,
):
    path = tmp_path / "workbook.hwpx"
    workbook = b"PK\x03\x04unchanged workbook bytes"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><chart chartIDRef="Chart/chart.xml"/></run></p></sec>',
        )
        archive.writestr(
            "Contents/content.hpf",
            "<package><manifest>"
            '<item id="workbook" href="../Data/book.xlsx" '
            'media-type="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet"/>'
            "</manifest></package>",
        )
        archive.writestr(
            "Chart/chart.xml",
            '<chartSpace xmlns:r="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships">'
            "<chart><plotArea><barChart><ser><cat><strLit>"
            '<pt idx="0"><v>A</v></pt></strLit></cat><val><numLit>'
            '<pt idx="0"><v>4</v></pt></numLit></val></ser>'
            "</barChart></plotArea></chart>"
            '<externalData r:id="r1"/></chartSpace>',
        )
        archive.writestr(
            "Chart/_rels/chart.xml.rels",
            '<Relationships><Relationship Id="r1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/package" '
            'Target="../Data/book.xlsx"/></Relationships>',
        )
        archive.writestr("Data/book.xlsx", workbook)
    doc = openhanji.open(path, strict=True)
    (source,) = doc.charts[0].data["workbooks"]
    assert source["status"] == "resolved" and source["part"] == "Data/book.xlsx"
    assert doc.charts[0].data["series"][0]["values"]["0"] == "4"
    (resource,) = openhanji.load_resources(path, with_references=True)
    assert resource.payload == workbook
    (reference,) = resource.references
    assert reference.object_type == "chart_workbook"
    assert reference.source_path == "Contents/section0.xml"
    assert reference.source_ref == "/sec/p[0]/run[0]/chart[0]"
    assert doc.charts[0].source_ref == reference.source_ref
    assert reference.reference_id == "Chart/chart.xml"
    assert reference.via_parts == ("Chart/chart.xml", "Chart/_rels/chart.xml.rels")


def test_cached_chart_retains_its_original_caption_geometry_and_source_locations(
    tmp_path,
):
    path = tmp_path / "captioned-chart.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run>"
            '<chart chartIDRef="Chart/chart.xml" id="original">'
            "<caption><subList><p><run><t>Source caption</t></run></p>"
            "</subList></caption>"
            '<sz width="900" height="300"/></chart></run></p></sec>',
        )
        archive.writestr(
            "Chart/chart.xml",
            "<chartSpace><chart><plotArea><barChart><ser>"
            '<cat><strLit><pt idx="0"><v>A</v></pt></strLit></cat>'
            '<val><numLit><pt idx="0"><v>4</v></pt></numLit></val>'
            "</ser></barChart></plotArea></chart></chartSpace>",
        )
    doc = openhanji.open(path, strict=True)
    chart = doc.charts[0]
    assert chart.source_ref == "/sec/p[0]/run[0]/chart[0]"
    assert chart.caption == "Source caption" and len(chart.caption_blocks) == 1
    assert chart.caption_blocks[0].source_ref.endswith(
        "/chart[0]/caption[0]/subList[0]/p[0]"
    )
    assert chart.data["source_object"]["attributes"]["id"] == "original"
    assert chart.data["source_object"]["geometry"]["size"] == {
        "width": 900,
        "height": 300,
    }


def test_malformed_chart_relationship_keeps_cached_values_and_strict_rejects(tmp_path):
    path = tmp_path / "malformed-relationship.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><chart chartIDRef="Chart/chart.xml"/></run></p></sec>',
        )
        archive.writestr(
            "Chart/chart.xml",
            "<chartSpace><chart><plotArea><barChart><ser>"
            '<cat><strLit><pt idx="0"><v>A</v></pt></strLit></cat>'
            '<val><numLit><pt idx="0"><v>4</v></pt></numLit></val>'
            '</ser></barChart></plotArea></chart><externalData id="r1"/></chartSpace>',
        )
        archive.writestr("Chart/_rels/chart.xml.rels", "<Relationships")
    doc = openhanji.open(path)
    assert doc.charts[0].data["series"][0]["values"] == {"0": "4"}
    assert doc.charts[0].data["workbooks"][0]["status"] == "malformed"
    assert doc.report.status == "partial"
    with pytest.raises(openhanji.CorruptedFileError, match="Malformed chart"):
        openhanji.open(path, strict=True)


@pytest.mark.parametrize(
    "shape,expected",
    list(
        zip(
            (
                "DIGIT CIRCLED_DIGIT ROMAN_CAPITAL ROMAN_SMALL "
                "LATIN_CAPITAL LATIN_SMALL "
                "CIRCLED_LATIN_CAPITAL CIRCLED_LATIN_SMALL HANGUL_SYLLABLE "
                "CIRCLED_HANGUL_SYLLABLE HANGUL_JAMO CIRCLED_HANGUL_JAMO "
                "HANGUL_PHONETIC IDEOGRAPH CIRCLED_IDEOGRAPH DECAGON_CIRCLE "
                "DECAGON_CIRCLE_HANJA SYMBOL USER_CHAR"
            ).split(),
            "3 ③ III iii C c Ⓒ ⓒ 다 ㉰ ㄷ ㉢ 삼 三 ㊂ 병 丙 ‡ ★★★".split(),
            strict=True,
        )
    ),
)
def test_stored_automatic_number_shapes(tmp_path, shape, expected):
    doc = load(
        tmp_path,
        '<p><run><ctrl><autoNum num="3"><autoNumFormat type="'
        + shape
        + '" prefixChar="(" suffixChar=")" userChar="★"/></autoNum></ctrl>'
        "<t>note</t></run></p>",
        strict=True,
    )
    assert doc.paragraphs[0].text == f"({expected})note"
    assert doc.to_text() == f"({expected})note"
    assert doc.to_markdown() == f"({expected})note"
    assert doc.report.status == "complete"


@pytest.mark.parametrize(
    "shape,user,number", [("SYMBOL", "", "40"), ("USER_CHAR", "😀", "5")]
)
def test_automatic_symbol_expansion_is_bounded(tmp_path, shape, user, number):
    content = (
        '<p><run><ctrl><autoNum num="'
        + number
        + '"><autoNumFormat type="'
        + shape
        + '" userChar="'
        + user
        + '"/></autoNum></ctrl></run></p>'
    )
    options = openhanji.ParseOptions(limits=openhanji.ResourceLimits(text_units=9))
    with pytest.raises(openhanji.NotSupportedError, match="label text unit limit"):
        load(tmp_path, content, options=options)


@pytest.mark.parametrize(
    "command,target",
    [
        (r"https\://example.com/a\;b;1;0;0;", "https://example.com/a;b"),
        ("?참조;0;0;0;", "#참조"),
        ("mailto:reader@example.com;2;0;0", "mailto:reader@example.com"),
    ],
)
def test_command_only_hyperlink_target(tmp_path, command, target):
    doc = load(
        tmp_path,
        '<p><run><ctrl><fieldBegin id="1" type="HYPERLINK"><parameters>'
        '<stringParam name="Command">' + command + "</stringParam>"
        "</parameters></fieldBegin></ctrl><t>display</t>"
        '<ctrl><fieldEnd beginIDRef="1"/></ctrl></run></p>',
    )
    assert next(r for r in doc.paragraphs[0].runs if r.text).href == target
    assert doc.to_text() == "display"


@pytest.mark.parametrize("depth", [0, 1, 2])
def test_drawing_page_controls_belong_to_section(tmp_path, depth):
    controls = (
        f"<header><subList>{paragraph('Title')}</subList></header>"
        f"<footer><subList>{paragraph('Page')}</subList></footer>"
    )
    content = (
        "<p><run><rect><drawText><subList><p><run>"
        f"<ctrl>{controls}</ctrl><t>Caption</t>"
        "</run></p></subList></drawText></rect></run></p>"
    )
    for _ in range(depth):
        content = f"<p><run>{table(content)}</run></p>"
    doc = load(tmp_path, content, strict=True)
    section = doc.sections[0]
    assert [p.text for p in section.headers] == ["Title"]
    assert [p.text for p in section.footers] == ["Page"]
    blocks = section.blocks
    for _ in range(depth):
        blocks = blocks[0].rows[0].cells[0].blocks
    assert [p.text for p in blocks[0].children] == ["Caption"]
    for output in (doc.to_text(), doc.to_markdown()):
        assert output.count("Title") == output.count("Page") == 1
