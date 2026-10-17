import json
import zipfile

import jsonschema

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
