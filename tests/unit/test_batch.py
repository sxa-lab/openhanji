"""Ordered real-process results and bounded executor lifecycle contracts."""

import io
import json
import zipfile
from concurrent.futures import Future

import pytest

import openhanji
from openhanji import batch
from openhanji.batch import BatchResult, extract_many
from openhanji.document import Document


def make_hwpx(path, text):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
            'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
            f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p></hs:sec>",
        )
    return path


def payload(results):
    return [
        (result.path,
         json.loads(result.document.to_json(schema_version=2))
         if result.document is not None else None,
         result.error_type, result.error)
        for result in results
    ]


def test_sequential_and_process_results_are_identical_and_ordered(tmp_path):
    first = make_hwpx(tmp_path / "first.hwpx", "first")
    corrupt = tmp_path / "corrupt.hwpx"
    corrupt.write_bytes(b"invalid")
    second = make_hwpx(tmp_path / "second.hwpx", "second")
    missing = tmp_path / "missing.hwpx"
    paths = [second, corrupt, missing, first, second]
    sequential = list(extract_many(paths))
    parallel = list(extract_many(paths, workers=2))
    assert payload(sequential) == payload(parallel)
    assert [result.path for result in parallel] == [str(path) for path in paths]
    assert parallel[0].document.to_text() == "second"
    assert parallel[1].document is None
    assert parallel[1].error_type == "CorruptedFileError"
    assert parallel[2].error_type == "FileNotFoundError"
    assert parallel[3].document.to_text() == "first"
    assert parallel[4].error is None


@pytest.mark.parametrize("workers", [0, -1])
def test_nonpositive_workers_rejected_immediately(workers):
    with pytest.raises(ValueError, match="positive integer"):
        extract_many([], workers=workers)


@pytest.mark.parametrize("workers", [True, False, 1.5, "2", None])
def test_noninteger_workers_rejected_immediately(workers):
    with pytest.raises(TypeError, match="positive integer"):
        extract_many([], workers=workers)


@pytest.mark.parametrize("workers", [1, 2])
def test_empty_batch(workers):
    assert list(extract_many([], workers=workers)) == []


@pytest.mark.parametrize("source", [b"document", io.BytesIO(b"document"), 1])
def test_native_paths_only(source):
    with pytest.raises(TypeError, match="native filesystem paths"):
        list(extract_many([source]))


def test_single_path_is_not_mistaken_for_path_sequence(tmp_path):
    for source in ("file.hwpx", tmp_path / "file.hwpx", b"file.hwpx"):
        with pytest.raises(TypeError, match="iterable of filesystem paths"):
            extract_many(source)


def test_options_reach_parser_and_unexpected_exceptions_propagate(monkeypatch):
    calls = []

    def fake_open(path, **kwargs):
        calls.append((path, kwargs))
        if len(calls) > 1:
            raise RuntimeError("unexpected parser defect")
        return Document()

    monkeypatch.setattr(openhanji, "open", fake_open)
    results = extract_many(["first", "second"], strict=True, with_images=True)
    assert next(results).document is not None
    assert calls == [("first", {"strict": True, "with_images": True})]
    with pytest.raises(RuntimeError, match="unexpected parser defect"):
        next(results)


class RecordingExecutor:
    """Controllable futures to test cleanup without timing assumptions."""

    def __init__(self, max_workers):
        self.max_workers = max_workers
        self.futures = []
        self.shutdown_args = None

    def submit(self, fn, path, strict, with_images):
        future = Future()
        if not self.futures:
            future.set_result(BatchResult(path, Document()))
        self.futures.append(future)
        return future

    def shutdown(self, *, wait, cancel_futures):
        self.shutdown_args = (wait, cancel_futures)


def test_parallel_prefetch_is_bounded_and_close_cancels_pending(monkeypatch):
    executor = RecordingExecutor(max_workers=2)
    monkeypatch.setattr(batch, "ProcessPoolExecutor", lambda **kwargs: executor)
    consumed = []

    def paths():
        for index in range(100):
            consumed.append(index)
            yield str(index)

    results = extract_many(paths(), workers=2)
    assert consumed == []
    assert next(results).path == "0"
    assert consumed == [0, 1, 2, 3]
    results.close()
    assert all(future.cancelled() for future in executor.futures[1:])
    assert executor.shutdown_args == (True, True)
    assert consumed == [0, 1, 2, 3]


def test_worker_failure_propagates_after_cleanup(monkeypatch):
    executor = RecordingExecutor(max_workers=2)
    original_submit = executor.submit

    def submit(*args):
        future = original_submit(*args)
        if len(executor.futures) == 1:
            future = Future()
            future.set_exception(RuntimeError("worker defect"))
            executor.futures[0] = future
        return future

    executor.submit = submit
    monkeypatch.setattr(batch, "ProcessPoolExecutor", lambda **kwargs: executor)
    with pytest.raises(RuntimeError, match="worker defect"):
        list(extract_many(["a", "b", "c"], workers=2))
    assert all(future.cancelled() for future in executor.futures[1:])
    assert executor.shutdown_args == (True, True)


def test_input_failure_cleans_up_submitted_work(monkeypatch):
    executor = RecordingExecutor(max_workers=2)
    monkeypatch.setattr(batch, "ProcessPoolExecutor", lambda **kwargs: executor)

    def paths():
        yield "first"
        yield "second"
        raise RuntimeError("input iterable failed")

    with pytest.raises(RuntimeError, match="input iterable failed"):
        list(extract_many(paths(), workers=2))
    assert executor.futures[1].cancelled()
    assert executor.shutdown_args == (True, True)
