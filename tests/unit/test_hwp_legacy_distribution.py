"""Legacy object boundaries and independently constructed distribution streams."""

import struct
import zlib

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwp import Context, HwpParser, Node
from openhanji.parsers.hwp_distribution import decode_distribution
from openhanji.parsers.hwp_records import Record
from tests.helpers.hwp_fixtures import make_hwp, paragraph, raw_deflate, record


def wrap_distribution(payload, *, padded=True):
    # Seed zero: first PRNG outputs 38 and 7719, so the first 8-byte run
    # uses mask 38. Construct the full encoded header independently.
    clear = bytearray(256)
    clear[4:20] = b"0123456789abcdef"
    encoded = bytearray(clear)
    state, mask, left = 0, 0, 0
    for i in range(256):
        if not left:
            state = (state * 214013 + 2531011) % (2**32)
            mask = (state // 65536) % 256
            state = (state * 214013 + 2531011) % (2**32)
            left = ((state // 65536) % 16) + 1
        if i >= 4:
            encoded[i] ^= mask
        left -= 1
    pad = 16 - len(payload) % 16 if padded else 0
    encryptor = Cipher(algorithms.AES(b"0123456789abcdef"), modes.ECB()).encryptor()
    return (
        record(28, encoded)
        + encryptor.update(payload + bytes([pad]) * pad)
        + encryptor.finalize()
    )


@pytest.mark.parametrize(
    "tail,expected",
    [
        (b"", ""),
        (bytes(4), ""),
        (bytes(6), ""),
        (bytes(4) + b"\x02\x00A\x00B\x00", "AB"),
    ],
)
def test_optional_object_tails(tail, expected):
    base = bytearray(40)
    struct.pack_into("<II", base, 16, 7200, 3600)
    node = Node(Record(71, 1, bytes(base) + tail, 0, "test"))
    assert Context(HwpParser(), None).object_properties(node) == (7200, 3600, expected)


@pytest.mark.parametrize("size", [0, 16, 23, 24, 35, 39, 41, 42, 43, 45])
def test_truncated_object_fields_rejected(size):
    node = Node(Record(71, 1, bytes(size), 0, "test"))
    with pytest.raises(CorruptedFileError):
        Context(HwpParser(), None).object_properties(node)


@pytest.mark.parametrize("compressed", [False, True])
def test_distribution_uses_viewtext_not_compatibility_body(tmp_path, compressed):
    content = paragraph("Readable distribution body\r")
    view = wrap_distribution(raw_deflate(content) if compressed else content)
    path = make_hwp(
        tmp_path / "distribution.hwp",
        flags=4,
        compressed=compressed,
        body={0: paragraph("Compatibility notice\r")},
        assets={"ViewText/Section0": view},
    )
    assert HwpParser(strict=True).parse(path).to_text() == "Readable distribution body"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d[:259],
        lambda d: b"\0\0\0\0" + d[4:],
        lambda d: d[:-1],
        lambda d: d[:-16] + bytes(16),
    ],
)
def test_corrupt_distribution_rejected(mutation):
    with pytest.raises(CorruptedFileError):
        decode_distribution(mutation(wrap_distribution(b"content")), "test")


def test_missing_viewtext_never_returns_notice(tmp_path):
    path = make_hwp(tmp_path / "bad.hwp", flags=4)
    with pytest.raises(CorruptedFileError, match="ViewText"):
        HwpParser().parse(path)


@pytest.mark.parametrize("flags", [2, 16, 256, 1024, 8192])
def test_distribution_does_not_bypass_password_or_drm(tmp_path, flags):
    path = make_hwp(tmp_path / "protected.hwp", flags=flags | 4)
    with pytest.raises(NotSupportedError):
        HwpParser().parse(path)


def aligned_distribution(content, *, corrupt=False):
    compressed = raw_deflate(content)
    body = compressed + bytes(-len(compressed) % 16)
    body += struct.pack("<I", zlib.crc32(content) ^ int(corrupt)) + bytes(12)
    body += struct.pack("<I", len(content)) + bytes(12)
    return wrap_distribution(body, padded=False)


def test_block_aligned_crc_and_size_trailer():
    content = paragraph("Aligned distribution body\r")
    assert (
        decode_distribution(aligned_distribution(content), "test", compressed=True)
        == content
    )
    with pytest.raises(CorruptedFileError):
        decode_distribution(
            aligned_distribution(content, corrupt=True), "test", compressed=True
        )
    with pytest.raises(NotSupportedError, match="byte limit"):
        decode_distribution(
            aligned_distribution(content), "test", compressed=True, limit=1
        )


def test_description_length_must_fit():
    node = Node(Record(71, 1, bytes(44) + b"\x02\x00A\x00", 0, "test"))
    with pytest.raises(CorruptedFileError):
        Context(HwpParser(), None).object_properties(node)


@pytest.mark.parametrize(
    "version,size",
    [
        (0x05000106, 73),
        (0x05000201, 73),
        (0x05000202, 74),
        (0x05000204, 74),
        (0x05000205, 78),
        (0x05000302, 78),
    ],
)
def test_picture_tail_fields_follow_document_version(version, size):
    context = Context(HwpParser(), None)
    context.version = version
    node = Node(Record(85, 2, bytes(size), 0, "BodyText/Section0"))
    image = context.embedded_picture(node, (7200, 3600))
    assert (image.width, image.height) == (7200, 3600)
    assert image.source_resource == "BinData:0"


@pytest.mark.parametrize(
    "version,size",
    [(0x05000106, 72), (0x05000202, 73), (0x05000205, 77)],
)
def test_picture_required_fields_remain_validated_for_each_version(version, size):
    context = Context(HwpParser(), None)
    context.version = version
    node = Node(Record(85, 2, bytes(size), 0, "BodyText/Section0"))
    with pytest.raises(CorruptedFileError):
        context.embedded_picture(node, (7200, 3600))


def test_compact_distribution_footer_checks_crc_size_and_alignment():
    data = b"12345"
    footer = struct.pack("<IIx", zlib.crc32(data), len(data))
    payload = raw_deflate(data) + footer
    wrapped = wrap_distribution(payload, padded=False)
    assert decode_distribution(wrapped, "test", compressed=True) == data
    for offset in (-9, -5, -1):
        damaged = bytearray(payload)
        damaged[offset] ^= 0x40
        with pytest.raises(CorruptedFileError):
            decode_distribution(
                wrap_distribution(bytes(damaged), padded=False), "test", compressed=True
            )
