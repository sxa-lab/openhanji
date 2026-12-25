import struct
import zlib

import pytest

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwp_records import Limits, decompress, records, text_tokens


def rec(tag, payload=b"", level=0, extended=False):
    size = 0xFFF if extended else len(payload)
    return (
        struct.pack("<I", tag | level << 10 | size << 20)
        + (struct.pack("<I", len(payload)) if extended else b"")
        + payload
    )


def test_record_boundaries_and_extended_lengths():
    data = rec(67, b"ab", 1) + rec(999, b"cd", 2, True)
    found = list(records(data, "BodyText/Section0"))
    assert [(r.tag, r.level, r.offset, r.payload) for r in found] == [
        (67, 1, 0, b"ab"),
        (999, 2, 6, b"cd"),
    ]


@pytest.mark.parametrize(
    "data", [b"\x01", struct.pack("<I", 0xFFF << 20), rec(67, b"ab")[:-1]]
)
def test_truncated_records_are_corruption(data):
    with pytest.raises(CorruptedFileError, match="offset"):
        list(records(data, "stream"))


def test_record_limits():
    with pytest.raises(NotSupportedError):
        list(records(rec(67) * 2, "stream", Limits(records=1)))
    with pytest.raises(NotSupportedError):
        list(records(rec(67, level=3), "stream", Limits(depth=2)))


def test_raw_deflate_and_limit():
    c = zlib.compressobj(wbits=-15)
    packed = c.compress(b"a" * 100) + c.flush()
    assert decompress(packed, "stream", 100) == b"a" * 100
    with pytest.raises(NotSupportedError):
        decompress(packed, "stream", 99)
    for broken in [packed[:-1], packed + b"extra", b"bad"]:
        with pytest.raises(CorruptedFileError):
            decompress(broken, "stream", 100)


def test_text_controls_preserve_utf16_positions():
    tab = struct.pack("<H", 9) + bytes(12) + struct.pack("<H", 9)
    data = "한😀".encode("utf-16le") + tab + "\n끝\r".encode("utf-16le")
    tokens = text_tokens(data, "stream")
    assert "".join(t.text for t in tokens) == "한😀\t\n끝"
    assert [(t.position, t.units) for t in tokens] == [
        (0, 1),
        (1, 2),
        (3, 8),
        (11, 1),
        (12, 1),
        (13, 1),
    ]


@pytest.mark.parametrize("data", [b"x", b"\x00\xd8", struct.pack("<H", 11) + bytes(8)])
def test_malformed_text_is_corruption(data):
    with pytest.raises(CorruptedFileError):
        text_tokens(data, "stream")


def test_hancom_raw_deflate_crc_trailer():
    raw = "한글".encode()
    c = zlib.compressobj(wbits=-15)
    packed = c.compress(raw) + c.flush()
    trailer = struct.pack("<II", zlib.crc32(raw), len(raw))
    assert decompress(packed + trailer, "stream", 100) == raw
    with pytest.raises(CorruptedFileError):
        decompress(packed + trailer[:-1] + b"x", "stream", 100)


def test_text_unit_limit_before_token_allocation():
    with pytest.raises(NotSupportedError):
        text_tokens("abcd".encode("utf-16le"), "stream", 3)


def test_broken_control_terminator():
    data = struct.pack("<H", 9) + bytes(12) + struct.pack("<H", 11)
    with pytest.raises(CorruptedFileError):
        text_tokens(data, "stream")


def test_documented_hwplib_zero_checksum_footer_retains_length_validation():
    from tests.helpers.hwp_fixtures import raw_deflate

    raw = b"original native record bytes" * 20
    packed = raw_deflate(raw)
    assert decompress(packed + struct.pack("<II", 0, len(raw)), "stream", 1000) == raw
    with pytest.raises(CorruptedFileError, match="trailing DEFLATE"):
        decompress(packed + struct.pack("<II", 0, len(raw) + 1), "stream", 1000)
    with pytest.raises(CorruptedFileError, match="trailing DEFLATE"):
        decompress(packed + struct.pack("<II", 1, len(raw)), "stream", 1000)
    with pytest.raises(CorruptedFileError, match="trailing DEFLATE"):
        decompress(packed + struct.pack("<II", 0, len(raw)) + b"\0", "stream", 1000)
    with pytest.raises(NotSupportedError, match="decompressed byte limit"):
        decompress(packed + struct.pack("<II", 0, len(raw)), "stream", 100)


def test_zero_checksum_footer_can_cross_the_decoder_input_chunk_boundary():
    raw = b"x" * 65528
    packed = b"\x01" + struct.pack("<HH", len(raw), len(raw) ^ 0xFFFF) + raw
    assert len(packed) == 65533
    assert (
        decompress(packed + struct.pack("<II", 0, len(raw)), "stream", len(raw)) == raw
    )
