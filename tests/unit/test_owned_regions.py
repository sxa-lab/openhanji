import json
import zipfile

import jsonschema
import pytest

import openhanji
from openhanji.document import Document, ImageRef, Paragraph, Run
from tests.unit.test_rich_document import SCHEMA


def load(tmp_path, xml):
    path = tmp_path / "regions.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml", "<sec>" + xml + "</sec>")
    return openhanji.open(path)


def test_note_owns_table_in_schema_and_markdown(tmp_path):
    doc = load(
        tmp_path,
        '<p><run><t>body</t><ctrl><footNote number="1">'
        "<subList><tbl><tr><tc><p><run><t>cell</t></run></p></tc></tr>"
        "</tbl></subList></footNote></ctrl></run></p>",
    )
    assert doc.tables == []
    assert len(list(doc.iter_tables())) == 1
    data = json.loads(doc.to_json(schema_version=2))
    jsonschema.validate(data, SCHEMA)
    parent, table, cell = data["nodes"]
    assert table["parent_id"] == parent["id"]
    assert table["id"] in parent["runs"][1]["children"]
    assert cell["parent_id"] == table["id"]
    assert doc.to_text().count("cell") == 1
    assert '<aside data-type="footnote"><table>' in doc.to_markdown()


def test_caption_owns_nested_table(tmp_path):
    doc = load(
        tmp_path,
        "<tbl><caption><subList><tbl><tr><tc><p><run>"
        "<t>caption cell</t></run></p></tc></tr></tbl></subList></caption>"
        "<tr><tc><p><run><t>body cell</t></run></p></tc></tr></tbl>",
    )
    assert len(list(doc.iter_tables())) == 2
    data = json.loads(doc.to_json(schema_version=2))
    jsonschema.validate(data, SCHEMA)
    assert data["nodes"][0]["caption_children"] == [data["nodes"][1]["id"]]
    assert "<caption><table>" in doc.to_markdown()
    assert doc.report.status == "complete"


def test_recursive_images_include_note_content():
    image = ImageRef(data=b"image", format="png")
    doc = Document(
        body=[
            Paragraph(
                text="note",
                runs=[
                    Run(
                        text="note",
                        semantic={"type": "footnote"},
                        children=[image],
                    )
                ],
            )
        ]
    )
    assert list(doc.iter_images()) == [image]
    assert len(list(doc.walk())) == 2


def test_repeat_header_does_not_invent_header_cells(tmp_path):
    doc = load(
        tmp_path,
        '<tbl repeatHeader="1"><tr><tc header="0"><p><run>'
        "<t>form label</t></run></p></tc></tr></tbl>",
    )
    table = doc.tables[0]
    assert table.repeat_header is True
    assert table.header_rows == ()
    assert table.rows[0].cells[0].is_header is False
    assert "<th>" not in doc.to_markdown()
    assert "<td><p>form label</p></td>" in doc.to_markdown()


def test_mixed_title_cells_render_individually(tmp_path):
    doc = load(
        tmp_path,
        '<tbl><tr><tc header="1"><p><run><t>label</t></run></p>'
        '</tc><tc header="0"><p><run><t>value</t></run></p></tc></tr></tbl>',
    )
    assert doc.tables[0].header_rows == ()
    assert "<th><p>label</p></th>" in doc.to_markdown()
    assert "<td><p>value</p></td>" in doc.to_markdown()


def test_note_source_contains_owned_body_without_generated_labels(tmp_path):
    doc = load(
        tmp_path,
        '<p><run><t>body</t><ctrl><footNote number="1"><subList>'
        "<p><run><t>note text</t></run></p></subList></footNote></ctrl></run></p>",
    )
    assert doc.paragraphs[0].text == "body"
    note = doc.paragraphs[0].runs[1]
    assert note.text == ""
    assert note.children[0].text == "note text"
    before = doc.to_json(schema_version=2)
    for view in ("all", "final", "original"):
        assert doc.to_text(revision_view=view) == "body[footnote: note text]"
        assert doc.to_markdown(revision_view=view).count("note text") == 1
    assert doc.to_json(schema_version=2) == before
    data = json.loads(before)
    assert data["nodes"][0]["text"] == "body"
    assert "[footnote:" not in before


def test_note_only_header_retains_its_owned_content(tmp_path):
    doc = load(
        tmp_path,
        "<header><subList><p><run><ctrl><footNote><subList>"
        "<p><run><t>header note</t></run></p></subList></footNote>"
        "</ctrl></run></p></subList></header>",
    )
    assert len(doc.headers) == 1
    assert doc.headers[0].text == ""
    assert doc.headers[0].runs[0].children[0].text == "header note"
    assert doc.to_text().count("header note") == 1
    assert doc.to_markdown().count("header note") == 1


def test_empty_and_whitespace_paragraphs_preserve_source_order_and_formatting(tmp_path):
    doc = load(
        tmp_path,
        "<p/><p><run><t> </t></run></p><p><run><t>body</t></run></p>"
        "<p><run><t>trailing</t></run><run><t>  </t></run></p>",
    )
    assert [p.text for p in doc.paragraphs] == ["", " ", "body", "trailing  "]
    assert [run.text for run in doc.paragraphs[-1].runs] == ["trailing", "  "]
    assert len(list(doc.walk())) == 4
    assert [n["text"] for n in json.loads(doc.to_json(schema_version=2))["nodes"]] == [
        "",
        " ",
        "body",
        "trailing  ",
    ]


@pytest.mark.parametrize(
    "placement,owner,expected",
    [
        ("between", "section/p[1]", "leftright\n[Image: caption]"),
        ("between", "section/p[2]", "left\n[Image: caption]\nright"),
        ("leading", "section/p[1]", "left\n[Image: caption]"),
        ("leading", "section/p[2]", "[Image: caption]\nleft"),
        ("between", None, "leftright\n[Image: caption]"),
    ],
)
def test_floating_content_respects_explicit_paragraph_owner(placement, owner, expected):
    anchor = {"inline": False}
    if owner is not None:
        anchor["paragraph_source_ref"] = owner
    image = ImageRef(
        caption="caption", source_ref="section/p[1]/pic[1]", geometry={"anchor": anchor}
    )
    first = Paragraph(text="left", source_ref="section/p[1]")
    body = (
        [image, first]
        if placement == "leading"
        else [first, image, Paragraph(text="right", source_ref="section/p[1]")]
    )
    doc = Document(body=body)
    before = doc.to_json(schema_version=2)
    assert doc.to_text() == expected
    assert doc.to_json(schema_version=2) == before
