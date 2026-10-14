import json
import struct

import pytest

import openhanji
from openhanji.exceptions import (
    CorruptedFileError,
    NotSupportedError,
    UnknownRecordError,
)
from openhanji.parsers.hwp import HwpParser
from tests.helpers.hwp_fixtures import anchor, make_hwp, paragraph, record, write_ole


@pytest.mark.parametrize("compressed", [True, False])
def test_real_ole_container_and_public_export(tmp_path, compressed):
    p = make_hwp(tmp_path / "sample.hwp", compressed=compressed)
    doc = HwpParser(strict=True).parse(p)
    assert doc.to_text() == "한글 Hello"
    assert json.loads(doc.to_json())["body"][0]["runs"] == [{"text": "한글 Hello"}]


@pytest.mark.parametrize("flags", [2, 4, 16, 256, 1024, 8192])
def test_protected_files_rejected_before_body(tmp_path, flags):
    with pytest.raises(NotSupportedError):
        HwpParser().parse(
            make_hwp(tmp_path / "a.hwp", flags=flags, body={0: b"broken"})
        )


def test_sections_are_numeric_and_no_stale_state(tmp_path):
    p = make_hwp(
        tmp_path / "a.hwp",
        body={10: paragraph("ten\r"), 2: paragraph("two\r"), 0: paragraph("zero\r")},
    )
    parser = HwpParser()
    assert parser.parse(p).to_text() == "zero\ntwo\nten"
    assert parser.parse(make_hwp(tmp_path / "b.hwp")).to_text() == "한글 Hello"


def test_unknown_subtree_skipped_or_strict_error(tmp_path, caplog):
    body = (
        paragraph("first\r")
        + record(999, b"", 1)
        + paragraph("hidden\r", 2)
        + paragraph("last\r")
    )
    p = make_hwp(tmp_path / "a.hwp", body={0: body})
    assert HwpParser().parse(p).to_text() == "first\nlast"
    assert "tag 999" in caplog.text
    with pytest.raises(UnknownRecordError):
        HwpParser(strict=True).parse(p)


def test_inline_control_does_not_leak_payload_or_children(tmp_path, caplog):
    text = "before".encode("utf-16le") + anchor("xxxx") + "after\r".encode("utf-16le")
    body = paragraph(text) + record(71, b"xxxx", 1) + paragraph("hidden\r", 2)
    p = make_hwp(tmp_path / "a.hwp", body={0: body})
    assert HwpParser().parse(p).to_text() == "beforeafter"
    assert "unsupported" in caplog.text.lower()
    with pytest.raises(UnknownRecordError):
        HwpParser(strict=True).parse(p)


@pytest.mark.parametrize("streams", [{"FileHeader": b"x"}, {"other": b""}])
def test_invalid_hwp_header(tmp_path, streams):
    with pytest.raises(CorruptedFileError):
        HwpParser().parse(write_ole(tmp_path / "a.hwp", streams))


def test_wrong_version(tmp_path):
    with pytest.raises(NotSupportedError):
        HwpParser().parse(make_hwp(tmp_path / "a.hwp", version=0x04000000))


def test_text_outside_paragraph_is_corrupt(tmp_path):
    with pytest.raises(CorruptedFileError):
        HwpParser().parse(make_hwp(tmp_path / "a.hwp", body={0: record(67, b"a\0", 1)}))


def test_open_routes_hwp(tmp_path):
    assert openhanji.open(make_hwp(tmp_path / "sample.HWP")).to_text() == "한글 Hello"


def test_encryption_version_without_encrypted_flag_is_ordinary_file(tmp_path):
    p = make_hwp(tmp_path / "a.hwp", encryption_version=4)
    assert openhanji.open(p).to_text() == "한글 Hello"


def test_declared_paragraph_text_cannot_be_silently_truncated(tmp_path):
    body = record(66, struct.pack("<I", 10) + bytes(20)) + record(
        67, "x\r".encode("utf-16le"), 1
    )
    with pytest.raises(CorruptedFileError):
        openhanji.open(make_hwp(tmp_path / "a.hwp", body={0: body}))


def test_stream_limit_checked_before_read(tmp_path, monkeypatch):
    import olefile

    from openhanji.parsers.hwp_records import Limits

    p = make_hwp(tmp_path / "a.hwp")
    monkeypatch.setattr(HwpParser, "limits", Limits(stream_bytes=100))

    def forbidden(*args):
        raise AssertionError("should not open oversized stream")

    monkeypatch.setattr(olefile.OleFileIO, "openstream", forbidden)
    with pytest.raises(NotSupportedError):
        HwpParser().parse(p)


def test_document_record_budget_across_sections(tmp_path, monkeypatch):
    from openhanji.parsers.hwp_records import Limits

    monkeypatch.setattr(HwpParser, "limits", Limits(records=3))
    p = make_hwp(
        tmp_path / "a.hwp", body={0: paragraph("one\r"), 1: paragraph("two\r")}
    )
    with pytest.raises(NotSupportedError):
        HwpParser().parse(p)


def test_character_span_cannot_split_surrogate_pair(tmp_path):
    from tests.helpers.hwp_fixtures import formatting_docinfo

    p = make_hwp(
        tmp_path / "a.hwp",
        body={0: paragraph("😀x\r", runs=[(0, 0), (1, 1)])},
        docinfo=formatting_docinfo(),
    )
    with pytest.raises(CorruptedFileError):
        openhanji.open(p)


def test_regular_fat_stream_and_extended_text_record(tmp_path):
    text = "한A" * 3000
    p = make_hwp(tmp_path / "a.hwp", body={0: paragraph(text + "\r")}, compressed=False)
    assert openhanji.open(p, strict=True).to_text() == text


def test_paragraph_text_limit(tmp_path, monkeypatch):
    from openhanji.parsers.hwp_records import Limits

    monkeypatch.setattr(HwpParser, "limits", Limits(text_units=3))
    p = make_hwp(tmp_path / "a.hwp", body={0: paragraph("1234\r")})
    with pytest.raises(NotSupportedError):
        openhanji.open(p)


def test_unknown_docinfo_subtree_is_skipped(tmp_path, caplog):
    data = record(999) + record(19, b"bad", 1)
    assert (
        openhanji.open(make_hwp(tmp_path / "a.hwp", docinfo=data)).to_text()
        == "한글 Hello"
    )
    assert "tag 999" in caplog.text


def test_ole_handle_closed_after_strict_error(tmp_path, monkeypatch):
    import olefile

    handles = []
    original = olefile.OleFileIO.__enter__

    def enter(self):
        handles.append(self.fp)
        return original(self)

    monkeypatch.setattr(olefile.OleFileIO, "__enter__", enter)
    p = make_hwp(tmp_path / "a.hwp", body={0: paragraph("x\r") + record(999, b"", 1)})
    with pytest.raises(UnknownRecordError):
        openhanji.open(p, strict=True)
    assert handles and all(handle.closed for handle in handles)
