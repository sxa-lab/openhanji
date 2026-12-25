import pytest

from openhanji.document import Drawing, ImageRef
from openhanji.exceptions import UnknownRecordError
from openhanji.parsers.hwp import HwpParser
from tests.helpers.hwp_fixtures import (
    anchor,
    bindata,
    drawing,
    make_hwp,
    paragraph,
    picture_component,
    shape_component,
    textbox_component,
)


def parse_drawing(tmp_path, content, *, caption=False, strict=True):
    body = paragraph(anchor("gso ") + b"\r\0") + drawing(content)
    if caption:
        body += paragraph("group caption\r", 2)
    path = make_hwp(
        tmp_path / "drawing.hwp",
        body={0: body},
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": b""},
    )
    return HwpParser(strict=strict).parse(path)


def test_single_picture_group_owns_caption(tmp_path):
    component = shape_component("$con", picture_component(level=3), root=True)
    doc = parse_drawing(tmp_path, component, caption=True)
    group = next(b for b in doc.sections[0].blocks if isinstance(b, Drawing))
    assert group.kind == "group"
    assert len(group.children) == 1 and isinstance(group.children[0], ImageRef)
    assert group.children[0].caption is None
    assert group.caption_blocks[0].text == "group caption"
    assert "tag 76" in group.source_ref
    assert doc.to_text().count("group caption") == 1


def test_nested_textbox_retains_membership_once(tmp_path):
    component = shape_component(
        "$con", textbox_component(paragraph("owned text\r", 4), 3), root=True
    )
    doc = parse_drawing(tmp_path, component)
    group = next(b for b in doc.sections[0].blocks if isinstance(b, Drawing))
    assert group.children[0].kind == "textbox"
    assert group.children[0].children[0].text == "owned text"
    assert doc.to_text().count("owned text") == 1


def test_unknown_member_preserves_raw_records(tmp_path):
    component = shape_component("$ole", level=2, root=True)
    doc = parse_drawing(tmp_path, component, strict=False)
    unknown = next(b for b in doc.sections[0].blocks if isinstance(b, Drawing))
    assert unknown.kind == "unknown"
    assert unknown.source_properties["raw_records"][0]["tag"] == 76
    assert unknown.source_properties["raw_records"][0]["payload_hex"]
    with pytest.raises(UnknownRecordError):
        parse_drawing(tmp_path, component, strict=True)


@pytest.mark.parametrize("kind", ["$con", "$rec"])
def test_unknown_child_inside_known_member_is_owned_once(tmp_path, kind):
    import json

    from tests.helpers.hwp_fixtures import record

    content = record(999, b"opaque-child-payload", 3) + record(
        998, b"opaque-descendant", 4
    )
    component = shape_component(kind, content, root=True)
    doc = parse_drawing(tmp_path, component, strict=False)
    owner = next(b for b in doc.sections[0].blocks if isinstance(b, Drawing))
    assert len(owner.children) == 1
    unknown = owner.children[0]
    assert isinstance(unknown, Drawing) and unknown.kind == "unknown"
    raw = unknown.source_properties["raw_records"]
    assert [record["tag"] for record in raw] == [999, 998]
    encoded = doc.to_json(schema_version=2)
    json.loads(encoded)
    assert encoded.count(b"opaque-child-payload".hex()) == 1
    assert encoded.count(b"opaque-descendant".hex()) == 1
    with pytest.raises(UnknownRecordError):
        parse_drawing(tmp_path, component, strict=True)


def test_group_description_stays_metadata_and_child_caption_is_readable(
    tmp_path, monkeypatch
):
    from openhanji.parsers.hwp import Context
    from tests.helpers.hwp_fixtures import control, record, string

    original = Context.embedded_picture

    def picture_with_description(self, node, size):
        image = original(self, node, size)
        image.caption = "child description"
        return image

    monkeypatch.setattr(Context, "embedded_picture", picture_with_description)
    component = shape_component("$con", picture_component(level=3), root=True)
    common = control("gso ") + bytes(40) + string("owner description")
    body = paragraph(anchor("gso ") + b"\r\0") + record(71, common, 1) + component
    path = make_hwp(
        tmp_path / "descriptions.hwp",
        body={0: body},
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": b""},
    )
    doc = HwpParser(strict=True).parse(path)
    group = next(b for b in doc.sections[0].blocks if isinstance(b, Drawing))
    assert group.caption_blocks == []
    assert group.source_properties["control_description"] == "owner description"
    assert group.children[0].caption == "child description"
    assert "owner description" not in doc.to_text()
    assert doc.to_text().count("child description") == 1


def test_hwp_geometry_decodes_signed_offsets_and_affine_coefficients(tmp_path):
    import struct

    from tests.helpers.hwp_fixtures import control, record

    payload = control("$con") * 2
    payload += struct.pack("<iiHHIIII", 120, -50, 1, 0, 7200, 3600, 3600, 1800)
    payload += struct.pack("<Ihii", 1, 30, 1800, 900)
    payload += struct.pack("<H6d", 0, 1, 0, 120, 0, 1, -50)
    doc = parse_drawing(tmp_path, record(76, payload, 2))
    group = doc.sections[0].blocks[0]
    assert group.geometry["offset"] == {"x": 120, "y": -50}
    assert group.geometry["original_size"] == {"width": 7200, "height": 3600}
    assert group.geometry["current_size"] == {"width": 3600, "height": 1800}
    assert group.geometry["rotation"] == {
        "angle_degrees": 30,
        "center_x": 1800,
        "center_y": 900,
    }
    assert group.geometry["flip"] == {"horizontal": True, "vertical": False}
    assert group.geometry["transforms"] == [
        {"kind": "translation", "matrix": [1, 0, 120, 0, 1, -50]}
    ]
    assert group.geometry["unit"] == "hwpunit"


def test_hwp_picture_crop_is_preserved_with_its_component_geometry(tmp_path):
    import struct

    from tests.helpers.hwp_fixtures import record

    data = bytearray(78)
    struct.pack_into("<4i", data, 44, 10, 20, 7000, 3500)
    struct.pack_into("<H", data, 71, 1)
    component = shape_component("$pic", record(85, bytes(data), 3), root=True)
    doc = parse_drawing(tmp_path, component)
    image = next(doc.iter_images())
    assert image.geometry["crop"] == {
        "left": 10,
        "top": 20,
        "right": 7000,
        "bottom": 3500,
    }
    assert "current_size" in image.geometry


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_hwp_nonfinite_matrices_preserve_source_and_reject_strict(tmp_path, value):
    import json
    import struct

    from tests.helpers.hwp_fixtures import control, record

    payload = control("$con") * 2 + bytes(42)
    payload += struct.pack("<H6d", 0, value, 0, 0, 0, 1, 0)
    component = record(76, payload, 2)
    doc = parse_drawing(tmp_path, component, strict=False)
    geometry = doc.sections[0].blocks[0].geometry
    assert geometry["transforms"] == []
    assert "matrix[0]" in geometry["unparsed"]
    assert doc.report.status == "partial"
    serialized = doc.to_json(schema_version=2)
    json.loads(serialized, parse_constant=lambda value: pytest.fail(value))
    with pytest.raises(UnknownRecordError):
        parse_drawing(tmp_path, component, strict=True)


def test_hwp_truncated_matrix_sequence_is_not_accepted_as_valid_geometry(tmp_path):
    import struct

    from openhanji.exceptions import CorruptedFileError
    from tests.helpers.hwp_fixtures import control, record

    payload = control("$con") * 2 + bytes(42) + struct.pack("<H", 1) + bytes(48)
    with pytest.raises(CorruptedFileError, match="truncated rendering matrices"):
        parse_drawing(tmp_path, record(76, payload, 2))


def test_hwp_picture_anchor_retains_reference_frames_and_signed_offsets(tmp_path):
    import struct

    from tests.helpers.hwp_fixtures import control, record

    flags = 1 | (2 << 3) | (1 << 8) | (1 << 14) | (4 << 15) | (2 << 18)
    common = (
        control("gso ")
        + struct.pack("<IiiII", flags, -200, 300, 7200, 3600)
        + bytes(22)
    )
    component = picture_component(level=2)
    path = make_hwp(
        tmp_path / "anchor.hwp",
        body={
            0: paragraph(anchor("gso ") + b"\r\0") + record(71, common, 1) + component
        },
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": b"image"},
        compressed=False,
    )
    doc = HwpParser(strict=True).parse(path)
    image = next(doc.iter_images())
    assert image.geometry["anchor"] == {
        "x": 300,
        "y": -200,
        "inline": True,
        "allow_overlap": True,
        "vertical_reference": "PARA",
        "horizontal_reference": "PAGE",
        "vertical_alignment": "TOP",
        "horizontal_alignment": "LEFT",
        "paragraph_source_ref": "BodyText/Section0, offset 0, tag 66",
    }
    assert image.geometry["size"] == {
        "width": 7200,
        "height": 3600,
        "width_relative_to": "ABSOLUTE",
        "height_relative_to": "ABSOLUTE",
    }


def test_malformed_matrix_and_placement_both_retain_source_evidence(tmp_path):
    import struct

    from tests.helpers.hwp_fixtures import control, record

    common = (
        control("gso ") + struct.pack("<IIIII", 3 << 3, 0, 0, 7200, 3600) + bytes(22)
    )
    payload = control("$con") * 2 + bytes(42)
    payload += struct.pack("<H6d", 0, float("nan"), 0, 0, 0, 1, 0)
    path = make_hwp(
        tmp_path / "invalid.hwp",
        body={
            0: paragraph(anchor("gso ") + b"\r\0")
            + record(71, common, 1)
            + record(76, payload, 2)
        },
    )
    doc = HwpParser().parse(path)
    unparsed = doc.sections[0].blocks[0].geometry["unparsed"]
    assert unparsed["placement"]["vertical_reference"] == 3
    assert "matrix[0]" in unparsed


def test_unsupported_shape_preserves_common_geometry_and_raw_content(tmp_path):
    component = shape_component("$ell", root=True)
    doc = parse_drawing(tmp_path, component, strict=False)
    shape = doc.sections[0].blocks[0]
    assert shape.kind == "unknown"
    assert shape.geometry["current_size"] == {"width": 7200, "height": 3600}
    assert shape.source_properties["raw_records"]
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        parse_drawing(tmp_path, component, strict=True)


def ellipse_component(text="owned ellipse text\r", *, change=None):
    import struct

    from tests.helpers.hwp_fixtures import record

    header = record(72, struct.pack("<iI", 1, 0) + bytes(25), 3)
    content = paragraph(text, 3)
    definition = record(
        80,
        struct.pack("<I14i", 0, 30, -20, 60, -20, 30, -40, 1, 2, 3, 4, 5, 6, 7, 8),
        3,
    )
    if change == "missing_header":
        header = b""
    elif change == "count":
        header = record(72, struct.pack("<iI", 2, 0) + bytes(25), 3)
    elif change == "duplicate_header":
        header += header
    elif change == "truncated_header":
        header = record(72, b"\1\0", 3)
    elif change == "definition_first":
        return shape_component("$ell", definition + header + content, root=True)
    elif change == "arc":
        definition = record(80, struct.pack("<I", 2) + bytes(56), 3)
    elif change == "extension":
        definition = record(80, bytes(61), 3)
    elif change == "missing_definition":
        definition = b""
    elif change == "duplicate_definition":
        definition += definition
    elif change == "outside_before":
        header = record(72, struct.pack("<iI", 2, 0) + bytes(25), 3)
        return shape_component(
            "$ell", content + header + content + definition, root=True
        )
    elif change == "outside_after":
        header = record(72, struct.pack("<iI", 2, 0) + bytes(25), 3)
        return shape_component(
            "$ell", header + content + definition + content, root=True
        )
    return shape_component("$ell", header + content + definition, root=True)


def test_native_ellipse_retains_stored_points_and_owned_text(tmp_path):
    import json
    from importlib.resources import files

    import jsonschema

    doc = parse_drawing(tmp_path, ellipse_component(), caption=True, strict=False)
    (owner,) = [v.node for v in doc.walk() if isinstance(v.node, Drawing)]
    assert owner.kind == "textbox" and owner.source_properties["control_id"] == "$ell"
    assert {
        k: owner.geometry[k]
        for k in ["center", "axis1", "axis2", "start1", "end1", "start2", "end2"]
    } == {
        "center": {"x": 30, "y": -20},
        "axis1": {"x": 60, "y": -20},
        "axis2": {"x": 30, "y": -40},
        "start1": {"x": 1, "y": 2},
        "end1": {"x": 3, "y": 4},
        "start2": {"x": 5, "y": 6},
        "end2": {"x": 7, "y": 8},
    }
    assert [p.text for p in owner.children] == ["owned ellipse text"]
    child = owner.children[0]
    assert child in doc.paragraphs and child in doc.sections[0].paragraphs
    assert "tag 66" in child.source_ref
    visits = {v.node_id: v for v in doc.walk()}
    owned = next(v for v in visits.values() if v.node is child)
    assert visits[owned.parent_id].node is owner
    before = doc.to_json(schema_version=2)
    schema = json.loads(
        files("openhanji").joinpath("schemas/document-v2.schema.json").read_text()
    )
    jsonschema.validate(json.loads(before), schema)
    assert doc.to_text().count("owned ellipse text") == 1
    assert doc.to_markdown().count("owned ellipse text") == 1
    assert doc.to_text().count("group caption") == 1
    assert doc.to_json(schema_version=2) == before and doc.report.status == "complete"
    assert (
        parse_drawing(tmp_path, ellipse_component(), strict=True).report.status
        == "complete"
    )


@pytest.mark.parametrize(
    "change",
    [
        "arc",
        "extension",
        "missing_header",
        "count",
        "duplicate_header",
        "truncated_header",
        "definition_first",
        "missing_definition",
        "duplicate_definition",
        "outside_before",
        "outside_after",
    ],
)
def test_native_ellipse_unverified_variants_retain_raw_source(tmp_path, change):
    doc = parse_drawing(tmp_path, ellipse_component(change=change), strict=False)
    (owner,) = [v.node for v in doc.walk() if isinstance(v.node, Drawing)]
    expected = ["owned ellipse text"] if change in {"arc", "extension"} else []
    assert [p.text for p in owner.children] == expected
    assert ("owned ellipse text" in doc.to_text()) == bool(expected)
    assert owner.kind == "unknown"
    assert any(record["tag"] == 67 for record in owner.source_properties["raw_records"])
    with pytest.raises(UnknownRecordError, match="unsupported drawing member"):
        parse_drawing(tmp_path, ellipse_component(change=change), strict=True)


def test_native_ellipse_without_text_exposes_source_size_and_points(tmp_path):
    import struct

    from tests.helpers.hwp_fixtures import record

    definition = record(80, struct.pack("<I14i", 0, *range(14)), 3)
    doc = parse_drawing(tmp_path, shape_component("$ell", definition, root=True))
    (owner,) = doc.sections[0].blocks
    assert owner.kind == "shape" and owner.children == []
    assert (owner.width, owner.height) == (14400, 7200)
    assert owner.geometry["center"] == {"x": 0, "y": 1}
    assert owner.geometry["end2"] == {"x": 12, "y": 13}
    assert doc.report.status == "complete"


@pytest.mark.parametrize("kind", ["polygon", "arc"])
@pytest.mark.parametrize("variant", ["valid", "count", "order"])
def test_drawing_text_list_keeps_paragraphs_separate_from_geometry_and_caption(
    tmp_path, kind, variant
):
    import json
    import struct

    from tests.helpers.hwp_fixtures import record
    from tests.unit.test_rich_document import VALIDATOR

    definition = (
        record(82, struct.pack("<I8iI", 4, 0, 0, 100, 0, 100, 100, 0, 0, 0), 3)
        if kind == "polygon"
        else record(81, bytes(25), 3)
    )
    header = record(72, struct.pack("<iI", 3 if variant == "count" else 2, 0), 3)
    texts = ["OpenHanji reads HWP.", "Tables retain their cells."]
    content = header + b"".join(paragraph(text + "\r", 3) for text in texts)
    content = definition + content if variant == "order" else content + definition
    component = shape_component(
        "$pol" if kind == "polygon" else "$arc", content, root=True
    )
    doc = parse_drawing(tmp_path, component, caption=True, strict=False)
    (owner,) = doc.sections[0].blocks
    supported_geometry = variant == "valid"
    assert owner.kind == ("textbox" if supported_geometry else "unknown")
    assert doc.report.status == ("complete" if supported_geometry else "partial")
    assert [p.text for p in owner.children] == (texts if variant == "valid" else [])
    assert owner.caption_blocks[0].text == "group caption"
    before = doc.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    for render in [doc.to_text, doc.to_markdown]:
        result = render()
        for text in texts:
            assert result.count(text) == (1 if variant == "valid" else 0)
        assert result.count("group caption") == 1
    assert doc.to_json(schema_version=2) == before
    if supported_geometry:
        strict_doc = parse_drawing(tmp_path, component)
        assert strict_doc.sections[0].blocks[0].kind == "textbox"
    else:
        with pytest.raises(UnknownRecordError):
            parse_drawing(tmp_path, component)


@pytest.mark.parametrize("suffix", [b"", b"\0\0"])
def test_line_keeps_stored_endpoints_direction_flags_and_record_bytes(tmp_path, suffix):
    import json
    import struct

    from tests.helpers.hwp_fixtures import record
    from tests.unit.test_rich_document import VALIDATOR

    payload = struct.pack("<4iH", -10, 20, 2100, -2050, 1) + suffix
    component = shape_component("$lin", record(78, payload, 3), root=True)
    doc = parse_drawing(tmp_path, component)
    (owner,) = doc.sections[0].blocks
    assert owner.kind == "shape"
    assert owner.geometry["start"] == {"x": -10, "y": 20}
    assert owner.geometry["end"] == {"x": 2100, "y": -2050}
    assert owner.geometry["line_flags"] == 1
    assert owner.source_properties["raw_records"][-1]["payload_hex"] == payload.hex()
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))
    assert doc.report.status == "complete"


@pytest.mark.parametrize("variant", ["valid", "type", "extension", "duplicate"])
def test_arc_coordinates_require_one_supported_definition(tmp_path, variant):
    import json
    import struct

    from tests.helpers.hwp_fixtures import record
    from tests.unit.test_rich_document import VALIDATOR

    payload = struct.pack("<B6i", int(variant == "type"), -10, 20, 0, 7875, 20250, -5)
    if variant == "extension":
        payload += bytes(3)
    definitions = record(81, payload, 3) * (2 if variant == "duplicate" else 1)
    component = shape_component("$arc", definitions, root=True)
    doc = parse_drawing(tmp_path, component, strict=variant == "valid")
    (owner,) = doc.sections[0].blocks
    assert owner.kind == ("shape" if variant == "valid" else "unknown")
    assert owner.source_properties["raw_records"][-1]["payload_hex"] == payload.hex()
    if variant == "valid":
        assert owner.geometry["center"] == {"x": -10, "y": 20}
        assert owner.geometry["axis1"] == {"x": 0, "y": 7875}
        assert owner.geometry["axis2"] == {"x": 20250, "y": -5}
        assert doc.report.status == "complete"
    else:
        assert "center" not in owner.geometry and doc.report.status == "partial"
        with pytest.raises(UnknownRecordError):
            parse_drawing(tmp_path, component)
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))


@pytest.mark.parametrize(
    "variant",
    ["valid", "negative_count", "large_count", "truncated", "suffix", "duplicate"],
)
def test_polygon_coordinates_require_a_complete_bounded_definition(tmp_path, variant):
    import json
    import struct

    from tests.helpers.hwp_fixtures import record
    from tests.unit.test_rich_document import VALIDATOR

    payload = struct.pack("<i6iI", 3, -10, 20, 2100, -2050, -10, 20, 0)
    if variant in {"negative_count", "large_count"}:
        payload = (
            struct.pack("<i", -1 if variant == "negative_count" else 2**31 - 1)
            + payload[4:]
        )
    elif variant == "truncated":
        payload = payload[:-1]
    elif variant == "suffix":
        payload = payload[:-4] + b"\1\0\0\0"
    component = shape_component(
        "$pol", record(82, payload, 3) * (2 if variant == "duplicate" else 1), root=True
    )
    doc = parse_drawing(tmp_path, component, strict=variant == "valid")
    (owner,) = doc.sections[0].blocks
    assert owner.source_properties["raw_records"][-1]["payload_hex"] == payload.hex()
    if variant == "valid":
        assert owner.kind == "shape"
        assert owner.geometry["points"] == [
            {"x": -10, "y": 20},
            {"x": 2100, "y": -2050},
            {"x": -10, "y": 20},
        ]
        assert doc.report.status == "complete"
    else:
        assert owner.kind == "unknown" and "points" not in owner.geometry
        assert doc.report.status == "partial"
        with pytest.raises(UnknownRecordError):
            parse_drawing(tmp_path, component)
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))


def test_rectangle_preserves_corner_points_definition_and_owned_text(tmp_path):
    import json
    import struct

    from tests.helpers.hwp_fixtures import record
    from tests.unit.test_rich_document import VALIDATOR

    payload = struct.pack("<B8i", 20, -10, 20, 1000, 20, 1000, 800, -10, 800)
    component = shape_component(
        "$rec", paragraph("OpenHanji\r", 3) + record(79, payload, 3), root=True
    )
    doc = parse_drawing(tmp_path, component)
    (owner,) = doc.sections[0].blocks
    assert [owner.geometry[f"point{i}"] for i in range(4)] == [
        {"x": -10, "y": 20},
        {"x": 1000, "y": 20},
        {"x": 1000, "y": 800},
        {"x": -10, "y": 800},
    ]
    assert owner.source_properties["raw_records"][0]["payload_hex"] == payload.hex()
    before = doc.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    assert doc.to_text() == doc.to_markdown() == "OpenHanji"
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize("variant", ["duplicate", "extension"])
def test_ambiguous_rectangle_definition_preserves_text_and_raw_geometry(
    tmp_path, variant
):
    from tests.helpers.hwp_fixtures import record

    definitions = (
        record(79, bytes(33), 3) * 2
        if variant == "duplicate"
        else record(79, bytes(34), 3)
    )
    component = shape_component(
        "$rec", paragraph("OpenHanji\r", 3) + definitions, root=True
    )
    doc = parse_drawing(tmp_path, component, strict=False)
    (owner,) = doc.sections[0].blocks
    assert "point0" not in owner.geometry
    assert len(owner.source_properties["raw_records"]) == (
        2 if variant == "duplicate" else 1
    )
    assert doc.to_text() == "OpenHanji" and doc.report.status == "partial"
    with pytest.raises(UnknownRecordError, match="rectangle geometry"):
        parse_drawing(tmp_path, component)


@pytest.mark.parametrize("suffix", [b"\0", b"\1\0", b"\0\0\0"])
def test_unknown_line_record_extension_keeps_raw_member_and_diagnostic(
    tmp_path, suffix
):
    import struct

    from tests.helpers.hwp_fixtures import record

    payload = struct.pack("<4iH", 0, 0, 2100, 2050, 0) + suffix
    component = shape_component("$lin", record(78, payload, 3), root=True)
    doc = parse_drawing(tmp_path, component, strict=False)
    (owner,) = doc.sections[0].blocks
    assert owner.kind == "unknown"
    assert "start" not in owner.geometry
    assert owner.source_properties["raw_records"][-1]["payload_hex"] == payload.hex()
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        parse_drawing(tmp_path, component)


@pytest.mark.parametrize("text", ["\r", " \r"])
def test_native_ellipse_retains_empty_and_whitespace_source_paragraphs(tmp_path, text):
    doc = parse_drawing(tmp_path, ellipse_component(text), strict=False)
    (owner,) = [v.node for v in doc.walk() if isinstance(v.node, Drawing)]
    assert len(owner.children) == 1 and owner.children[0].text == text[:-1]


def test_native_drawing_text_list_checkpoint_error_retains_identity(tmp_path):
    from openhanji.parsers.hwp import tree
    from openhanji.parsers.hwp_drawing_text import drawing_text_list
    from openhanji.parsers.hwp_records import records

    raw = paragraph(anchor("gso ") + b"\r\0") + drawing(ellipse_component())
    (root,) = tree(list(records(raw, "BodyText/Section0")))
    (node,) = [
        member
        for child in root.children
        for member in child.children
        if member.record.tag == 76
    ]
    failure = RuntimeError("cancel while indexing drawing text")

    def stop():
        raise failure

    with pytest.raises(RuntimeError) as caught:
        drawing_text_list(node, stop)
    assert caught.value is failure


@pytest.mark.parametrize("caption", [None, "Source caption"])
def test_picture_description_is_independent_of_caption(tmp_path, caption):
    from tests.helpers.hwp_fixtures import control, record, string

    common = control("gso ") + bytes(40) + string("Object description")
    body = paragraph(anchor("gso ") + b"\r\0") + record(71, common, 1)
    image = bytearray(78)
    image[71] = 1
    children = record(85, bytes(image), 3) + record(87, bytes(6), 3)
    body += shape_component("$pic", children, root=True)
    if caption:
        body += paragraph(caption + "\r", 2)
    path = make_hwp(
        tmp_path / "picture.hwp",
        body={0: body},
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": b""},
    )
    doc = HwpParser(strict=True).parse(path)
    picture = next(doc.iter_images())
    assert picture.caption == caption
    assert doc.to_text() == (caption or "")
    assert "Object description" not in doc.to_markdown()
    metadata = next(
        a for a in doc.sections[0].annotations if a["type"] == "image_description"
    )
    assert metadata["image_ref"] == picture.source_ref
    assert metadata["description"] == "Object description"
