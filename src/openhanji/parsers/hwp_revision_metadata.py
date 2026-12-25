"""HWP revision-record prefixes; unknown fields remain raw."""

from __future__ import annotations

import json
import struct
from collections.abc import Callable
from datetime import datetime

from openhanji.exceptions import CorruptedFileError
from openhanji.parsers.hwp_records import Record, decode_utf16


def revision_metadata(record: Record) -> dict[str, object] | None:
    data = record.payload
    if record.tag == 97:
        if len(data) < 4:
            return None
        count = struct.unpack_from("<I", data)[0]
        if count > (len(data) - 4) // 2:
            return None
        end = 4 + 2 * count
        try:
            name = decode_utf16(data[4:end], record.context)
        except CorruptedFileError:
            return None
        author: dict[str, object] = {
            "element_type": "trackChangeAuthor",
            "name": name,
            "decoded_prefix_bytes": end,
        }
        if data[end:] == struct.pack("<II", 1, 0):
            author.update(mark=True, decoded_prefix_bytes=len(data))
        return author
    if record.tag != 96 or len(data) < 14:
        return None
    kind, year, month, day, hour, minute = struct.unpack_from("<I5H", data)
    if kind not in {16, 17, 18, 19}:
        return None
    try:
        datetime(year, month, day, hour, minute)
    except ValueError:
        return None
    result: dict[str, object] = {
        "element_type": "trackChange",
        "kind_raw": kind,
        "kind": {16: "Insert", 17: "Delete", 18: "CharShape", 19: "ParaShape"}[kind],
        "timestamp_components": {
            "year": year,
            "month": month,
            "day": day,
            "hour": hour,
            "minute": minute,
        },
        "decoded_prefix_bytes": 14,
    }

    size = 30 if kind in {18, 19} else 26
    if len(data) >= size:
        result.update(
            author_id=str(struct.unpack_from("<H", data, 14)[0]),
            reserved_raw=struct.unpack_from("<H", data, 16)[0],
            properties_raw=struct.unpack_from("<I", data, 18)[0],
            decoded_prefix_bytes=size,
        )
        hide = struct.unpack_from("<I", data, size - 4)[0]
        result["hide_raw"] = hide
        if hide in {0, 1}:
            result["hide"] = bool(hide)
        if kind in {18, 19}:
            shape = struct.unpack_from("<I", data, 22)[0]
            result["shape_reference_raw"] = shape
            result["formatting_id"] = str(shape)
    return result


def complete_revision_record(record: Record, metadata: dict[str, object]) -> bool:
    if record.tag == 97:
        return metadata.get("mark") is True
    if metadata.get("reserved_raw") != 0 or "hide" not in metadata:
        return False
    if metadata.get("kind_raw") in {18, 19}:
        return len(record.payload) == 30 and metadata.get("properties_raw") == 4
    return len(record.payload) == 26 and metadata.get("properties_raw") == 0


def link_revision_metadata(
    annotations: list[dict[str, object]],
    counts: list[int],
    checkpoint: Callable[[], None],
    reserve: Callable[[int], None],
    unknown: Callable[[str, str], None],
) -> None:
    authors: dict[str, dict[str, object]] = {}
    shapes: dict[tuple[int, str], dict[str, object]] = {}
    changes = []
    for item in annotations:
        checkpoint()
        if item.get("record_tag") == 97 and "revision_id" in item:
            authors[str(item["revision_id"])] = item
        elif item.get("record_tag") == 96 and "revision_id" in item:
            changes.append(item)
        elif item.get("type") == "formatting_definition":
            shapes[(int(str(item["record_tag"])), str(item["definition_id"]))] = item
    available = len(counts) < 18 or (counts[16], counts[17]) == (
        len(changes),
        len(authors),
    )
    for item in changes:
        checkpoint()
        metadata = item.get("revision_metadata")
        if not isinstance(metadata, dict):
            continue
        previous = len(json.dumps(metadata).encode("utf-8"))
        author_id = metadata.get("author_id")
        writer = authors.get(str(author_id))
        if not available or author_id is None:
            status = "unavailable"
        elif writer is None:
            status = "missing"
        elif not isinstance(writer.get("revision_metadata"), dict):
            status = "invalid"
        else:
            status = "resolved"
            metadata["author_ref"] = writer["source_ref"]
            metadata["author_source"] = writer["source"]
        metadata["author_status"] = status
        if status != "resolved":
            unknown(str(item["source_ref"]), f"{status} revision author reference")
        kind = metadata.get("kind")
        if kind in {"CharShape", "ParaShape"}:
            value = metadata.get("formatting_id")
            shape = shapes.get((21 if kind == "CharShape" else 25, str(value)))
            metadata["formatting_status"] = (
                "invalid"
                if value is None
                else "missing"
                if shape is None
                else "resolved"
            )
            if shape is not None:
                metadata["formatting_ref"] = shape["source_ref"]
                metadata["formatting_source"] = shape["source"]
            else:
                unknown(
                    str(item["source_ref"]), "unresolved prior formatting reference"
                )
        reserve(len(json.dumps(metadata).encode("utf-8")) - previous)
