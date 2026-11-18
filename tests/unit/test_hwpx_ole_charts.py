import zipfile

import pytest

import openhanji
from openhanji.exceptions import CorruptedFileError, ExtractionCancelledError
from openhanji.parsers.hwpx import HwpxParser
from tests.helpers.hwp_fixtures import write_ole
from tests.unit.test_legacy_chart import grid


def document(tmp_path, content=None, *, repeated=False, manifest=True):
    storage = tmp_path / "object.cfb"
    write_ole(storage, {"Contents": grid() if content is None else content})
    payload = storage.read_bytes()
    path = tmp_path / "chart.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        if manifest:
            archive.writestr(
                "Contents/content.hpf",
                '<package><manifest><item id="object" href="BinData/object.ole"/>'
                "</manifest></package>",
            )
        occurrence = '<p><run><ole binaryItemIDRef="object"/></run></p>'
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><t>before</t></run></p>"
            + occurrence * (2 if repeated else 1)
            + "<p><run><t>after</t></run></p></sec>",
        )
        archive.writestr("BinData/object.ole", payload)
    return path, payload


def test_ole_chart_retains_values_payload_and_each_source_occurrence(tmp_path):
    path, payload = document(tmp_path, repeated=True)
    doc = openhanji.open(path, strict=True)
    assert len(doc.tables) == 2
    first, second = doc.tables
    assert first.source_ref != second.source_ref
    assert first.semantic["series"][0]["values"] == {"0": "3.5"}
    assert first.semantic["source_part"] == "BinData/object.ole/Contents"
    assert first.semantic["source_object"]["attributes"]["binaryItemIDRef"] == "object"
    assert doc.to_text().startswith("before\nChart data")
    assert doc.to_text().endswith("after")
    (resource,) = openhanji.load_resources(path, with_references=True)
    assert resource.payload == payload
    assert [ref.source_ref for ref in resource.references] == [
        first.source_ref,
        second.source_ref,
    ]


def test_corrupt_ole_chart_reports_partial_and_strict_failure(tmp_path):
    path, _ = document(tmp_path, grid()[:-1])
    doc = openhanji.open(path)
    assert doc.to_text() == "before\n[embedded object]\nafter"
    assert doc.report.status == "partial"
    with pytest.raises(CorruptedFileError, match="chart"):
        openhanji.open(path, strict=True)


@pytest.mark.parametrize(
    "manifest,content", [(False, None), (True, b"unknown chart archive")]
)
def test_unresolved_or_unknown_ole_is_not_guessed_as_chart(tmp_path, manifest, content):
    path, _ = document(tmp_path, content, manifest=manifest)
    doc = openhanji.open(path)
    assert not doc.tables
    assert "[embedded object]" in doc.to_text()
    assert doc.report.status == "partial"


@pytest.mark.parametrize("callback_error", [False, True])
def test_ole_chart_cancellation_closes_archives_and_parser_is_reusable(
    tmp_path, monkeypatch, callback_error
):
    from openhanji.parsers import hwpx
    from tests.unit.test_hwpx_cancellation import capture_archives

    path, _ = document(tmp_path)
    archives = capture_archives(monkeypatch)
    original = hwpx.read_chart
    reached = False
    error = RuntimeError("application cancellation callback")

    def capture(*args, **kwargs):
        nonlocal reached
        reached = True
        return original(*args, **kwargs)

    def cancelled():
        if reached and callback_error:
            raise error
        return reached

    monkeypatch.setattr(hwpx, "read_chart", capture)
    parser = HwpxParser(cancelled=cancelled)
    with pytest.raises(
        RuntimeError if callback_error else ExtractionCancelledError
    ) as caught:
        parser.parse(path)
    if callback_error:
        assert caught.value is error
    assert archives and all(archive.fp is None for archive in archives)
    parser.cancelled = None
    assert parser.parse(path).tables
