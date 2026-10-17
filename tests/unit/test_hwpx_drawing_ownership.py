"""Native HWPX drawing ownership, separate captions and legacy projections."""

import io
import json
import zipfile

import pytest

import openhanji
from openhanji.document import Drawing, ImageRef, Paragraph, Table, flatten_drawings


def p(text):
    return f"<p><run><t>{text}</t></run></p>"


def load(content):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("Contents/section0.xml", f"<sec>{content}</sec>")
    return openhanji.open(data.getvalue(), strict=True)


GROUP = (
    '<container id="group"><sz width="7200" height="3600"/>'
    '<rect id="box"><sz width="1200" height="600"/><drawText><subList>'
    + p("box first")
    + "<tbl><tr><tc><subList>"
    + p("cell")
    + "</subList></tc></tr></tbl>"
    + '<p><run><pic><img binaryItemIDRef="image1"/></pic></run></p>'
    + p("box last")
    + "</subList></drawText><caption><subList>"
    + p("box caption")
    + "</subList></caption></rect>"
    + "<gso><drawText><subList>"
    + p("second shape")
    + "</subList></drawText></gso>"
    + "<caption><subList>"
    + p("group caption")
    + "</subList></caption></container>"
)


@pytest.mark.parametrize("region", ["body", "cell", "header", "footer"])
def test_owned_hierarchy_preserves_child_order_and_separate_captions(region):
    content = "<p><run><t>before</t>" + GROUP + "<t>after</t></run></p>"
    if region == "cell":
        content = "<tbl><tr><tc><subList>" + content + "</subList></tc></tr></tbl>"
    elif region in {"header", "footer"}:
        content = (
            f"<p><run><ctrl><{region}><subList>{content}"
            f"</subList></{region}></ctrl></run></p>"
        )
    doc = load(content)
    blocks = doc.sections[0].blocks
    if region == "cell":
        blocks = blocks[0].rows[0].cells[0].blocks
    elif region in {"header", "footer"}:
        blocks = getattr(doc.sections[0], region + "s")
    assert [type(block) for block in blocks] == [Paragraph, Drawing, Paragraph]
    group = blocks[1]
    assert group.kind == "group"
    assert [child.kind for child in group.children] == ["textbox", "textbox"]
    assert [child.source_properties["native_type"] for child in group.children] == [
        "rect",
        "gso",
    ]
    box = group.children[0]
    assert [type(child) for child in box.children] == [
        Paragraph,
        Table,
        ImageRef,
        Paragraph,
    ]
    assert [child.text for child in box.caption_blocks] == ["box caption"]
    assert [child.text for child in group.caption_blocks] == ["group caption"]
    assert not any(
        isinstance(child, Paragraph) and child.text == "box caption"
        for child in box.children
    )
    assert [
        item.text for item in flatten_drawings(blocks) if isinstance(item, Paragraph)
    ] == [
        "before",
        "box first",
        "box last",
        "box caption",
        "second shape",
        "group caption",
        "after",
    ]
    visits = list(doc.walk())
    assert len({id(visit.node) for visit in visits}) == len(visits)
    assert len(list(doc.iter_images())) == 1
    assert list(doc.iter_images())[0].image_seq == 0
    assert group.source_ref and box.source_ref.startswith(group.source_ref)
    for word in [
        "box first",
        "cell",
        "box last",
        "box caption",
        "second shape",
        "group caption",
    ]:
        assert doc.to_text().count(word) == 1


def test_geometry_is_only_native_direct_size_and_local_properties_are_preserved():
    doc = load(GROUP)
    group = doc.sections[0].blocks[0]
    assert isinstance(group, Drawing)
    assert (group.width, group.height) == (7200, 3600)
    assert (group.children[0].width, group.children[0].height) == (1200, 600)
    assert group.children[1].width is None
    assert group.source_properties["attributes"] == {"id": "group"}
    assert group.source_properties["properties"] == [
        {
            "tag": "sz",
            "attributes": {"width": "7200", "height": "3600"},
            "text": None,
            "tail": None,
            "children": [],
        }
    ]
    missing_size = load(
        '<container><rect><sz width="12" height="24"/></rect></container>'
    )
    assert missing_size.sections[0].blocks[0].width is None


def test_decorative_shape_is_owned_without_invented_body_text():
    doc = load('<rect id="decoration"><rotationInfo angle="30"/></rect>')
    assert isinstance(doc.sections[0].blocks[0], Drawing)
    assert doc.sections[0].blocks[0].children == []
    assert doc.blocks == []
    assert doc.to_text() == ""
    assert doc.report.status == "complete"


def test_schema_two_owns_drawing_nodes_while_legacy_projection_flattens():
    doc = load(GROUP)
    rich = json.loads(doc.to_json(schema_version=2))
    assert sum(node["type"] == "drawing" for node in rich["nodes"]) == 3
    assert len(rich["nodes"]) == len(list(doc.walk()))
    with pytest.warns(DeprecationWarning):
        legacy = json.loads(doc.to_json())
    assert not any(node["type"] == "drawing" for node in legacy["body"])
    assert len(doc.tables) == 1 and len(doc.images) == 1


def test_standalone_drawtext_and_large_zero_dimensions_remain_safe():
    doc = load("<drawText><subList>" + p("standalone") + "</subList></drawText>")
    assert doc.sections[0].blocks[0].kind == "textbox"
    assert doc.sections[0].blocks[0].source_properties["native_type"] == "drawText"
    assert doc.to_text() == "standalone"
    doc = load('<rect><sz width="' + "0" * 5000 + '" height="1"/></rect>')
    assert doc.sections[0].blocks[0].width == 0
    assert doc.sections[0].blocks[0].kind == "shape"


def test_nested_drawing_source_storage_is_linear_and_excludes_owned_content():
    def source_size(depth, text):
        body = "<rect><drawText><subList>" + p(text) + "</subList></drawText>"
        body += (
            "<caption><subList>" + p("caption sentinel") + "</subList></caption></rect>"
        )
        for _ in range(depth):
            body = '<container><sz width="1"/>' + body + "</container>"
        doc = load(body)
        sources = [
            visit.node.source_properties
            for visit in doc.walk()
            if isinstance(visit.node, Drawing)
        ]
        serialized = json.dumps(sources)
        assert text not in serialized
        assert "caption sentinel" not in serialized
        assert "drawText" not in serialized
        assert doc.to_text().count(text) == 1
        return len(serialized)

    small = source_size(15, "body sentinel")
    large = source_size(30, "body sentinel")
    assert large < small * 2
    assert source_size(30, "x" * 10000) == large


def test_unknown_local_drawing_properties_are_retained_without_subtree_xml():
    doc = load(
        '<rect><futureProperty a="1">opaque<child b="2"/>tail</futureProperty></rect>'
    )
    prop = doc.sections[0].blocks[0].source_properties["properties"][0]
    assert prop["tag"] == "futureProperty"
    assert prop["attributes"] == {"a": "1"}
    assert prop["text"] == "opaque"
    assert prop["children"][0]["attributes"] == {"b": "2"}
    assert prop["children"][0]["tail"] == "tail"
