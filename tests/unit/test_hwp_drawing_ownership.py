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
