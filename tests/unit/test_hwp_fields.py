"""Native field common-record decoding and exact display-text preservation."""

import json
import struct

import pytest

import openhanji
from openhanji.exceptions import CorruptedFileError, UnknownRecordError
from tests.helpers.hwp_fixtures import (
    anchor,
    control,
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


def document(tmp_path, payload, *, name="%fmu", strict=True):
    body = paragraph(
        anchor(name, 3)
        + "display".encode("utf-16le")
        + anchor(name, 4)
        + "\r".encode("utf-16le")
    ) + record(71, payload, 1)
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


def test_unknown_trailing_bytes_are_retained_and_reported(tmp_path):
    payload = field() + b"\x01\x02"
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


@pytest.mark.parametrize(
    "instruction",
    ["?name;0;1;0;", "https://example.com;3;0;0;", "https://example.com;1;0;bad;"],
)
def test_uninterpreted_hyperlink_commands_preserve_display_text(tmp_path, instruction):
    doc = document(tmp_path, field("%hlk", instruction), name="%hlk", strict=False)
    assert doc.to_text() == "display"
    assert all(r.href is None for r in doc.paragraphs[0].runs)
    assert doc.report.status == "partial"
    assert semantics(doc)[0]["instruction"] == instruction
