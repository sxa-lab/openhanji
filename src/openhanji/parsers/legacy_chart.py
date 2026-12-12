"""Read bounded VtDataGrid caches from recognized legacy chart archives."""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Callable

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwpx_charts import ChartData, ChartSeries, StoredGridCell


class _UnsupportedGrid(Exception):
    pass


class _Archive:
    def __init__(
        self, data: bytes, offset: int, classes: dict[int, str] | None = None
    ) -> None:
        self.data = data
        self.offset = offset
        self.classes = {1: "VtDataGrid"} if classes is None else classes

    def take(self, count: int) -> bytes:
        if count > len(self.data) - self.offset:
            raise CorruptedFileError("Truncated legacy chart grid")
        value = self.data[self.offset : self.offset + count]
        self.offset += count
        return value

    def number(self, fmt: str) -> int:
        return int(struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))[0])

    def cls(self, expected: str | None = None) -> str:
        ref = self.number("I")
        if ref not in self.classes:
            size = self.number("H")
            if size > 64 or len(self.classes) >= 8:
                raise _UnsupportedGrid
            raw = self.take(size)
            if not raw.endswith(b"\0"):
                raise _UnsupportedGrid
            try:
                name = raw[:-1].decode("ascii")
            except UnicodeError as exc:
                raise _UnsupportedGrid from exc
            if (
                name
                not in {
                    "VtChart",
                    "VtDataGrid",
                    "VtMatrix",
                    "VtCollection",
                    "VtObject",
                    "VtString",
                    "VtValue",
                    "VtDouble",
                }
                or name in self.classes.values()
            ):
                raise _UnsupportedGrid
            if self.number("H") != (6 if name == "VtChart" else 1):
                raise _UnsupportedGrid
            self.classes[ref] = name
        name = self.classes[ref]
        if expected is not None and name != expected:
            raise _UnsupportedGrid
        return name

    def string(self) -> str:
        raw = self.take(self.number("H") + 1)
        end = raw.find(b"\0")
        if end < 0:
            raise _UnsupportedGrid
        try:
            text = raw[:end].decode("cp949")
        except UnicodeError as exc:
            raise _UnsupportedGrid from exc
        encoded = text.encode("utf-16le") + bytes(2)
        if not any(
            raw[start : start + len(encoded)] == encoded
            for start in range(end + 1, min(end + 4, len(raw)))
        ):
            raise _UnsupportedGrid
        return text


def read_legacy_grid(
    payload: bytes,
    *,
    max_points: int,
    checkpoint: Callable[[], None],
    max_metadata_bytes: int | None = None,
) -> ChartData | None:
    checkpoint()
    marker = b"VtDataGrid\0"
    offset = payload.find(marker)
    if not payload.startswith(b"\0\0\1\0") or offset < 2:
        return None
    if payload.find(marker, offset + len(marker)) >= 0:
        return None
    if payload[offset - 2 : offset] != struct.pack("<H", len(marker)):
        return None
    reader = _Archive(payload, offset + len(marker))
    try:
        if reader.number("H") != 1:
            return None
        reader.cls("VtMatrix")
        reader.cls("VtCollection")
        collection_header = reader.number("H")
        if collection_header:
            if (
                len(payload) < 36
                or struct.unpack_from("<I", payload, 32)[0] != len(payload) - 36
            ):
                return None
            prelude = _Archive(payload, 36, {})
            prelude.number("I")
            prelude.cls("VtChart")
            prelude.number("I")
            prelude.cls("VtDataGrid")
            prelude.cls("VtMatrix")
            prelude.cls("VtCollection")
            if (
                prelude.number("H") != collection_header
                or prelude.offset != reader.offset
            ):
                return None
            reader = prelude
        reader.cls("VtObject")
        rows, columns = reader.number("H"), reader.number("H")
        if rows < 2 or columns < 2:
            return None
        if rows * columns > max_points:
            raise NotSupportedError("Legacy chart grid point limit")
        cells: list[str | None] = []
        stored_cells: list[StoredGridCell] = []
        metadata_bytes = 0
        grid_offset = reader.offset
        identities: set[int] = set()
        for slot in range(rows * columns):
            checkpoint()
            start = reader.offset
            stored_value: str | float | None
            identity = reader.number("I")
            if identity == 0xFFFFFFFF:
                kind, stored_value = "null", None
            else:
                if identity in identities:
                    raise _UnsupportedGrid
                identities.add(identity)
                kind = reader.cls()
                if kind == "VtString":
                    stored_value = reader.string()
                elif kind == "VtDouble":
                    number = struct.unpack("<d", reader.take(8))[0]
                    if not math.isfinite(number):
                        raise CorruptedFileError("Nonfinite legacy chart value")
                    if reader.take(2) != b"\xff\xff":
                        raise _UnsupportedGrid
                    stored_value = number
                else:
                    raise _UnsupportedGrid
                reader.cls("VtValue")
                reader.cls("VtObject")
            if collection_header:
                cell: StoredGridCell = {
                    "row": slot // columns,
                    "column": slot % columns,
                    "object_id": None if identity == 0xFFFFFFFF else identity,
                    "storage_type": kind,
                    "value": stored_value,
                    "offset": start,
                    "end_offset": reader.offset,
                    "payload_hex": "",
                }
                if max_metadata_bytes is not None:
                    metadata_bytes += len(
                        json.dumps(cell, ensure_ascii=False).encode("utf-8")
                    ) + 2 * (reader.offset - start)
                    if metadata_bytes > max_metadata_bytes:
                        raise NotSupportedError("Legacy chart metadata byte limit")
                cell["payload_hex"] = payload[start : reader.offset].hex()
                stored_cells.append(cell)
            else:
                if isinstance(stored_value, float):
                    cells.append(
                        str(int(stored_value))
                        if stored_value.is_integer()
                        else repr(stored_value)
                    )
                else:
                    cells.append(stored_value)
        if collection_header:
            return {
                "type": "chart",
                "chart_type": "",
                "chart_types": [],
                "storage_format": "legacyDataGrid",
                "title": "",
                "series": [],
                "supported": False,
                "unsupported_reasons": ["Legacy grid series orientation is unresolved"],
                "source_part": "Contents",
                "source_object": {},
                "workbooks": [],
                "stored_grid": {
                    "rows": rows,
                    "columns": columns,
                    "collection_header": collection_header,
                    "offset": grid_offset,
                    "end_offset": reader.offset,
                    "cells": stored_cells,
                },
            }
        series: list[ChartSeries] = []
        for column in range(1, columns):
            item: ChartSeries = {
                "name": cells[column] or "",
                "categories": {},
                "category_levels": [],
                "values": {},
                "x": {},
                "y": {},
                "bubble": {},
                "formulas": {},
            }
            for row in range(1, rows):
                checkpoint()
                label = cells[row * columns]
                point = cells[row * columns + column]
                if label is not None:
                    item["categories"][row - 1] = label
                if point is not None:
                    item["values"][row - 1] = point
            series.append(item)
        return {
            "type": "chart",
            "chart_type": "",
            "chart_types": [],
            "storage_format": "legacyDataGrid",
            "title": "",
            "series": series,
            "supported": True,
            "unsupported_reasons": [],
            "source_part": "Contents",
            "source_object": {},
            "workbooks": [],
        }
    except _UnsupportedGrid:
        return None
