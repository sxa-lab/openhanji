import json
from importlib.resources import files

import jsonschema
import pytest

from openhanji.document import (
    Cell,
    Document,
    Drawing,
    ImageRef,
    Paragraph,
    Row,
    Run,
    Section,
    Table,
)


def example():
    image = ImageRef(data=b"payload", format="png")
    table = Table(rows=[Row(cells=[Cell(blocks=[Paragraph("cell")])])])
    inner = Drawing(kind="textbox", children=[Paragraph("box"), table])
    group = Drawing(
        kind="group",
        children=[image, inner],
        caption_blocks=[Paragraph("caption")],
        width=10,
        height=20,
        source_ref="record42",
        source_properties={"native_type": "$con"},
    )
    return Document(
        sections=[
            Section(
                blocks=[Paragraph("before"), group, Paragraph("after")],
                source_path="BodyText/Section0",
            )
        ]
    )


def test_legacy_projections_flatten_groups_without_flattening_cells():
    doc = example()
    assert [p.text for p in doc.paragraphs] == ["before", "box", "caption", "after"]
    assert len(doc.tables) == 1 and len(doc.images) == 1
    assert [p.text for p in doc.sections[0].paragraphs] == [
        "before",
        "box",
        "caption",
        "after",
    ]
    for mode in ("flat", "structured"):
        with pytest.warns(DeprecationWarning):
            data = json.loads(doc.to_json(mode=mode))
        blocks = data["body"] if mode == "flat" else data["sections"][0]["blocks"]
        assert [block["type"] for block in blocks] == [
            "paragraph",
            "image",
            "paragraph",
            "table",
            "paragraph",
            "paragraph",
        ]
    cell = Cell(blocks=[Drawing(children=[Paragraph("inside"), ImageRef(), Table()])])
    assert cell.text == "inside"
    assert len(cell.paragraphs) == len(cell.tables) == len(cell.images) == 1
    assert [b["type"] for b in cell.to_dict()["blocks"]] == [
        "paragraph",
        "image",
        "table",
    ]


def test_rich_drawing_owns_children_captions_and_resources():
    doc = example()
    data = json.loads(doc.to_json(schema_version=2))
    schema = json.loads(
        files("openhanji").joinpath("schemas/document-v2.schema.json").read_text()
    )
    jsonschema.Draft202012Validator(schema).validate(data)
    group = next(node for node in data["nodes"] if node.get("kind") == "group")
    assert group["source"]["location"] == "record42"
    assert len(group["children"]) == 2 and len(group["caption_children"]) == 1
    owned = {node["id"]: node for node in data["nodes"]}
    assert all(
        owned[node_id]["parent_id"] == group["id"]
        for node_id in group["children"] + group["caption_children"]
    )
    assert len(list(doc.iter_images())) == 1 and len(list(doc.iter_tables())) == 1
    assert len(data["resources"]) == 1
    assert (
        sum(
            isinstance(visit.node, Paragraph) and visit.node.text == "cell"
            for visit in doc.walk()
        )
        == 1
    )


def test_empty_shape_survives_rich_model_only():
    doc = Document(
        body=[Drawing(kind="shape", source_properties={"native_type": "$rec"})]
    )
    assert doc.blocks == []
    assert len(list(doc.walk())) == 1
    assert json.loads(doc.to_json(schema_version=2))["nodes"][0]["kind"] == "shape"


@pytest.mark.parametrize("cycle", [False, True])
def test_shared_owner_or_cycle_rejected(cycle):
    group = Drawing()
    group.children = [group] if cycle else [Paragraph("same")]
    doc = Document(body=[group] if cycle else [group, Drawing(children=group.children)])
    with pytest.raises(ValueError, match="multiple owners or a cycle"):
        list(doc.walk())


def test_revision_projection_recurses_through_drawings_and_captions():
    changed = Paragraph(
        text="oldnew",
        runs=[
            Run("old", revision={"ranges": [{"kind": "delete"}]}),
            Run("new", revision={"ranges": [{"kind": "insert"}]}),
        ],
    )
    group = Drawing(children=[changed], caption_blocks=[Paragraph("caption")])
    doc = Document(body=[group])
    final = doc._revision_projection("final")
    original = doc._revision_projection("original")
    assert [p.text for p in final.paragraphs] == ["new", "caption"]
    assert [p.text for p in original.paragraphs] == ["old", "caption"]
    assert isinstance(final.sections[0].blocks[0], Drawing)
    assert changed.text == "oldnew"


def test_header_and_cell_drawings_retain_regional_ownership():
    header = Drawing(children=[Paragraph("header")])
    cell_group = Drawing(children=[Paragraph("cell")])
    doc = Document(
        sections=[
            Section(
                headers=[header],
                blocks=[Table(rows=[Row(cells=[Cell(blocks=[cell_group])])])],
            )
        ]
    )
    assert [p.text for p in doc.headers] == ["header"]
    assert doc.paragraphs == []
    assert doc.sections[0].to_dict()["headers"][0]["text"] == "header"
    paths = [visit.node_id for visit in doc.walk() if isinstance(visit.node, Drawing)]
    assert paths == ["sections/0/headers/0", "sections/0/blocks/0/rows/0/cells/0/0"]


def test_drawing_caption_revisions_are_projected():
    caption = Paragraph(
        text="deletedkept",
        runs=[Run("deleted", revision={"ranges": [{"kind": "delete"}]}), Run("kept")],
    )
    doc = Document(body=[Drawing(caption_blocks=[caption])])
    projected = doc._revision_projection("final")
    group = projected.sections[0].blocks[0]
    assert isinstance(group, Drawing)
    assert group.caption_blocks[0].text == "kept"
    assert caption.text == "deletedkept"
