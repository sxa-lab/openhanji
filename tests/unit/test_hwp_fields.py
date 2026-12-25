"""HWP field common-record decoding and exact display-text preservation."""

import json
import struct

import pytest

import openhanji
from openhanji.exceptions import CorruptedFileError, UnknownRecordError
from tests.helpers.hwp_fixtures import (
    anchor,
    control,
    formatting_docinfo,
    make_hwp,
    paragraph,
    record,
    string,
)


def field(name="%fmu", instruction="SUM(LEFT)", field_id=42, flags=0, extra=0):
    return (
        control(name)
        + struct.pack("<IB", flags, extra)
        + string(instruction)
        + struct.pack("<I", field_id)
    )


def document(tmp_path, payload, *, name="%fmu", strict=True, children=b""):
    body = paragraph(
        anchor(name, 3)
        + "display".encode("utf-16le")
        + anchor(name, 4)
        + "\r".encode("utf-16le")
    ) + record(71, payload, 1) + children
    return openhanji.open(
        make_hwp(tmp_path / "field.hwp", body={0: body}), strict=strict
    )


def semantics(doc):
    return [
        r.semantic
        for visit in doc.walk()
        if isinstance(visit.node, openhanji.Paragraph)
        for r in visit.node.runs
        if r.semantic
    ]


def test_exact_instruction_flags_id_and_one_boundary_pair(tmp_path):
    instruction = "  SUM(LEFT) + 참조\n"
    doc = document(tmp_path, field(instruction=instruction, flags=0x8001, extra=7))
    assert doc.to_text() == "display"
    assert doc.to_markdown() == "display"
    start, end = semantics(doc)
    assert start["type"] == "field_start"
    assert start["field_type"] == "%fmu"
    assert start["field_id"] == end["field_id"] == "42"
    assert start["instruction"] == instruction
    assert start["parameters"] == [
        {"name": "flags", "type": "uint32", "value": 0x8001},
        {"name": "extra_flags", "type": "byte", "value": 7},
    ]
    assert end["type"] == "field_end"
    data = json.loads(doc.to_json(schema_version=2))
    assert data["nodes"][0]["runs"][0]["semantic"]["instruction"] == instruction
    assert doc.report.status == "complete"


@pytest.mark.parametrize("name", ["OpenHanji symbols", "한글𠮷", ""])
@pytest.mark.parametrize("kind", ["%bmk", "%fmu"])
def test_field_name_resolves_from_its_owned_parameter_set(tmp_path, name, kind):
    data = struct.pack("<HhHHH", 0x021B, 1, 0, 0x4000, 1) + string(name)
    doc = document(
        tmp_path,
        field(kind, ""),
        name=kind,
        children=record(87, data, 2),
    )
    before = doc.to_json(schema_version=2)
    item = next(doc.iter_fields(name))
    assert item["name"] == name
    assert item["records"][-1]["payload_hex"] == data.hex()
    assert doc.to_text() == doc.to_markdown() == "display"
    assert doc.to_json(schema_version=2) == before
    assert doc.report.status == "complete"


@pytest.mark.parametrize(
    "variant", ["truncated", "unknown_item", "duplicate", "nested"]
)
def test_unverified_bookmark_parameters_remain_opaque(tmp_path, variant):
    data = struct.pack("<HhHHH", 0x021B, 1, 0, 0x4000, 1) + string("stored")
    if variant == "truncated":
        data = data[:-1]
    elif variant == "unknown_item":
        data = data[:6] + struct.pack("<H", 0x4001) + data[8:]
    children = record(87, data, 2)
    if variant == "duplicate":
        children += children
    elif variant == "nested":
        children += record(87, data, 3)
    doc = document(
        tmp_path, field("%bmk", ""), name="%bmk", children=children, strict=False
    )
    assert "name" not in next(doc.iter_fields())
    assert semantics(doc)[0]["records"][1]["payload_hex"] == data.hex()
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError, match="field child"):
        document(tmp_path, field("%bmk", ""), name="%bmk", children=children)


def test_nested_field_identity_and_hyperlink_scope(tmp_path):
    body = paragraph(
        anchor("%hlk", 3)
        + "before ".encode("utf-16le")
        + anchor("%fmu", 3)
        + "value".encode("utf-16le")
        + anchor("%fmu", 4)
        + " after".encode("utf-16le")
        + anchor("%hlk", 4)
        + " outside\r".encode("utf-16le")
    )
    body += record(71, field("%hlk", "https://example.com;1;0;0;", 1), 1)
    body += record(71, field(field_id=2), 1)
    doc = openhanji.open(make_hwp(tmp_path / "nested.hwp", body={0: body}), strict=True)
    assert [(s["type"], s["field_id"]) for s in semantics(doc)] == [
        ("field_start", "1"),
        ("field_start", "2"),
        ("field_end", "2"),
        ("field_end", "1"),
    ]
    assert [(r.text, r.href) for r in doc.paragraphs[0].runs if r.text] == [
        ("before ", "https://example.com"),
        ("value", None),
        (" after", "https://example.com"),
        (" outside", None),
    ]
    assert doc.to_text() == "before value after outside"


def test_adjacent_empty_fields_keep_each_boundary(tmp_path):
    body = (
        paragraph((anchor("%fmu", 3) + anchor("%fmu", 4)) * 2 + "\r".encode("utf-16le"))
        + record(71, field(), 1) * 2
    )
    doc = openhanji.open(make_hwp(tmp_path / "empty.hwp", body={0: body}), strict=True)
    assert [s["type"] for s in semantics(doc)] == [
        "field_start",
        "field_end",
        "field_start",
        "field_end",
    ]
    assert doc.to_text() == ""


@pytest.mark.parametrize("cut", range(4, len(field(instruction="A한😀"))))
def test_truncated_required_field_bytes_are_corruption(tmp_path, cut):
    with pytest.raises(CorruptedFileError, match="truncated"):
        document(tmp_path, field(instruction="A한😀")[:cut])


def test_invalid_utf16_instruction_is_corruption(tmp_path):
    payload = control("%fmu") + bytes(5) + b"\x01\x00\x00\xd8" + bytes(4)
    with pytest.raises(CorruptedFileError, match="UTF-16"):
        document(tmp_path, payload)


@pytest.mark.parametrize(
    "name,instruction,markdown",
    [
        ("%hlk", "https://example.com;1;0;0;", "[display](https://example.com)"),
        ("%bmk", "", "display"),
        ("%fmu", "SUM(LEFT)", "display"),
    ],
)
def test_zero_field_extension_preserves_source_and_display_text(
    tmp_path, name, instruction, markdown
):
    payload = field(name, instruction) + bytes(4)
    doc = document(tmp_path, payload, name=name)
    before = doc.to_json(schema_version=2)
    assert semantics(doc)[0]["raw_payload_hex"] == payload.hex()
    assert doc.report.status == "complete"
    assert doc.to_text() == "display"
    assert doc.to_markdown() == markdown
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize("suffix", [b"\x01\x02", bytes(3), bytes(8), b"\x01\0\0\0"])

def test_unknown_trailing_bytes_are_retained_and_reported(tmp_path, suffix):
    payload = field() + suffix
    doc = document(tmp_path, payload, strict=False)
    assert semantics(doc)[0]["raw_payload_hex"] == payload.hex()
    assert semantics(doc)[0]["instruction"] == "SUM(LEFT)"
    assert doc.to_text() == "display"
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError, match="trailing field"):
        document(tmp_path, payload)


def test_unclosed_field_has_retained_start_and_partial_report(tmp_path):
    body = paragraph(anchor("%fmu", 3) + "value\r".encode("utf-16le"))
    body += record(71, field(), 1)
    path = make_hwp(tmp_path / "unclosed.hwp", body={0: body})
    doc = openhanji.open(path)
    assert len(semantics(doc)) == 1
    assert doc.to_text() == "value"
    assert doc.report.status == "partial"


def test_field_boundaries_cross_paragraphs(tmp_path):
    body = paragraph(anchor("%fmu", 3) + "first\r".encode("utf-16le"))
    body += record(71, field(), 1)
    body += paragraph("second".encode("utf-16le") + anchor("%fmu", 4))
    doc = openhanji.open(make_hwp(tmp_path / "cross.hwp", body={0: body}), strict=True)
    assert [s["field_id"] for s in semantics(doc)] == ["42", "42"]
    assert doc.to_text() == "first\nsecond"


def test_unknown_control_payload_preserved_without_display_text(tmp_path):
    payload = control("zzzz") + b"\x00\x01\x80\xff"
    body = paragraph(
        "before".encode("utf-16le") + anchor("zzzz") + "after\r".encode("utf-16le")
    )
    body += record(71, payload, 1)
    path = make_hwp(tmp_path / "unknown.hwp", body={0: body})
    doc = openhanji.open(path)
    assert doc.to_text() == "beforeafter"
    item = semantics(doc)[0]
    assert item["type"] == "unsupported_control"
    assert item["records"][0]["payload_hex"] == payload.hex()
    assert item["control_id"] == "zzzz"
    assert doc.report.status == "partial"


def test_opaque_control_subtree_records_are_preserved_once(tmp_path):
    root_payload = control("zzzz") + b"root"
    first_payload = b"first child"
    nested_payload = b"nested child"
    body = paragraph(anchor("zzzz") + "display\r".encode("utf-16le"))
    root_offset = len(body)
    body += record(71, root_payload, 1)
    first_offset = len(body)
    body += record(99, first_payload, 2)
    nested_offset = len(body)
    body += record(100, nested_payload, 3)
    doc = openhanji.open(make_hwp(tmp_path / "opaque.hwp", body={0: body}))
    item = semantics(doc)[0]
    assert item["records"] == [
        {
            "tag": 71,
            "level": 1,
            "offset": root_offset,
            "payload_hex": root_payload.hex(),
        },
        {
            "tag": 99,
            "level": 2,
            "offset": first_offset,
            "payload_hex": first_payload.hex(),
        },
        {
            "tag": 100,
            "level": 3,
            "offset": nested_offset,
            "payload_hex": nested_payload.hex(),
        },
    ]
    assert len(semantics(doc)) == 1
    assert doc.to_text() == "display"
    assert "offset 0, tag 66" in doc.paragraphs[0].source_ref


def test_unknown_field_keeps_raw_payload_and_instruction(tmp_path):
    payload = field("%unk", "opaque instruction", 9)
    doc = document(tmp_path, payload, name="%unk", strict=False)
    assert semantics(doc)[0]["raw_payload_hex"] == payload.hex()
    assert semantics(doc)[0]["instruction"] == "opaque instruction"
    assert doc.to_text() == "display"
    assert doc.report.status == "partial"


@pytest.mark.parametrize(
    "instruction,target",
    [
        (
            r"https\://example.com/a\;b\?q=1\#section;1;0;0;",
            "https://example.com/a;b?q=1#section",
        ),
        ("?참조;0;0;0;", "#참조"),
        ("mailto:reader@example.com;2;0;0", "mailto:reader@example.com"),
    ],
)
def test_hyperlink_commands_decode_stored_target(tmp_path, instruction, target):
    doc = document(tmp_path, field("%hlk", instruction), name="%hlk")
    assert next(r for r in doc.paragraphs[0].runs if r.text).href == target
    assert doc.to_text() == "display"
    assert doc.to_markdown() == f"[display]({target})"


def outline_document(tmp_path, copies=1, *, duplicate_body=False, suffix=";"):
    link = paragraph(anchor("%hlk", 3) + b"A\0" + anchor("%hlk", 4) + b"\r\0")
    link += record(71, field("%hlk", "?#123;0;1;0" + suffix), 1)
    heading = bytearray(paragraph("Title\r", shape=1))
    body = bytearray(paragraph("Body\r"))
    struct.pack_into("<I", heading, 4 + 18, 123)
    if duplicate_body:
        struct.pack_into("<I", body, 4 + 18, 123)
    return make_hwp(
        tmp_path / "outline.hwp",
        docinfo=formatting_docinfo(),
        body={0: link, 1: heading * copies + body},
    )


@pytest.mark.parametrize(
    "copies, duplicate_body", [(0, False), (1, False), (2, False), (1, True)]
)
def test_outline_links_require_unique_paragraph_instances(
    tmp_path, copies, duplicate_body
):
    path = outline_document(tmp_path, copies, duplicate_body=duplicate_body)
    doc = openhanji.open(path)
    item = next(doc.iter_fields())
    assert item["target"]["instance_id"] == "123"
    assert doc.to_markdown() == "A\n\n" + "## Title\n\n" * copies + "Body"
    if copies == 1 and not duplicate_body:
        assert doc.report.status == "complete"
        assert item["target"]["source_ref"] == doc.sections[1].blocks[0].source_ref
    else:
        assert doc.report.status == "partial"
        assert "source_ref" not in item["target"]
        with pytest.raises(UnknownRecordError, match="outline"):
            openhanji.open(path, strict=True)


@pytest.mark.parametrize("selected", [None, (0,)])
def test_streamed_outline_link_requires_complete_selection(tmp_path, selected):
    path = outline_document(tmp_path, suffix="")
    options = openhanji.ParseOptions(sections=selected)
    with openhanji.iter_sections(path, options=options) as stream:
        first = next(stream).section
        target = first.blocks[0].runs[0].semantic["target"]
        assert target == {"kind": "outline", "instance_id": "123"}
        rest = list(stream)
        if selected is None:
            assert target["source_ref"] == rest[0].section.blocks[0].source_ref
            assert stream.report.status == "complete"
        else:
            assert not rest and "source_ref" not in target
            assert stream.report.status == "partial"


@pytest.mark.parametrize("options", ["1;0;0;", "1;0;0", "1;0;1;"])
def test_web_host_without_scheme_is_not_a_relative_link(tmp_path, options):
    instruction = "www.example.org;" + options
    doc = document(tmp_path, field("%hlk", instruction), name="%hlk")
    target = next(doc.iter_fields())["target"]
    assert target == {"kind": "web", "host": "www.example.org"}
    assert all(r.href is None for r in doc.paragraphs[0].runs)
    assert doc.to_text() == doc.to_markdown() == "display"
    data = json.loads(doc.to_json(schema_version=2))
    assert data["nodes"][0]["runs"][0]["semantic"]["target"] == target


@pytest.mark.parametrize(
    "instruction",
    [
        "?name;0;1;0;",
        "https://example.com;3;0;0;",
        "https://example.com;1;0;bad;",
        "www.example.org;3;0;0;",
        "www..org;1;0;0;",
    ],
)
def test_uninterpreted_hyperlink_commands_preserve_display_text(tmp_path, instruction):
    doc = document(tmp_path, field("%hlk", instruction), name="%hlk", strict=False)
    assert doc.to_text() == "display"
    assert all(r.href is None for r in doc.paragraphs[0].runs)
    assert doc.report.status == "partial"
    assert semantics(doc)[0]["instruction"] == instruction


def test_bookmark_control_data_stays_with_its_owner(tmp_path):
    body = paragraph(anchor("bokm", 22) * 2 + b"\r\0")
    expected = []
    for name in ("Chapter", "Index"):
        data = struct.pack("<HhHHH", 0x021B, 1, 0, 0x4000, 1) + string(name)
        owner = f"BodyText/Section0, offset {len(body)}, tag 71"
        body += record(71, control("bokm"), 1)
        source = f"BodyText/Section0, offset {len(body)}, tag 87"
        body += record(87, data, 2)
        expected.append((name, owner, source))
    doc = openhanji.open(
        make_hwp(tmp_path / "bookmark.hwp", body={0: body}), strict=True
    )
    exported = json.loads(doc.to_json(schema_version=2))["sections"][0]
    for annotations in (doc.sections[0].annotations, exported["annotations"]):
        assert [
            (a["name"], a["control_ref"], a["source_ref"])
            for a in annotations
            if a["type"] == "control_data"
        ] == expected


def test_nested_control_parameters_require_complete_typed_values():
    from openhanji.parsers.fields import control_parameters

    outer = struct.pack("<HhHHH", 0x021B, 1, 0, 0x3003, 0x8000)
    inner = struct.pack("<HhHHHI", 0x3003, 1, 0, 0x7001, 9, 1)
    data = outer + inner
    params = control_parameters(data, "control")
    assert params["items"][0]["value"]["items"] == [
        {"id": 0x7001, "type": 9, "value": 1}
    ]
    array = struct.pack("<HhHHHhH", 0x3003, 1, 0, 0x7001, 0x8001, 2, 7)
    data = outer + array + struct.pack("<HiHi", 5, -1, 5, 3)
    params = control_parameters(data, "control")
    assert params["items"][0]["value"]["items"][0]["value"] == {
        "id": 7,
        "type": 5,
        "values": [-1, 3],
    }
    wrong_type = data[:-6] + struct.pack("<Hi", 9, 3)
    for invalid in (data[:-1], data + b"\0", wrong_type, outer * 3 + inner):
        assert control_parameters(invalid, "control") is None
