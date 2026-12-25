import pytest

from openhanji.exceptions import ExtractionCancelledError
from openhanji.parsers.hwp import HwpParser
from openhanji.parsers.hwp_records import decompress, records, text_tokens
from tests.helpers.hwp_fixtures import make_hwp, paragraph, raw_deflate, record


class CancelAfter:
    def __init__(self, calls):
        self.calls = calls

    def __call__(self):
        self.calls -= 1
        return self.calls <= 0


def test_cancel_during_decompression():
    compressed = raw_deflate(bytes(1_000_000))
    with pytest.raises(ExtractionCancelledError):
        decompress(compressed, "test", 2_000_000, cancelled=CancelAfter(3))
    assert decompress(compressed, "test", 2_000_000) == bytes(1_000_000)


def test_cancel_during_record_iteration():
    stream = records(record(66) * 1000, "test", cancelled=CancelAfter(2))
    assert len([next(stream) for _ in range(256)]) == 256
    with pytest.raises(ExtractionCancelledError):
        next(stream)


def test_cancel_during_single_paragraph_text():
    with pytest.raises(ExtractionCancelledError):
        text_tokens(b"a\0" * 10000, "test", cancelled=CancelAfter(2))


def test_direct_parser_cancels_inside_large_section(tmp_path):
    path = make_hwp(
        tmp_path / "large.hwp", body={0: paragraph("a" * 100_000)}, compressed=False
    )
    parser = HwpParser()
    parser.cancelled = CancelAfter(15)
    with pytest.raises(ExtractionCancelledError):
        parser.parse(path)
    parser.cancelled = None
    assert len(parser.parse(path).to_text()) == 100_000


def test_callback_error_propagates(tmp_path):
    def broken():
        raise RuntimeError("callback failure")

    parser = HwpParser()
    parser.cancelled = broken
    with pytest.raises(RuntimeError, match="callback failure"):
        parser.parse(make_hwp(tmp_path / "a.hwp"))


@pytest.mark.parametrize("error", [ValueError("callback"), OSError("callback")])
def test_callback_identity_during_parse(tmp_path, error):
    calls = 0

    def broken():
        nonlocal calls
        calls += 1
        if calls == 4:
            raise error
        return False

    parser = HwpParser()
    parser.cancelled = broken
    with pytest.raises(type(error)) as caught:
        parser.parse(make_hwp(tmp_path / "a.hwp"))
    assert caught.value is error


def test_low_level_decompression_preserves_zlib_callback_exception():
    import zlib

    error = zlib.error("application callback")

    def broken():
        raise error

    with pytest.raises(zlib.error) as caught:
        decompress(raw_deflate(b"a"), "test", 10, cancelled=broken)
    assert caught.value is error


def test_cancel_during_large_matrix_sequence_closes_source_and_allows_reuse(
    tmp_path, monkeypatch
):
    import struct

    from openhanji.parsers import hwp
    from tests.helpers.hwp_fixtures import anchor, control, drawing

    count = 300
    payload = control("$con") * 2 + bytes(42) + struct.pack("<H", count)
    payload += bytes(48 + 96 * count)
    body = paragraph(anchor("gso ") + b"\r\0") + drawing(record(76, payload, 2))
    path = make_hwp(tmp_path / "matrices.hwp", body={0: body})
    decoded = 0
    original_unpack = struct.unpack
    archives = []
    original_ole = hwp.olefile.OleFileIO

    def unpack(fmt, data):
        nonlocal decoded
        if fmt == "<6d":
            decoded += 1
        return original_unpack(fmt, data)

    def capture(*args, **kwargs):
        archive = original_ole(*args, **kwargs)
        archives.append(archive)
        return archive

    monkeypatch.setattr(struct, "unpack", unpack)
    monkeypatch.setattr(hwp.olefile, "OleFileIO", capture)
    parser = HwpParser()
    parser.cancelled = lambda: decoded >= 128
    with pytest.raises(ExtractionCancelledError):
        parser.parse(path)
    assert decoded < 1 + 2 * count
    assert archives and all(
        archive.fp is None or archive.fp.closed for archive in archives
    )
    parser.cancelled = None
    doc = parser.parse(path)
    assert len(doc.sections[0].blocks[0].geometry["transforms"]) == 1 + 2 * count
    assert all(archive.fp is None or archive.fp.closed for archive in archives)
