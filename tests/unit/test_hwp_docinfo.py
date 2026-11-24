import struct

import pytest
from openhanji.exceptions import CorruptedFileError
from openhanji.parsers.hwp_records import records
from openhanji.parsers.hwp_support import DocInfo

from tests.helpers.hwp_fixtures import record, string


def numbering(version=0x05000302):
    heads = b"".join(
        struct.pack("<IhhI", 0, 0, 0, 0xFFFFFFFF) + string(f"^{level + 1}.")
        for level in range(7)
    )
    result = heads + struct.pack("<H", 1)
    if version >= 0x05000205:
        result += struct.pack("<7I", *range(1, 8))
    if version >= 0x05010000:
        result += b"".join(
            struct.pack("<IhhI", 0, 0, 0, 0xFFFFFFFF) + string(f"^{level + 8}.")
            for level in range(3)
        )
        result += struct.pack("<3I", 8, 9, 10)
    return result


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
        for a in info.source_records
    ] == [(100, 0, b"parent"), (21, 1, b"child"), (94, 0, b"opaque")]
    assert len(problems) == 1


def test_stored_font_height_above_4096_points_is_retained():
    data = bytes(42) + struct.pack("<i", 500000) + bytes(28)
    info = DocInfo(list(records(record(21, data), "DocInfo")), lambda *args: None)
    assert info.chars[0].size == 5000.0
