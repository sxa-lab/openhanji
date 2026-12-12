"""Read recognized chart caches from embedded OLE storage without execution."""

from __future__ import annotations

import io
import struct
import xml.etree.ElementTree as ET
from collections.abc import Callable

import olefile

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwpx_charts import MAX_CHART_POINTS, ChartData, extract_chart
from openhanji.parsers.hwpx_support import BoundedXmlBuilder, _strip_ns
from openhanji.parsers.legacy_chart import read_legacy_grid

_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")


def read_chart(
    payload: bytes,
    *,
    max_part_bytes: int,
    max_document_bytes: int,
    max_parts: int,
    max_depth: int,
    max_elements: int,
    checkpoint: Callable[[], None],
) -> tuple[ChartData, int, int] | None:
    """Return cached chart data, decoded bytes and XML element count, or no chart."""
    checkpoint()
    if payload.startswith(_SIGNATURE):
        offset = 0
    elif payload[4:12] == _SIGNATURE:
        if struct.unpack_from("<I", payload)[0] != len(payload) - 4:
            raise CorruptedFileError("Invalid embedded OLE payload length")
        offset = 4
    else:
        return None
    try:
        with (
            io.BytesIO(payload[offset:]) as storage,
            olefile.OleFileIO(storage) as embedded,
        ):
            if len(embedded.listdir()) > max_parts:
                raise NotSupportedError("Embedded chart OLE part count limit")
            part = "OOXMLChartContents"
            if not embedded.exists(part):
                if not embedded.exists("Contents"):
                    return None
                size = embedded.get_size("Contents")
                if size > min(max_part_bytes, max_document_bytes):
                    raise NotSupportedError("Legacy chart data byte limit")
                with embedded.openstream("Contents") as stream:
                    chunks = []
                    total = 0
                    while True:
                        checkpoint()
                        chunk = stream.read(min(65536, size - total + 1))
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > size:
                            raise CorruptedFileError("Invalid legacy chart stream size")
                        chunks.append(chunk)
                if total != size:
                    raise CorruptedFileError("Truncated legacy chart stream")
                data = read_legacy_grid(
                    b"".join(chunks),
                    max_points=min(MAX_CHART_POINTS, max_elements),
                    checkpoint=checkpoint,
                    max_metadata_bytes=max_document_bytes - total,
                )
                return (data, total, 0) if data is not None else None
            size = embedded.get_size(part)
            if size > min(max_part_bytes, max_document_bytes):
                raise NotSupportedError("Embedded chart XML byte limit")
            builder = BoundedXmlBuilder(
                max_depth, max_elements, checkpoint, context="HWP chart"
            )
            parser = ET.XMLParser(target=builder)
            total = 0
            with embedded.openstream(part) as stream:
                while True:
                    checkpoint()
                    chunk = stream.read(min(65536, size - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > size:
                        raise CorruptedFileError("Invalid embedded chart stream size")
                    parser.feed(chunk)
            if total != size:
                raise CorruptedFileError("Truncated embedded chart XML")
            root = parser.close()
            if _strip_ns(root.tag) != "chartSpace":
                raise CorruptedFileError("Invalid embedded chart XML root")
            data = extract_chart(root, checkpoint=checkpoint)
            data["source_part"] = part
            for element in root.iter():
                checkpoint()
                if _strip_ns(element.tag) == "externalData":
                    if len(data["workbooks"]) >= MAX_CHART_POINTS:
                        raise NotSupportedError(
                            "Embedded chart workbook reference count limit"
                        )
                    data["workbooks"].append(
                        {
                            "status": "unresolved",
                            "relationship_id": next(
                                (
                                    value
                                    for key, value in element.attrib.items()
                                    if _strip_ns(key) == "id"
                                ),
                                "",
                            ),
                            "source_part": part,
                        }
                    )
            return data, total, builder.elements
    except (OSError, ValueError, struct.error, ET.ParseError) as exc:
        raise CorruptedFileError("Malformed embedded chart storage or XML") from exc
