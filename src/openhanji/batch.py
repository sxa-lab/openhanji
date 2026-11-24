"""Ordered, bounded batch extraction of native filesystem paths.

``workers=1`` runs sequentially. Larger values use worker processes and keep at
most ``workers * 2`` submissions outstanding. Results follow input order, so a
slow earlier file delays later results. Bytes, borrowed streams, callbacks and
custom parser objects are deliberately not accepted by this API.

Close the returned iterator when stopping early (for example with
``contextlib.closing``). Closing cancels pending work and waits for already
running workers to release their resources; it does not forcibly terminate
parsing. Multiprocessing callers on spawn-based platforms must use the usual
``if __name__ == "__main__":`` entry-point guard. No speedup is guaranteed.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass

from openhanji.document import Document
from openhanji.exceptions import OpenHanjiError


@dataclass(frozen=True)
class BatchResult:
    """One ordered outcome; no wall-clock or worker-specific fields."""

    path: str
    document: Document | None = None
    error_type: str | None = None
    error: str | None = None


def _native_path(path: str | os.PathLike[str]) -> str:
    if not isinstance(path, (str, os.PathLike)):
        raise TypeError("Batch extraction accepts native filesystem paths only")
    value = os.fspath(path)
    if not isinstance(value, str):
        raise TypeError("Batch extraction requires string filesystem paths")
    return value


def _extract_one(path: str, strict: bool, with_images: bool) -> BatchResult:
    from openhanji import open as open_document

    try:
        document = open_document(path, strict=strict, with_images=with_images)
    except (OpenHanjiError, OSError) as exc:
        return BatchResult(path, error_type=type(exc).__name__, error=str(exc))
    return BatchResult(path, document=document)


def _sequential(
    paths: Iterable[str | os.PathLike[str]], strict: bool, with_images: bool,
) -> Iterator[BatchResult]:
    for path in paths:
        yield _extract_one(_native_path(path), strict, with_images)


def _parallel(
    paths: Iterable[str | os.PathLike[str]], workers: int,
    strict: bool, with_images: bool,
) -> Iterator[BatchResult]:
    sources = iter(paths)
    pending: deque[Future[BatchResult]] = deque()
    executor = ProcessPoolExecutor(max_workers=workers)
    try:
        for _ in range(workers * 2):
            try:
                path = next(sources)
            except StopIteration:
                break
            pending.append(executor.submit(
                _extract_one, _native_path(path), strict, with_images,
            ))
        while pending:
            yield pending.popleft().result()
            try:
                path = next(sources)
            except StopIteration:
                continue
            pending.append(executor.submit(
                _extract_one, _native_path(path), strict, with_images,
            ))
    finally:
        for future in pending:
            future.cancel()
        executor.shutdown(wait=True, cancel_futures=True)


def extract_many(
    paths: Iterable[str | os.PathLike[str]], *, workers: int = 1,
    strict: bool = False, with_images: bool = False,
) -> Iterator[BatchResult]:
    """Extract native paths lazily, preserving order and per-file error results.

    ``OpenHanjiError`` and ``OSError`` become error results. Unexpected failures
    propagate to the caller after worker cleanup. The iterable itself remains
    caller-owned; batch cleanup never closes or modifies it.
    """
    if isinstance(workers, bool) or not isinstance(workers, int):
        raise TypeError("workers must be a positive integer")
    if workers < 1:
        raise ValueError("workers must be a positive integer")
    if isinstance(paths, (str, bytes, os.PathLike)):
        raise TypeError("paths must be an iterable of filesystem paths")
    if workers == 1:
        return _sequential(paths, strict, with_images)
    return _parallel(paths, workers, strict, with_images)
