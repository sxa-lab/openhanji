import io
import zipfile
from dataclasses import replace

import pytest

import openhanji
from openhanji import ParseOptions, ResourceLimits, iter_sections
from tests.helpers.hwp_fixtures import make_hwp, paragraph


def document_bytes(tmp_path, kind, *, bad_second=False):
    if kind == "hwp":
        return make_hwp(
            tmp_path / "document.hwp",
            body={
                0: paragraph("First"),
                1: b"bad" if bad_second else paragraph("Second"),
            },
        ).read_bytes()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for index, word in enumerate(("First", "Second")):
            xml = (
                '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
                'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
                f"<hp:p><hp:run><hp:t>{word}</hp:t></hp:run></hp:p></hs:sec>"
            )
            archive.writestr(
                f"Contents/section{index}.xml", "<bad" if bad_second and index else xml
            )
    return data.getvalue()


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_lazy_and_early_cleanup(tmp_path, kind, monkeypatch):
    import openhanji.streaming as streaming

    paths = []
    original = streaming._make_parser

    def capture(path, options):
        paths.append(path)
        return original(path, options)

    monkeypatch.setattr(streaming, "_make_parser", capture)
    data = document_bytes(tmp_path, kind, bad_second=True)
    source = io.BytesIO(data)
    source.seek(4)
    with iter_sections(source) as stream:
        event = next(stream)
        assert event.section.index == 0
        assert event.progress.sections_completed == 1
        assert paths[0].exists()
    assert not paths[0].exists()
    assert source.tell() == 4
    assert not source.closed
    assert list(stream) == []
    with iter_sections(data) as stream:
        next(stream)
        with pytest.raises(openhanji.CorruptedFileError):
            next(stream)
    assert not paths[-1].exists()


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_selection_progress_and_eager_parity(tmp_path, kind):
    data = document_bytes(tmp_path, kind)
    progress = []
    options = ParseOptions(sections=(1,), progress=progress.append)
    with iter_sections(data, options=options) as stream:
        events = list(stream)
        assert stream.report.status == "complete"
    assert [event.section.index for event in events] == [1]
    assert [item.section_index for item in progress] == [1]
    assert progress[0].sections_completed == 1
    doc = openhanji.open(data, options=replace(options, progress=None))
    assert [section.to_dict() for section in doc.sections] == [
        event.section.to_dict() for event in events
    ]
    assert "Second" in doc.to_text()
    assert "First" not in doc.to_text()


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_cancel_between_sections(tmp_path, kind):
    data = document_bytes(tmp_path, kind, bad_second=True)
    cancelled = False

    def progress(_):
        nonlocal cancelled
        cancelled = True

    options = ParseOptions(cancelled=lambda: cancelled, progress=progress)
    with iter_sections(data, options=options) as stream:
        assert len(list(stream)) == 1
        assert stream.report.status == "cancelled"


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_empty_selection_and_precancel(tmp_path, kind):
    data = document_bytes(tmp_path, kind)
    with iter_sections(data, options=ParseOptions(sections=())) as stream:
        assert list(stream) == []
        assert stream.report.status == "complete"
    doc = openhanji.open(data, options=ParseOptions(cancelled=lambda: True))
    assert doc.sections == []
    assert doc.report.status == "cancelled"


def test_callback_failure_restores_stream(tmp_path):
    def fail(_):
        raise RuntimeError("callback failed")

    source = io.BytesIO(document_bytes(tmp_path, "hwpx"))
    source.seek(3)
    with pytest.raises(RuntimeError, match="callback failed"):
        with iter_sections(source, options=ParseOptions(progress=fail)) as stream:
            next(stream)
    assert source.tell() == 3
    assert not source.closed


def test_limit_profiles_and_validation(tmp_path):
    default = ResourceLimits()
    large = ResourceLimits.large_document()
    assert large.document_bytes > default.document_bytes
    assert large.part_bytes == default.part_bytes
    assert large.depth == default.depth
    with pytest.raises(ValueError):
        ResourceLimits(parts=0)
    with pytest.raises(ValueError):
        ParseOptions(sections=(-1,))
    data = document_bytes(tmp_path, "hwpx")
    options = ParseOptions(limits=replace(default, input_bytes=10))
    with pytest.raises(openhanji.CorruptedFileError, match="max_input_bytes"):
        with iter_sections(data, options=options):
            pass
    assert openhanji.open(data, options=options, max_input_bytes=len(data)).sections


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_early_close_reports_cancelled(tmp_path, kind):
    data = document_bytes(tmp_path, kind)
    with iter_sections(data) as stream:
        next(stream)
    assert stream.report.status == "cancelled"
    with iter_sections(data) as complete:
        list(complete)
    assert complete.report.status == "complete"


def test_extension_mismatch_diagnostic(tmp_path):
    path = tmp_path / "misnamed.hwp"
    path.write_bytes(document_bytes(tmp_path, "hwpx"))
    doc = openhanji.open(path)
    assert any(item.code == "extension_mismatch" for item in doc.report.diagnostics)
    assert doc.report.status == "partial"


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_parse_failure_is_not_reported_as_cancellation(tmp_path, kind):
    data = document_bytes(tmp_path, kind, bad_second=True)
    with iter_sections(data) as stream:
        next(stream)
        with pytest.raises(openhanji.CorruptedFileError):
            next(stream)
        assert stream.report.status == "failed"
        assert not stream.report.cancelled
    assert stream.report.status == "failed"


def test_progress_callback_failure_report_is_failed(tmp_path):
    def fail(_):
        raise RuntimeError("callback failed")

    with iter_sections(
        document_bytes(tmp_path, "hwpx"), options=ParseOptions(progress=fail)
    ) as stream:
        with pytest.raises(RuntimeError, match="callback failed"):
            next(stream)
        assert stream.report.status == "failed"
        assert not stream.report.cancelled


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_mid_section_cancellation_discards_incomplete_section(tmp_path, kind):
    if kind == "hwp":
        data = make_hwp(
            tmp_path / "large.hwp", body={0: paragraph("word") * 2000}
        ).read_bytes()
    else:
        source = io.BytesIO()
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr(
                "Contents/section0.xml",
                "<sec>" + "<p><run><t>word</t></run></p>" * 2000 + "</sec>",
            )
        data = source.getvalue()
    calls = 0

    def cancelled():
        nonlocal calls
        calls += 1
        return calls >= 8

    source = io.BytesIO(data)
    source.seek(2)
    progress = []
    with iter_sections(
        source, options=ParseOptions(cancelled=cancelled, progress=progress.append)
    ) as stream:
        assert list(stream) == []
        assert stream.report.status == "cancelled"
        assert not stream.report.failed
    assert calls == 8
    assert progress == []
    assert source.tell() == 2
    assert not source.closed


@pytest.mark.parametrize("callback", ["progress", "cancelled"])
def test_callback_stop_iteration_is_failure(tmp_path, callback):
    error = StopIteration("callback failed")

    def fail(*args):
        raise error

    options = ParseOptions(**{callback: fail})
    with iter_sections(document_bytes(tmp_path, "hwpx"), options=options) as stream:
        with pytest.raises(
            RuntimeError, match="callback raised StopIteration"
        ) as caught:
            list(stream)
        assert caught.value.__cause__ is error
        assert stream.report.status == "failed"
        assert not stream.report.cancelled
