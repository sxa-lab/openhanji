"""HWPX drawing ownership, separate captions and legacy projections."""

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


def test_local_geometry_decodes_values_without_inheriting_group_properties():
    doc = load(
        '<container><offset x="120" y="-50"/><rotationInfo angle="30"/>'
        '<orgSz width="7200" height="3600"/><curSz width="3600" height="1800"/>'
        '<flip horizontal="1" vertical="false"/><renderingInfo>'
        '<transMatrix e1="1" e2="0" e3="120" e4="0" e5="1" e6="-50"/>'
        '</renderingInfo><ellipse><offset x="5" y="10"/>'
        '<center x="30" y="-20"/><ax1 x="60" y="-20"/><ax2 x="30" y="-40"/>'
        '<start1 x="1" y="2"/><end1 x="3" y="4"/>'
        '<start2 x="5" y="6"/><end2 x="7" y="8"/></ellipse></container>'
    )
    group = doc.sections[0].blocks[0]
    assert group.geometry == {
        "unit": "hwpunit",
        "offset": {"x": 120, "y": -50},
        "rotation": {"angle_degrees": 30},
        "original_size": {"width": 7200, "height": 3600},
        "current_size": {"width": 3600, "height": 1800},
        "flip": {"horizontal": True, "vertical": False},
        "transforms": [{"kind": "translation", "matrix": [1, 0, 120, 0, 1, -50]}],
    }
    assert group.children[0].geometry == {
        "unit": "hwpunit",
        "offset": {"x": 5, "y": 10},
        "center": {"x": 30, "y": -20},
        "axis1": {"x": 60, "y": -20},
        "axis2": {"x": 30, "y": -40},
        "start1": {"x": 1, "y": 2},
        "end1": {"x": 3, "y": 4},
        "start2": {"x": 5, "y": 6},
        "end2": {"x": 7, "y": 8},
    }
    rich = json.loads(doc.to_json(schema_version=2))
    assert rich["nodes"][0]["geometry"] == group.geometry
    with pytest.warns(DeprecationWarning):
        legacy = json.loads(doc.to_json())
    assert not any("geometry" in node for node in legacy["body"])


def test_nonfinite_geometry_retains_source_without_json_nan():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><rect><renderingInfo>"
            '<transMatrix e1="NaN" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
            "</renderingInfo></rect></sec>",
        )
    doc = openhanji.open(data.getvalue())
    geometry = doc.sections[0].blocks[0].geometry
    assert "transforms" not in geometry
    assert geometry["unparsed"]["renderingInfo/transMatrix[0]"]["e1"] == "NaN"
    assert doc.report.status == "partial"
    source = doc.to_json(schema_version=2)
    assert '"NaN"' in source and ": NaN" not in source
    from openhanji.exceptions import UnknownRecordError

    with pytest.raises(UnknownRecordError):
        openhanji.open(data.getvalue(), strict=True)


def test_caption_image_does_not_replace_owning_picture_dimensions_or_payload():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><refList><charProperties><charPr id="7" height="1200">'
            '<bold/><italic/></charPr></charProperties></refList></head>',
        )
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><pic>"
            '<sz width="7200" height="3600"/><img binaryItemIDRef="outer"/>'
            '<imgClip left="10" top="20" right="7000" bottom="3500"/>'
            '<caption><subList><p><run><pic><sz width="100" height="50"/>'
            '<img binaryItemIDRef="inner"/><caption><subList>'
            '<p><run charPrIDRef="7"><t>SxA Lab</t></run></p>'
            '</subList></caption></pic></run></p>'
            '<p><run><tbl><tr><tc><subList>'
            '<p><run charPrIDRef="7"><t>HWPX</t></run></p>'
            '</subList></tc></tr></tbl></run></p></subList></caption>'
            "</pic></run></p></sec>",
        )
        archive.writestr("BinData/outer.png", b"outer payload")
        archive.writestr("BinData/inner.png", b"inner payload")
    doc = openhanji.open(data.getvalue(), with_images=True)
    outer, inner = list(doc.iter_images())
    assert (outer.width, outer.height, outer.data) == (7200, 3600, b"outer payload")
    assert (inner.width, inner.height, inner.data) == (100, 50, b"inner payload")
    assert outer.source_resource == "outer" and inner.source_resource == "inner"
    caption_run = inner.caption_blocks[0].runs[0]
    table_run = outer.caption_blocks[1].rows[0].cells[0].blocks[0].runs[0]
    for run in (caption_run, table_run):
        assert (run.bold, run.italic, run.font_size) == (True, True, 12)
    assert doc.report.status == "complete"
    assert outer.geometry["crop"] == {
        "left": 10,
        "top": 20,
        "right": 7000,
        "bottom": 3500,
    }


@pytest.mark.parametrize(
    "property_xml,tag",
    [
        ('<offset x="--1" y="2"/>', "offset"),
        ('<sz width="-1" height="2"/>', "sz"),
        ('<flip horizontal="yes"/>', "flip"),
        ('<offset x="1"/><offset x="2"/>', "offset"),
    ],
)
def test_invalid_or_duplicate_geometry_is_not_arbitrarily_selected(property_xml, tag):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml", f"<sec><rect>{property_xml}</rect></sec>"
        )
    doc = openhanji.open(data.getvalue())
    assert doc.report.status == "partial"
    geometry = doc.sections[0].blocks[0].geometry
    assert tag in geometry["unparsed"]
    assert "offset" not in geometry
    source = doc.to_json(schema_version=2)
    assert json.loads(source)["nodes"][0]["geometry"] == geometry


def test_unsigned_coordinate_encoding_is_retained_without_guessed_signed_placement():
    doc = load(
        '<rect><offset x="4294967295" y="-2"/>'
        '<pos horzOffset="4294967294" vertOffset="3"/></rect>'
    )
    geometry = doc.sections[0].blocks[0].geometry
    assert geometry["offset"] == {"x": 4294967295, "y": -2}
    assert geometry["anchor"] == {"x": 4294967294, "y": 3}
    assert geometry["unsigned_coordinates"] == ["offset.x", "anchor.x"]
    assert "unparsed" not in geometry


def test_line_endpoints_retain_signed_local_coordinates():
    from tests.unit.test_rich_document import VALIDATOR

    doc = load('<line><startPt x="-10" y="20"/><endPt x="2100" y="-2050"/></line>')
    geometry = doc.sections[0].blocks[0].geometry
    assert geometry["start"] == {"x": -10, "y": 20}
    assert geometry["end"] == {"x": 2100, "y": -2050}
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))


def test_rectangle_retains_the_order_of_its_four_corner_points():
    from tests.unit.test_rich_document import VALIDATOR

    doc = load(
        '<rect><pt0 x="-10" y="20"/><pt1 x="1000" y="20"/>'
        '<pt2 x="1000" y="800"/><pt3 x="-10" y="800"/></rect>'
    )
    geometry = doc.sections[0].blocks[0].geometry
    assert [geometry[f"point{i}"] for i in range(4)] == [
        {"x": -10, "y": 20},
        {"x": 1000, "y": 20},
        {"x": 1000, "y": 800},
        {"x": -10, "y": 800},
    ]
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))


def test_polygon_retains_ordered_points_without_signed_coordinate_inference():
    from tests.unit.test_rich_document import VALIDATOR

    doc = load(
        '<polygon><pt x="-10" y="20"/><pt x="4294967295" y="-2050"/>'
        '<pt x="-10" y="20"/></polygon>'
    )
    geometry = doc.sections[0].blocks[0].geometry
    assert geometry["points"] == [
        {"x": -10, "y": 20},
        {"x": 4294967295, "y": -2050},
        {"x": -10, "y": 20},
    ]
    assert geometry["unsigned_coordinates"] == ["points[1].x"]
    assert doc.report.status == "complete"
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))


@pytest.mark.parametrize(
    "point", ['<pt x="1"/>', '<pt x="--1" y="2"/>', '<pt x="4294967296" y="2"/>']
)
def test_polygon_invalid_point_does_not_leave_a_partial_point_sequence(point):
    from openhanji.exceptions import UnknownRecordError

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            f'<sec><polygon><pt x="0" y="0"/>{point}<pt x="1" y="2"/></polygon></sec>',
        )
    doc = openhanji.open(data.getvalue())
    geometry = doc.sections[0].blocks[0].geometry
    assert "points" not in geometry and len(geometry["unparsed"]["pt"]) == 3
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        openhanji.open(data.getvalue(), strict=True)
