"""Cancellation inside one section, with deterministic work counters."""

import zipfile

import pytest

from openhanji.exceptions import CorruptedFileError, ExtractionCancelledError
from openhanji.parsers.hwpx import HwpxParser
from openhanji.parsers.hwpx_support import BoundedXmlBuilder


def large_section(tmp_path, count=4000):
    path = tmp_path / "large.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec>" + "<p><run><t>value</t></run></p>" * count + "</sec>",
        )
    return path


def capture_archives(monkeypatch):
    original = zipfile.ZipFile
    archives = []

    def capture(*args, **kwargs):
        archive = original(*args, **kwargs)
        archives.append(archive)
        return archive

    monkeypatch.setattr(zipfile, "ZipFile", capture)
    return archives


def test_cancel_during_xml_build_stops_before_decoding_full_section(
    tmp_path, monkeypatch
):
    path = large_section(tmp_path)
    archives = capture_archives(monkeypatch)
    built = 0
    start = BoundedXmlBuilder.start

    def track_start(self, tag, attrs):
        nonlocal built
        built += 1
        return start(self, tag, attrs)

    monkeypatch.setattr(BoundedXmlBuilder, "start", track_start)
    parser = HwpxParser(cancelled=lambda: built >= 128)
    with pytest.raises(ExtractionCancelledError):
        parser.parse(path)
    assert 128 <= built <= 256
    assert archives and all(archive.fp is None for archive in archives)


@pytest.mark.parametrize("callback_error", [False, True])
def test_cancel_or_callback_failure_during_paragraph_traversal(
    tmp_path,
    monkeypatch,
    callback_error,
):
    path = large_section(tmp_path)
    archives = capture_archives(monkeypatch)
    parser = HwpxParser()
    parsed = 0
    original = parser._parse_paragraph_blocks
    error = RuntimeError("application cancellation callback failed")

    def track(*args, **kwargs):
        nonlocal parsed
        parsed += 1
        return original(*args, **kwargs)

    def cancelled():
        if parsed >= 10:
            if callback_error:
                raise error
            return True
        return False

    monkeypatch.setattr(parser, "_parse_paragraph_blocks", track)
    parser.cancelled = cancelled
    expected = RuntimeError if callback_error else ExtractionCancelledError
    with pytest.raises(expected) as caught:
        parser.parse(path)
    if callback_error:
        assert caught.value is error
    assert 10 <= parsed < 100
    assert archives and all(archive.fp is None for archive in archives)


def test_callback_format_error_is_not_swallowed_by_metadata_recovery(tmp_path):
    path = tmp_path / "metadata.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/header.xml", "<head/>")
        archive.writestr("Contents/section0.xml", "<sec/>")
    calls = 0
    error = CorruptedFileError("application error")

    def cancelled():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise error
        return False

    with pytest.raises(CorruptedFileError) as caught:
        HwpxParser(cancelled=cancelled).parse(path)
    assert caught.value is error


def test_default_parser_has_no_cancellation_and_preserves_content(tmp_path):
    parser = HwpxParser()
    assert parser.cancelled is None
    doc = parser.parse(large_section(tmp_path, count=3))
    assert doc.to_text() == "value\nvalue\nvalue"
    assert doc.report.status == "complete"


def test_large_text_xml_read_polls_between_chunks(tmp_path, monkeypatch):
    path = tmp_path / "text.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><t>" + "x" * 300_000 + "</t></run></p></sec>",
        )
    reads = []
    original = zipfile.ZipExtFile.read

    def track(self, size=-1):
        reads.append(size)
        return original(self, size)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", track)
    parser = HwpxParser(cancelled=lambda: len(reads) >= 2)
    with pytest.raises(ExtractionCancelledError):
        parser.parse(path)
    assert reads == [65536, 65536]


@pytest.mark.parametrize("callback_error", [False, True])
def test_chart_cancellation_closes_archive_and_parser_can_be_reused(
    tmp_path, monkeypatch, callback_error
):
    from openhanji.parsers import hwpx_charts

    path = tmp_path / "chart.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><chart chartIDRef="Chart/chart.xml"/></run></p></sec>',
        )
        archive.writestr(
            "Chart/chart.xml",
            "<chartSpace><chart><plotArea><barChart><ser><val><numLit>"
            + "".join(f'<pt idx="{i}"><v>{i}</v></pt>' for i in range(2000))
            + "</numLit></val></ser></barChart></plotArea></chart></chartSpace>",
        )
    archives = capture_archives(monkeypatch)
    visited = 0
    original = hwpx_charts._elements
    error = CorruptedFileError("application callback")

    def track(*args):
        nonlocal visited
        for element in original(*args):
            visited += 1
            yield element

    def cancelled():
        if visited >= 128:
            if callback_error:
                raise error
            return True
        return False

    monkeypatch.setattr(hwpx_charts, "_elements", track)
    parser = HwpxParser(cancelled=cancelled)
    expected = CorruptedFileError if callback_error else ExtractionCancelledError
    with pytest.raises(expected) as caught:
        parser.parse(path)
    if callback_error:
        assert caught.value is error
    assert 128 <= visited <= 256
    assert archives and all(archive.fp is None for archive in archives)
    parser.cancelled = None
    assert parser.parse(large_section(tmp_path, 2)).to_text() == "value\nvalue"
    assert not parser._chart_data and parser._metadata_expansion_bytes == 0


@pytest.mark.parametrize(
    "exit_kind", ["complete", "close", "failure", "cancel", "callback"]
)
def test_section_source_locations_are_released_on_every_exit(
    tmp_path, monkeypatch, exit_kind
):
    path = large_section(tmp_path, count=200)
    parser = HwpxParser()
    original = parser._walk
    error = RuntimeError("application callback failed")

    def fail_after_source_marking(*args, **kwargs):
        assert parser._source_locations
        if exit_kind == "cancel":
            from openhanji.exceptions import ExtractionCancelledError

            raise ExtractionCancelledError("cancelled")
        if exit_kind == "callback":
            parser.cancelled = lambda: (_ for _ in ()).throw(error)
            parser._check_cancelled()
        raise CorruptedFileError("invalid body")

    if exit_kind in {"failure", "cancel", "callback"}:
        monkeypatch.setattr(parser, "_walk", fail_after_source_marking)
        expected = (
            RuntimeError
            if exit_kind == "callback"
            else (
                ExtractionCancelledError
                if exit_kind == "cancel"
                else CorruptedFileError
            )
        )
        with pytest.raises(expected):
            parser.parse(path)
        monkeypatch.setattr(parser, "_walk", original)
        parser.cancelled = None
    elif exit_kind == "close":
        iterator = parser.iter_sections(path)
        section = next(iterator)
        assert section.blocks[0].source_ref
        assert not parser._source_locations
        iterator.close()
    else:
        assert parser.parse(path).paragraphs[0].source_ref
    assert not parser._source_locations
    assert parser.parse(path).paragraphs[0].source_ref
    assert not parser._source_locations
