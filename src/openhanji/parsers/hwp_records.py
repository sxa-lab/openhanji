"""Bounded HWP 5 record and text decoding (Hancom specification revision 1.3)."""

from __future__ import annotations

import struct
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from openhanji.exceptions import (
    CorruptedFileError,
    ExtractionCancelledError,
    NotSupportedError,
)


@dataclass(frozen=True)
class Limits:
    """Internal caps; streams are materialized by olefile before decoding."""

    stream_bytes: int = 64 * 1024 * 1024
    document_bytes: int = 256 * 1024 * 1024
    records: int = 1_000_000
    depth: int = 128
    text_units: int = 1_000_000


@dataclass(frozen=True)
class Record:
    tag: int
    level: int
    payload: bytes
    offset: int
    stream: str

    @property
    def context(self) -> str:
        return f"{self.stream}, offset {self.offset}, tag {self.tag}"


@dataclass(frozen=True)
class TextToken:
    text: str
    position: int
    units: int
    code: int | None = None
    control: str | None = None
    comment_number: int | None = None


def check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise ExtractionCancelledError("HWP extraction cancelled")


def records(
    data: bytes,
    stream: str,
    limits: Limits = Limits(),
    *,
    cancelled: Callable[[], bool] | None = None,
) -> Iterator[Record]:
    offset = 0
    count = 0
    while offset < len(data):
        if count % 256 == 0:
            check_cancelled(cancelled)
        start = offset
        if len(data) - offset < 4:
            raise CorruptedFileError(f"{stream}, offset {start}: truncated header")
        header = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        tag, level, size = header & 0x3FF, (header >> 10) & 0x3FF, header >> 20
        if size == 0xFFF:
            if len(data) - offset < 4:
                raise CorruptedFileError(f"{stream}, offset {start}: truncated length")
            size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
        if size > len(data) - offset:
            raise CorruptedFileError(f"{stream}, offset {start}: truncated payload")
        count += 1
        if count > limits.records or level > limits.depth:
            raise NotSupportedError(f"{stream}, offset {start}: record/depth limit")
        yield Record(tag, level, data[offset : offset + size], start, stream)
        offset += size


def decompress(
    data: bytes,
    context: str,
    limit: int,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> bytes:
    decoder = zlib.decompressobj(-15)
    chunks: list[bytes] = []
    total = 0
    trailing = b""
    for start in range(0, len(data), 65536):
        pending = data[start : start + 65536]
        while pending:
            check_cancelled(cancelled)
            try:
                chunk = decoder.decompress(pending, min(65536, limit - total + 1))
            except zlib.error as exc:
                raise CorruptedFileError(f"{context}: invalid DEFLATE stream") from exc
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                raise NotSupportedError(f"{context}: decompressed byte limit ({limit})")
            pending = decoder.unconsumed_tail
            if decoder.eof:
                trailing = decoder.unused_data + data[start + 65536 :]
                break
        if decoder.eof:
            break
    check_cancelled(cancelled)
    result = b"".join(chunks)
    # hwplib omits the CRC; the stored uncompressed size must still match.
    valid_trailer = False
    if len(trailing) == 8:
        checksum, size = struct.unpack("<II", trailing)
        valid_trailer = size == (len(result) & 0xFFFFFFFF) and (
            checksum == 0 or checksum == zlib.crc32(result)
        )
    if not decoder.eof or (trailing and not valid_trailer):
        raise CorruptedFileError(f"{context}: incomplete or trailing DEFLATE data")
    return result


class Reader:
    """Little-endian payload cursor with checks before every operation."""

    def __init__(self, data: bytes, context: str) -> None:
        self.data = data
        self.context = context
        self.pos = 0

    def take(self, size: int) -> bytes:
        if size < 0 or size > len(self.data) - self.pos:
            raise CorruptedFileError(f"{self.context}: truncated field at {self.pos}")
        result = self.data[self.pos : self.pos + size]
        self.pos += size
        return result

    def number(self, fmt: str) -> int:
        return int(struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))[0])

    def string(self) -> str:
        return decode_utf16(self.take(self.number("H") * 2), self.context)


def decode_utf16(data: bytes, context: str) -> str:
    try:
        return data.decode("utf-16le")
    except UnicodeDecodeError as exc:
        raise CorruptedFileError(f"{context}: invalid UTF-16LE") from exc


def control_id(data: bytes) -> str:
    # MAKE_4CHID is a big-endian numeric ID stored little-endian on disk.
    return data[:4][::-1].decode("ascii", errors="replace")


def text_tokens(
    data: bytes,
    context: str,
    max_units: int = 1_000_000,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> list[TextToken]:
    if len(data) // 2 > max_units:
        raise NotSupportedError(f"{context}: paragraph text unit limit")
    if len(data) % 2:
        raise CorruptedFileError(f"{context}: odd UTF-16LE byte length")
    result: list[TextToken] = []
    offset = 0
    while offset < len(data):
        if len(result) % 1024 == 0:
            check_cancelled(cancelled)
        code = struct.unpack_from("<H", data, offset)[0]
        position = offset // 2
        if code < 32:
            units = 8 if 1 <= code <= 9 or 11 <= code <= 12 or 14 <= code <= 23 else 1
            if offset + units * 2 > len(data):
                raise CorruptedFileError(f"{context}: truncated control at {position}")
            if units == 8 and struct.unpack_from("<H", data, offset + 14)[0] != code:
                raise CorruptedFileError(f"{context}: mismatched control at {position}")
            text = {9: "\t", 10: "\n", 24: "\u00ad", 30: "\u00a0", 31: " "}.get(
                code, ""
            )
            ctrl = control_id(data[offset + 2 : offset + 6]) if units == 8 else None
            if code == 8 and data[offset + 6 : offset + 14] != bytes(8):
                ctrl = None
            comment_number = (
                struct.unpack_from("<I", data, offset + 10)[0]
                if code == 4 and ctrl == "\x00%me"
                else None
            )
            result.append(TextToken(text, position, units, code, ctrl, comment_number))
        else:
            units = 2 if 0xD800 <= code <= 0xDBFF else 1
            text = decode_utf16(data[offset : offset + units * 2], context)
            result.append(TextToken(text, position, units))
        offset += units * 2
    return result


def ordinary_range(start: int, end: int, tag: int) -> dict[str, int] | None:
    if tag != 0 and tag >> 24 != 2:
        return None
    return {"start": start, "end": end, "kind": tag >> 24, "data": tag & 0xFFFFFF}


def composed_text(record: Record) -> tuple[str, dict[str, object]] | None:
    reader = Reader(record.payload, record.context)
    reader.take(4)
    try:
        text = reader.string()
        info: dict[str, object] = {"type": "composed_text", "source": record.context}
        if reader.pos != len(record.payload):
            info["border_type"] = reader.number("B")
            info["inner_size"] = reader.number("b")
            info["spread"] = reader.number("B")
            info["character_shape_ids"] = [
                reader.number("I") for _ in range(reader.number("B"))
            ]
    except CorruptedFileError:
        return None
    if not text or reader.pos != len(record.payload):
        return None
    return text, info
