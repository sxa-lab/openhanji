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


def test_group_description_and_child_caption_both_readable_once(tmp_path, monkeypatch):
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
    assert group.caption_blocks[0].text == "owner description"
    assert "tag 71" in group.caption_blocks[0].source_ref
    assert group.children[0].caption == "child description"
    assert doc.to_text().count("owner description") == 1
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
