"""Bounded extraction of embedded source resources, without object interpretation.

Payloads are decoded container streams, not conversions. External links are never
followed. This eager API closes the source container before returning.
"""

from __future__ import annotations

import hashlib
import pathlib
import posixpath
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import olefile

from openhanji.exceptions import (
    CorruptedFileError,
    NotSupportedError,
    ProtectedDocumentError,
)
from openhanji.inputs import Input, detect_format, input_path
from openhanji.options import ResourceLimits
from openhanji.parsers.hwp import Context, HwpParser
from openhanji.parsers.hwp_records import Limits
from openhanji.parsers.hwp_support import asset
from openhanji.parsers.hwpx import HwpxParser
from openhanji.parsers.hwpx_support import _strip_ns


@dataclass(frozen=True)
class Resource:
    payload: bytes
    resource_id: str
    source_path: str
    format: str
    kind: Literal["image", "embedded"]
    source_paths: tuple[str, ...] = ()


def _identify(data: bytes) -> tuple[str, Literal["image", "embedded"]]:
    for signature, fmt in (
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"\xff\xd8\xff", "jpg"),
        (b"GIF87a", "gif"),
        (b"GIF89a", "gif"),
        (b"II*\x00", "tiff"),
        (b"MM\x00*", "tiff"),
    ):
        if data.startswith(signature):
            return fmt, "image"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image"
    if len(data) >= 26 and data.startswith(b"BM"):
        return "bmp", "image"
    if data.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        return "ole", "embedded"
    if data.startswith(b"%PDF-"):
        return "pdf", "embedded"
    if data.startswith(b"PK\x03\x04"):
        return "zip", "embedded"
    return "bin", "embedded"


def _safe_path(path: str) -> None:
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or any(part in {"..", ""} for part in path.split("/"))
        or urlsplit(path).scheme
    ):
        raise CorruptedFileError(f"Unsafe resource path: {path}")


def _hwpx(path: pathlib.Path, limits: ResourceLimits) -> list[tuple[str, bytes]]:
    parser = HwpxParser()
    parser.max_parts = limits.parts
    parser.max_part_bytes = limits.part_bytes
    parser.max_document_bytes = limits.document_bytes
    parser.max_xml_depth = limits.depth
    parser.max_xml_elements = limits.xml_elements
    parser.max_text_units = limits.text_units
    with zipfile.ZipFile(path) as archive:
        parser._validate_archive(archive)
        names = archive.namelist()
        targets = {
            name
            for name in names
            if name.lower().startswith("bindata/") and not name.endswith("/")
        }
        content = next((name for name in names if name.endswith("content.hpf")), None)
        if content:
            root = parser._read_xml(archive, content)
            for item in root.iter():
                if _strip_ns(item.tag) != "item":
                    continue
                href = item.get("href", "")
                media = item.get("media-type", "").lower()
                # Manifest text/XML/scripts are document source, not attachments.
                if not (
                    media.startswith("image/")
                    or media
                    in {
                        "application/octet-stream",
                        "application/pdf",
                        "application/zip",
                        "application/x-ole-storage",
                        "application/x-oleobject",
                    }
                ):
                    continue
                parsed = urlsplit(href)
                if parsed.scheme or parsed.netloc:
                    continue  # Linked resources have no embedded payload.
                if parsed.query or parsed.fragment:
                    raise CorruptedFileError(f"Invalid resource target: {href}")
                target = (
                    href
                    if href in names
                    else posixpath.normpath(
                        posixpath.join(posixpath.dirname(content), href)
                    )
                )
                _safe_path(target)
                targets.add(target)
        result = []
        total = 0
        for target in sorted(targets):
            _safe_path(target)
            try:
                with archive.open(target) as stream:
                    data = stream.read(
                        min(limits.part_bytes, limits.document_bytes - total) + 1
                    )
            except KeyError as exc:
                raise CorruptedFileError(
                    f"Missing embedded resource: {target}"
                ) from exc
            total += len(data)
            if len(data) > limits.part_bytes or total > limits.document_bytes:
                raise NotSupportedError("Resource byte limit")
            result.append((target, data))
        return result


def _hwp(path: pathlib.Path, limits: ResourceLimits) -> list[tuple[str, bytes]]:
    parser = HwpParser()
    parser.limits = Limits(
        stream_bytes=limits.part_bytes,
        document_bytes=limits.document_bytes,
        records=limits.records,
        depth=limits.depth,
        text_units=limits.text_units,
    )
    with olefile.OleFileIO(str(path), raise_defects=olefile.DEFECT_INCORRECT) as ole:
        names = ole.listdir()
        if len(names) > limits.parts:
            raise NotSupportedError("Resource container entry limit")
        ctx = Context(parser, ole)
        header = ctx.read("FileHeader", False)
        if len(header) != 256 or header[:32] != b"HWP Document File".ljust(32, b"\0"):
            raise CorruptedFileError("Invalid HWP FileHeader")
        version, flags = struct.unpack_from("<II", header, 32)
        if version >> 24 != 5 or (version >> 16) & 255 not in (0, 1):
            raise NotSupportedError("Unsupported HWP version")
        if flags & ((1 << 1) | (1 << 4) | (1 << 8) | (1 << 10) | (1 << 13)):
            raise ProtectedDocumentError(
                "Encrypted, DRM or private-security HWP is not supported"
            )
        if flags >> 18:
            raise NotSupportedError("Unsupported HWP FileHeader flags")
        ctx.compressed = bool(flags & 1)
        entries = [
            asset(record)
            for record in ctx.record_list(
                ctx.read("DocInfo", ctx.compressed), "DocInfo"
            )
            if record.tag == 18
        ]
        policies: dict[str, bool] = {}
        for entry in entries:
            if entry.kind == 0:
                continue  # A link is not embedded and is never fetched.
            if entry.kind not in (1, 2) or entry.compression == 3:
                raise NotSupportedError("Unsupported HWP resource storage/compression")
            if entry.extension is not None and not re.fullmatch(
                "[a-z0-9]+", entry.extension
            ):
                raise CorruptedFileError("Unsafe HWP resource extension")
            stem = f"bin{entry.storage_id:04x}"
            expected = stem + (f".{entry.extension}" if entry.extension else "")
            matches = [
                "/".join(name)
                for name in names
                if len(name) == 2
                and name[0].casefold() == "bindata"
                and (
                    name[1].casefold() == expected
                    or (entry.kind == 2 and name[1].casefold().split(".")[0] == stem)
                )
            ]
            if len(matches) != 1:
                raise CorruptedFileError(
                    f"Missing or ambiguous HWP resource: {expected}"
                )
            compressed = entry.compression == 1 or (
                entry.compression == 0 and ctx.compressed
            )
            if matches[0] in policies and policies[matches[0]] != compressed:
                raise CorruptedFileError(
                    "Conflicting HWP resource compression policies"
                )
            policies[matches[0]] = compressed
        for name in names:
            if name and name[0].casefold() == "bindata":
                target = "/".join(name)
                _safe_path(target)
                if target not in policies:
                    raise CorruptedFileError(
                        f"Unindexed HWP resource has no compression policy: {target}"
                    )
        return [
            (target, ctx.read(target, compressed))
            for target, compressed in sorted(policies.items())
        ]


def load_resources(
    source: Input, *, limits: ResourceLimits | None = None
) -> list[Resource]:
    """Load unique embedded bytes with all source paths; never fetch linked data.

    Limits cover input, container entries, expanded parts and aggregate decoded
    bytes (including metadata). This is source extraction, not object association.
    """
    policy = limits or ResourceLimits()
    try:
        with input_path(source, policy.input_bytes) as path:
            payloads = (
                _hwp(path, policy)
                if detect_format(path) == "hwp"
                else _hwpx(path, policy)
            )
    except FileNotFoundError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, OSError, ValueError) as exc:
        raise CorruptedFileError(f"Cannot extract resources: {exc}") from exc
    grouped: dict[str, tuple[bytes, list[str]]] = {}
    for path_name, data in payloads:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in grouped:
            grouped[digest] = (data, [])
        grouped[digest][1].append(path_name)
    result = []
    for digest, (data, paths) in grouped.items():
        fmt, kind = _identify(data)
        result.append(Resource(data, digest, paths[0], fmt, kind, tuple(paths)))
    return result
