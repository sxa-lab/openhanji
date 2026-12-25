import struct
from datetime import datetime, timezone

import pytest

import openhanji
from tests.helpers.hwp_fixtures import make_hwp, summary_properties


@pytest.mark.parametrize("codepage,encoding", [(949, "cp949"), (65001, "utf-8")])
def test_actual_ole_property_stream_korean_and_utc(tmp_path, codepage, encoding):
    def s(value):
        data = value.encode(encoding) + b"\0"
        return struct.pack("<I", len(data)) + data

    timestamp = datetime(2026, 10, 14, tzinfo=timezone.utc)
    ticks = (
        int((timestamp - datetime(1601, 1, 1, tzinfo=timezone.utc)).total_seconds())
        * 10_000_000
    )
    properties = summary_properties(
        [
            (1, 2, struct.pack("<H", codepage)),
            (2, 30, s("제목")),
            (4, 30, s("작성자")),
            (5, 30, s("한국, English")),
            (12, 64, struct.pack("<Q", ticks)),
            (14, 3, struct.pack("<I", 5)),
        ]
    )
    doc = openhanji.open(
        make_hwp(tmp_path / "a.hwp", assets={"\x05HwpSummaryInformation": properties}),
        strict=True,
    )
    assert doc.metadata.title == "제목" and doc.metadata.author == "작성자"
    assert doc.metadata.keywords == ["한국", "English"]
    assert doc.metadata.created_at == timestamp
    assert doc.metadata.page_count == 5


def test_unknown_metadata_encoding_warns_and_strict_fails(tmp_path, caplog):
    properties = summary_properties([(1, 2, struct.pack("<H", 12345))])
    p = make_hwp(tmp_path / "a.hwp", assets={"\x05HwpSummaryInformation": properties})
    assert openhanji.open(p).metadata.title is None
    assert "metadata" in caplog.text
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(p, strict=True)


def test_malformed_optional_metadata_preserves_body(tmp_path, caplog):
    p = make_hwp(tmp_path / "a.hwp", assets={"\x05HwpSummaryInformation": bytes(3)})
    assert openhanji.open(p).to_text() == "한글 Hello"
    assert "malformed optional metadata" in caplog.text
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(p, strict=True)


@pytest.mark.parametrize("title", ["OpenHanji", "제목 𠮷", ""])
def test_unicode_metadata_fields_respect_their_declared_lengths(tmp_path, title):
    def value(text):
        raw = (text + "\0").encode("utf-16le")
        return struct.pack("<I", len(raw) // 2) + raw

    props = summary_properties(
        [
            (1, 2, struct.pack("<H", 1200)),
            (2, 31, value(title)),
            (3, 31, value("Copyright property of OpenHanji")),
            (4, 31, value("OpenHanji")),
            (14, 3, struct.pack("<I", 5)),
        ]
    )
    doc = openhanji.open(
        make_hwp(tmp_path / "a.hwp", assets={"\x05HwpSummaryInformation": props}),
        strict=True,
    )
    assert doc.metadata.title == title
    assert doc.metadata.subject == "Copyright property of OpenHanji"
    assert doc.metadata.author == "OpenHanji"
    assert doc.metadata.page_count == 5


@pytest.mark.parametrize("kind,length", [(30, 100), (31, 50)])
def test_metadata_string_cannot_consume_the_next_property(tmp_path, kind, length):
    props = summary_properties(
        [
            (1, 2, struct.pack("<H", 1200)),
            (2, kind, struct.pack("<I", length) + bytes(4)),
            (4, 31, struct.pack("<I", 2) + "A\0".encode("utf-16le")),
        ]
    )
    path = make_hwp(tmp_path / "a.hwp", assets={"\x05HwpSummaryInformation": props})
    doc = openhanji.open(path)
    assert doc.metadata.title is None
    assert doc.to_text() == "한글 Hello"
    assert any(
        "malformed optional metadata" in d.message for d in doc.report.diagnostics
    )
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(path, strict=True)
