"""Bounded input adaptation and content-based document identification."""

from __future__ import annotations

import io
import os
import pathlib
import re
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO, Literal

import olefile

from openhanji.exceptions import CorruptedFileError, NotSupportedError

HWPX_SECTION = re.compile(r"Contents/section[0-9]*\.xml", re.IGNORECASE)
DEFAULT_MAX_INPUT_BYTES = 256 * 1024 * 1024
Input = str | os.PathLike[str] | bytes | BinaryIO


@contextmanager
def input_path(source: Input, max_input_bytes: int) -> Iterator[pathlib.Path]:
    """Keep paths direct; spool borrowed streams without taking ownership."""
    if isinstance(max_input_bytes, bool) or not isinstance(max_input_bytes, int):
        raise TypeError("max_input_bytes must be a positive integer")
    if max_input_bytes <= 0:
        raise ValueError("max_input_bytes must be a positive integer")
    if isinstance(source, (str, os.PathLike)):
        path = pathlib.Path(source)
        if path.stat().st_size > max_input_bytes:
            raise CorruptedFileError("Input exceeds max_input_bytes")
        yield path
        return
    stream = io.BytesIO(source) if isinstance(source, bytes) else source
    if not callable(getattr(stream, "read", None)):
        raise TypeError("Expected a path, bytes, or a binary stream")
    position = None
    try:
        position = stream.tell()
        stream.seek(0)
    except (AttributeError, OSError, io.UnsupportedOperation):
        position = None
    try:
        with tempfile.TemporaryDirectory(prefix="openhanji-") as directory:
            path = pathlib.Path(directory) / "document"
            with path.open("wb") as target:
                total = 0
                while True:
                    chunk = stream.read(min(1024 * 1024, max_input_bytes - total + 1))
                    if not isinstance(chunk, bytes):
                        raise TypeError("Input stream must return bytes")
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_input_bytes:
                        raise CorruptedFileError("Input exceeds max_input_bytes")
                    target.write(chunk)
            yield path
    finally:
        if position is not None:
            stream.seek(position)


def detect_format(path: pathlib.Path) -> Literal["hwp", "hwpx"]:
    """Recognize HWP containers, never accepting arbitrary OLE/ZIP files."""
    with path.open("rb") as stream:
        signature = stream.read(32)
    if signature.startswith(b"HWP Document File V3."):
        raise NotSupportedError("HWP 3 documents are not supported")
    if signature.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        try:
            with olefile.OleFileIO(str(path)) as ole:
                if not ole.exists("FileHeader"):
                    raise NotSupportedError("OLE container is not an HWP document")
                if ole.get_size("FileHeader") != 256:
                    raise CorruptedFileError("Invalid HWP FileHeader size")
                with ole.openstream("FileHeader") as header_stream:
                    header = header_stream.read(32)
                if header != b"HWP Document File".ljust(32, b"\0"):
                    raise NotSupportedError("OLE container has no valid HWP signature")
            return "hwp"
        except (OSError, ValueError) as exc:
            raise CorruptedFileError(f"Invalid HWP container: {exc}") from exc
    if signature.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if not names:
                    raise CorruptedFileError("Empty ZIP has no HWPX sections")
                if any(HWPX_SECTION.fullmatch(n) for n in names):
                    return "hwpx"
                if any(
                    n.lower() in {"content.hpf", "contents/content.hpf"} for n in names
                ):
                    return "hwpx"
        except (zipfile.BadZipFile, OSError) as exc:
            raise CorruptedFileError(f"Invalid HWPX container: {exc}") from exc
        raise NotSupportedError("ZIP container is not an HWPX document")
    if path.suffix.lower() in {".hwp", ".hwpx"}:
        raise CorruptedFileError("Document has no valid HWP or HWPX signature")
    raise NotSupportedError("Input is not a supported HWP or HWPX document")
