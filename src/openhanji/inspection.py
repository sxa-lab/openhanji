"""Content-free container inspection with optional bounded HWP record inventory."""

from __future__ import annotations

import pathlib
import re
import struct
import zipfile
from collections import Counter

import olefile

from openhanji.exceptions import CorruptedFileError, NotSupportedError, OpenHanjiError
from openhanji.inputs import DEFAULT_MAX_INPUT_BYTES, Input, detect_format, input_path
from openhanji.parsers.hwp_distribution import decode_distribution
from openhanji.parsers.hwp_records import Limits, decompress, records


def inspect_document(
    source: Input,
    *,
    include_records: bool = False,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> dict[str, object]:
    """Inspect structure without returning body text, asset bytes, or properties.

    Record offsets refer to decoded HWP streams, not OLE file offsets. This
    inventory is not a completeness assessment or full document validation.
    """
    try:
        with input_path(source, max_input_bytes) as path:
            format_name = detect_format(path)
            if format_name == "hwp":
                return _inspect_hwp(path, include_records)
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
                return {
                    "format": "hwpx",
                    "version": None,
                    "protection": {
                        "encrypted_entries": any(e.flag_bits & 1 for e in entries)
                    },
                    "entries": [
                        {
                            "name": e.filename,
                            "size": e.file_size,
                            "compressed_size": e.compress_size,
                        }
                        for e in entries
                    ],
                    "features": {
                        "sections": sum(
                            bool(re.fullmatch(r"Contents/section\d+\.xml", e.filename))
                            for e in entries
                        )
                    },
                    "diagnostic_count": 0,
                    "validation": "container inventory only",
                }
    except OpenHanjiError:
        raise
    except (OSError, ValueError, IndexError, struct.error, zipfile.BadZipFile) as exc:
        raise CorruptedFileError(
            f"Invalid document container: {type(exc).__name__}"
        ) from exc


def _inspect_hwp(path: pathlib.Path, include_records: bool) -> dict[str, object]:
    limits = Limits()
    with olefile.OleFileIO(str(path), raise_defects=olefile.DEFECT_INCORRECT) as ole:
        if ole.get_size("FileHeader") != 256:
            raise CorruptedFileError("Invalid HWP FileHeader size")
        with ole.openstream("FileHeader") as stream:
            header = stream.read()
        version, flags = struct.unpack_from("<II", header, 32)
        protected = flags & ((1 << 1) | (1 << 4) | (1 << 8) | (1 << 10) | (1 << 13))
        entries = [
            {"name": "/".join(name), "size": ole.get_size(name)}
            for name in ole.listdir()
        ]
        storage = "ViewText" if flags & 4 else "BodyText"
        result: dict[str, object] = {
            "format": "hwp",
            "version": ".".join(
                str((version >> shift) & 255) for shift in (24, 16, 8, 0)
            ),
            "flags": flags,
            "protection": {
                "password": bool(flags & 2),
                "distribution": bool(flags & 4),
                "drm": bool(flags & ((1 << 4) | (1 << 8))),
                "private_security": bool(flags & ((1 << 10) | (1 << 13))),
            },
            "entries": entries,
            "features": {
                "sections": sum(
                    bool(
                        re.fullmatch(storage + r"/Section\d+", e["name"], re.IGNORECASE)
                    )
                    for e in entries
                )
            },
            "diagnostic_count": 0,
            "validation": "container inventory only",
        }
        if not include_records:
            return result
        if protected:
            raise NotSupportedError(
                "Record inspection of password/DRM-protected HWP is unsupported"
            )
        inventory: list[dict[str, object]] = []
        counts: Counter[str] = Counter()
        total_bytes = 0
        for entry in entries:
            name = entry["name"]
            if name != "DocInfo" and not re.fullmatch(
                storage + r"/Section\d+", name, re.IGNORECASE
            ):
                continue
            limit = min(limits.stream_bytes, limits.document_bytes - total_bytes)
            if entry["size"] > limit:
                raise NotSupportedError(f"{name}: inspection byte limit")
            with ole.openstream(name) as stream:
                data = stream.read()
            if len(data) != entry["size"]:
                raise CorruptedFileError(f"{name}: truncated stream")
            if flags & 4 and name != "DocInfo":
                data = decode_distribution(
                    data, name, compressed=bool(flags & 1), limit=limit
                )
            elif flags & 1:
                data = decompress(data, name, limit)
            total_bytes += len(data)
            for record in records(data, name, limits):
                if len(inventory) >= limits.records:
                    raise NotSupportedError("Inspection document record limit")
                inventory.append(
                    {
                        "stream": name,
                        "offset": record.offset,
                        "tag": record.tag,
                        "level": record.level,
                        "length": len(record.payload),
                    }
                )
                counts[str(record.tag)] += 1
        result["records"] = inventory
        result["record_tag_counts"] = dict(counts)
        result["validation"] = "record framing only; extraction semantics not validated"
        return result
