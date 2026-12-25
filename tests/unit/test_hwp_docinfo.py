import struct

import pytest

from openhanji.exceptions import CorruptedFileError
from openhanji.parsers.hwp_records import records
from openhanji.parsers.hwp_support import DocInfo
from tests.helpers.hwp_fixtures import numbering, record


@pytest.mark.parametrize("version", [0x05000000, 0x05000302, 0x05010100])
def test_numbering_definitions_are_version_aware(version):
    info = DocInfo(
        list(records(record(23, numbering(version)), "DocInfo")),
        lambda *args: None,
        version,
    )
    assert len(info.numberings) == 1
    levels = info.numberings[0].levels
    assert len(levels) == (10 if version >= 0x05010000 else 7)
    assert levels[0].format == "^1."
    assert levels[0].start == 1
    assert levels[-1].start == (
        10 if version >= 0x05010000 else 7 if version >= 0x05000205 else 1
    )


def test_bullet_definition_and_truncated_numbering():
    info = DocInfo(
        list(records(record(24, bytes(12) + "•".encode("utf-16le")), "DocInfo")),
        lambda *args: None,
    )
    assert info.bullets[0].character == "•"
    with pytest.raises(CorruptedFileError):
        DocInfo(
            list(records(record(23, numbering()[:-1]), "DocInfo")), lambda *args: None
        )


def test_opaque_docinfo_records_retain_payload_order_and_nesting():
    payload = record(100, b"parent") + record(21, b"child", 1) + record(94, b"opaque")
    problems = []
    info = DocInfo(
        list(records(payload, "DocInfo")), lambda *args: problems.append(args)
    )
    assert [
        (a["record_tag"], a["level"], bytes.fromhex(a["payload_hex"]))
        for a in info.annotations
        if a["type"] == "native_record"
    ] == [(100, 0, b"parent"), (21, 1, b"child"), (94, 0, b"opaque")]
    assert len(problems) == 1


def test_stored_font_height_above_4096_points_is_retained():
    data = bytes(42) + struct.pack("<i", 500000) + bytes(28)
    info = DocInfo(list(records(record(21, data), "DocInfo")), lambda *args: None)
    assert info.chars[0].size == 5000.0


@pytest.mark.parametrize("level", [7, 8, 9])
def test_extended_paragraph_level_is_read_from_the_stored_tail(level):
    payload = struct.pack("<I", 6 << 25) + bytes(50) + struct.pack("<I", level)
    info = DocInfo(
        list(records(record(25, payload), "DocInfo")), lambda *args: None, 0x05010000
    )
    assert info.paras[0].level == level


def test_native_revision_metadata_preserves_stored_components_and_raw_records():
    payload = struct.pack("<I5H", 17, 2026, 6, 15, 4, 30) + bytes(12)
    author = struct.pack("<I", 6) + "Author".encode("utf-16le") + bytes(8)
    info = DocInfo(
        list(records(record(96, payload) + record(97, author), "DocInfo")),
        lambda *args: None,
    )
    change, writer = info.annotations
    assert change["revision_metadata"] == {
        "element_type": "trackChange",
        "kind_raw": 17,
        "kind": "Delete",
        "timestamp_components": {
            "year": 2026,
            "month": 6,
            "day": 15,
            "hour": 4,
            "minute": 30,
        },
        "decoded_prefix_bytes": 26,
        "author_id": "0",
        "reserved_raw": 0,
        "properties_raw": 0,
        "hide_raw": 0,
        "hide": False,
        "author_status": "missing",
    }
    assert writer["revision_metadata"] == {
        "element_type": "trackChangeAuthor",
        "name": "Author",
        "decoded_prefix_bytes": 16,
    }
    assert change["payload_hex"] == payload.hex()
    assert writer["payload_hex"] == author.hex()
    assert change["type"] == writer["type"] == "native_record"


@pytest.mark.parametrize(
    "tag,payload",
    [
        (96, b"\x11\0\0"),
        (96, struct.pack("<I5H", 17, 2026, 13, 1, 0, 0)),
        (97, struct.pack("<I", 1000000) + b"a\0"),
        (97, struct.pack("<I", 1) + b"\0\xd8"),
    ],
)
def test_unrecognized_revision_prefix_remains_raw_without_derived_metadata(
    tag, payload
):
    info = DocInfo(list(records(record(tag, payload), "DocInfo")), lambda *args: None)
    assert "revision_metadata" not in info.annotations[0]
    assert info.annotations[0]["payload_hex"] == payload.hex()


def test_revision_names_inside_unknown_record_owners_are_not_interpreted():
    payload = struct.pack("<I", 1) + b"a\0"
    info = DocInfo(
        list(records(record(100, b"opaque") + record(97, payload, 1), "DocInfo")),
        lambda *args: None,
    )
    assert "revision_metadata" not in info.annotations[1]
    assert info.annotations[1]["payload_hex"] == payload.hex()


def test_decoded_revision_metadata_counts_toward_the_retention_budget():
    from openhanji.exceptions import NotSupportedError

    payload = struct.pack("<I", 200) + ("a" * 200).encode("utf-16le")
    with pytest.raises(NotSupportedError):
        DocInfo(
            list(records(record(97, payload), "DocInfo")),
            lambda *args: None,
            max_metadata_bytes=1100,
        )


@pytest.mark.parametrize("shape_id", [0, 1, 2])
def test_native_revision_links_author_and_zero_based_paragraph_shapes(shape_id):
    author = (
        struct.pack("<I", 6) + "Author".encode("utf-16le") + struct.pack("<II", 1, 0)
    )
    change = struct.pack("<I5HHHI", 19, 2026, 6, 15, 4, 30, 1, 0, 4) + struct.pack(
        "<II", shape_id, 0
    )
    issues = []
    info = DocInfo(
        list(
            records(
                record(25, bytes(54))
                + record(25, struct.pack("<I", 12) + bytes(50))
                + record(97, author)
                + record(96, change),
                "DocInfo",
            )
        ),
        lambda ref, message: issues.append((ref, message)),
    )
    first, second, writer, revision = info.annotations
    metadata = revision["revision_metadata"]
    assert writer["revision_id"] == revision["revision_id"] == "1"
    assert metadata["kind"] == "ParaShape"
    assert metadata["author_id"] == "1" and metadata["author_status"] == "resolved"
    assert metadata["author_ref"] == writer["source_ref"]
    if shape_id == 2:
        assert metadata["formatting_status"] == "missing"
        assert "formatting_ref" not in metadata
        assert issues == [
            (revision["source_ref"], "unresolved prior formatting reference")
        ]
        return
    assert not issues
    shape = (first, second)[shape_id]
    assert (
        metadata["formatting_id"] == str(shape_id)
        and metadata["formatting_status"] == "resolved"
    )
    assert metadata["formatting_ref"] == shape["source_ref"]
    assert metadata["shape_reference_raw"] == shape_id and metadata["hide"] is False


def test_revision_metadata_under_compatibility_records_is_not_a_table_entry():
    author = struct.pack("<I", 1) + b"a\0"
    info = DocInfo(
        list(records(record(30, bytes(4)) + record(97, author, 1), "DocInfo")),
        lambda *args: None,
    )
    assert "revision_metadata" not in info.annotations[1]
    assert "revision_id" not in info.annotations[1]


def test_malformed_native_author_keeps_its_slot_without_shifting_later_authors():
    author = struct.pack("<I", 6) + "Author".encode("utf-16le") + bytes(8)
    change = struct.pack("<I5HHHI", 16, 2026, 6, 15, 4, 30, 1, 0, 0) + struct.pack(
        "<I", 0
    )
    info = DocInfo(
        list(
            records(
                record(97, b"bad") + record(97, author) + record(96, change), "DocInfo"
            )
        ),
        lambda *args: None,
    )
    assert [a["revision_id"] for a in info.annotations] == ["1", "2", "1"]
    assert info.annotations[2]["revision_metadata"]["author_status"] == "invalid"
    assert "author_ref" not in info.annotations[2]["revision_metadata"]


def test_native_revision_metadata_rechecks_cancellation_during_linking():
    from openhanji.exceptions import ExtractionCancelledError

    calls = 0

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise ExtractionCancelledError("cancelled")

    payload = struct.pack("<I5H", 16, 2026, 6, 15, 4, 30) + bytes(12)
    with pytest.raises(ExtractionCancelledError):
        DocInfo(
            list(records(record(96, payload), "DocInfo")),
            lambda *args: None,
            checkpoint=checkpoint,
        )
    assert calls == 3


def test_native_revision_source_links_are_charged_to_the_metadata_budget():
    import json

    from openhanji.exceptions import NotSupportedError

    author = struct.pack("<I", 6) + "Author".encode("utf-16le") + bytes(8)
    change = struct.pack("<I5HHHI", 16, 2026, 6, 15, 4, 30, 1, 0, 0) + bytes(4)
    items = list(records(record(97, author) + record(96, change), "DocInfo"))
    info = DocInfo(items, lambda *args: None)
    assert info.retained_bytes == sum(
        len(json.dumps(a).encode("utf-8")) for a in info.annotations
    )
    with pytest.raises(NotSupportedError, match="metadata byte limit"):
        DocInfo(items, lambda *args: None, max_metadata_bytes=info.retained_bytes - 1)


@pytest.mark.parametrize("trailer", [0, 1, 0x80000001])
def test_tracking_flags_and_memo_appearance_preserve_source_bytes(trailer):
    tracking = struct.pack("<I", 57) + bytes(range(256)) * 4 + bytes(4)
    memo = struct.pack("<IBBIIII", 19842, 2, 7, 0x5252C7, 0xF5EADF, 0xD2EDFA, trailer)
    data = record(17, bytes(60)) + record(92, memo, 1)
    data += record(30, bytes(4)) + record(32, tracking, 1)
    info = DocInfo(list(records(data, "DocInfo")), lambda _, msg: pytest.fail(msg))
    assert info.annotations[1]["memo_shape"] == {
        "width": 19842,
        "line_type": 2,
        "line_width": 7,
        "line_color": 0x5252C7,
        "fill_color": 0xF5EADF,
        "active_color": 0xD2EDFA,
        "trailing_word_raw": trailer,
    }
    assert info.annotations[1]["payload_hex"] == memo.hex()
    assert info.annotations[3]["track_change_flags"] == 57
    assert info.annotations[3]["payload_hex"] == tracking.hex()


@pytest.mark.parametrize(
    "tag,parent,size", [(32, 30, 1031), (92, 17, 23), (32, 17, 1032), (92, 30, 22)]
)
def test_unknown_metadata_layout_is_diagnosed(tag, parent, size):
    data = record(parent, bytes(60)) + record(tag, bytes(size), 1)
    issues = []
    info = DocInfo(list(records(data, "DocInfo")), lambda ref, msg: issues.append(ref))
    assert issues == [info.annotations[1]["source_ref"]]
