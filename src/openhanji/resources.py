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
from openhanji.parsers.hwpx_charts import workbook_sources
from openhanji.parsers.hwpx_support import _strip_ns


@dataclass(frozen=True)
class ResourceReference:
    """An embedded payload occurrence, ordered within its document source."""

    source_path: str
    source_ref: str
    object_type: str
    reference_id: str
    source_order: int = 0
    via_parts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Resource:
    payload: bytes
    resource_id: str
    source_path: str
    format: str
    kind: Literal["image", "embedded"]
    source_paths: tuple[str, ...] = ()
    references: tuple[ResourceReference, ...] = ()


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


def _hwpx_references(
    parser: HwpxParser,
    archive: zipfile.ZipFile,
    names: list[str],
    targets: set[str],
    content: str | None,
    manifest: ET.Element | None,
    limits: ResourceLimits,
) -> dict[str, list[ResourceReference]]:
    name_set = set(names)
    aliases: dict[str, set[str]] = {}
    explicit: dict[str, set[str]] = {}
    for target in targets:
        stem = target.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        aliases.setdefault(stem, set()).add(target)
        match = re.search(r"(\d+)", stem)
        if match:
            digits = match.group(1).lstrip("0") or "0"
            aliases.setdefault(digits, set()).add(target)
    if manifest is not None and content is not None:
        for item in manifest.iter():
            if _strip_ns(item.tag) != "item" or item.get("id") is None:
                continue
            candidates = explicit.setdefault(item.get("id", ""), set())
            href = item.get("href", "")
            parsed = urlsplit(href)
            if parsed.scheme or parsed.netloc:
                continue
            target = (
                href
                if href in name_set
                else posixpath.normpath(
                    posixpath.join(posixpath.dirname(content), href)
                )
            )
            _safe_path(target)
            candidates.add(target)
    result: dict[str, list[ResourceReference]] = {}
    owners = {
        "pic",
        "ole",
        "video",
        "chart",
        "rect",
        "ellipse",
        "polygon",
        "curve",
        "arc",
        "line",
        "container",
        "gso",
    }
    spine: list[str] = []
    if manifest is not None:
        for item in manifest.iter():
            if _strip_ns(item.tag) != "itemref" or not item.get("idref"):
                continue
            candidates = explicit.get(item.get("idref", ""), set())
            if len(candidates) != 1 or not candidates <= name_set:
                raise CorruptedFileError(
                    "Missing or ambiguous resource section reference"
                )
            spine.append(next(iter(candidates)))
    count = 0
    position = 0
    chart_workbooks: dict[str, list[dict[str, object]]] = {}
    for source in parser._section_files(names, {"spine": spine}):
        _safe_path(source)
        root = parser._read_xml(archive, source)
        pending: list[tuple[ET.Element, str, tuple[str, str] | None]] = [
            (root, "/" + _strip_ns(root.tag), None)
        ]
        while pending:
            element, location, owner = pending.pop()
            tag = _strip_ns(element.tag)
            if tag in owners:
                owner = (tag, location)
            chart_reference = element.get("chartIDRef") if tag == "chart" else None
            if chart_reference is not None:
                chart_part = parser._match_name(chart_reference, names)
                if chart_part is None:
                    raise CorruptedFileError(
                        f"Missing chart resource part: {chart_reference}"
                    )
                _safe_path(chart_part)
                if chart_part not in chart_workbooks:
                    chart_workbooks[chart_part] = workbook_sources(
                        parser._read_xml(archive, chart_part),
                        chart_part,
                        name_set,
                        lambda part: parser._read_xml(archive, part),
                        checkpoint=parser._checkpoint,
                    )
                for workbook in chart_workbooks[chart_part]:
                    if workbook["status"] == "external":
                        continue
                    workbook_target = workbook.get("part")
                    relationship_part = workbook["relationship_source"]
                    if (
                        workbook["status"] != "resolved"
                        or workbook_target not in targets
                    ):
                        raise CorruptedFileError(
                            "Unresolved embedded chart workbook resource"
                        )
                    assert isinstance(workbook_target, str) and isinstance(
                        relationship_part, str
                    )
                    count += 1
                    if count > limits.records:
                        raise NotSupportedError("Resource reference count limit")
                    result.setdefault(workbook_target, []).append(
                        ResourceReference(
                            source,
                            location,
                            "chart_workbook",
                            chart_reference,
                            position,
                            (chart_part, relationship_part),
                        )
                    )
            reference = element.get("binaryItemIDRef")
            if reference is not None:
                count += 1
                if count > limits.records:
                    raise NotSupportedError("Resource reference count limit")
                candidates = explicit.get(reference, aliases.get(reference, set()))
                if reference in explicit and not candidates:
                    pass
                elif len(candidates) != 1 or not candidates <= targets:
                    raise CorruptedFileError(
                        f"{source}: missing or ambiguous resource reference: "
                        f"{reference}"
                    )
                else:
                    target = next(iter(candidates))
                    object_type, source_ref = owner or (tag, location)
                    result.setdefault(target, []).append(
                        ResourceReference(
                            source, source_ref, object_type, reference, position
                        )
                    )
            pending.extend(
                (child, f"{location}/{_strip_ns(child.tag)}[{index}]", owner)
                for index, child in reversed(list(enumerate(element)))
            )
            position += 1
    return result


def _hwpx(
    path: pathlib.Path, limits: ResourceLimits, with_references: bool
) -> list[tuple[str, bytes, tuple[ResourceReference, ...]]]:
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
        root = None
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
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        "application/vnd.ms-excel.sheet.macroenabled.12",
                        "application/vnd.ms-excel",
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
        references = (
            _hwpx_references(parser, archive, names, targets, content, root, limits)
            if with_references
            else {}
        )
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
            result.append((target, data, tuple(references.get(target, []))))
        return result


def _hwp(
    path: pathlib.Path, limits: ResourceLimits, with_references: bool
) -> list[tuple[str, bytes, tuple[ResourceReference, ...]]]:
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
        entry_paths: dict[int, str] = {}
        for entry_index, entry in enumerate(entries, 1):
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
            entry_paths[entry_index] = matches[0]
        for name in names:
            if name and name[0].casefold() == "bindata":
                target = "/".join(name)
                _safe_path(target)
                if target not in policies:
                    raise CorruptedFileError(
                        f"Unindexed HWP resource has no compression policy: {target}"
                    )
        references: dict[str, list[ResourceReference]] = {}
        if with_references:
            storage = "ViewText" if flags & 4 else "BodyText"
            sections = sorted(
                (
                    "/".join(name)
                    for name in names
                    if re.fullmatch(
                        storage + r"/Section\d+", "/".join(name), re.IGNORECASE
                    )
                ),
                key=lambda path: int(path.rsplit("/", 1)[1][7:]),
            )
            numbers = {int(path.rsplit("/", 1)[1][7:]) for path in sections}
            if len(numbers) != len(sections):
                raise CorruptedFileError("Duplicate HWP resource section numbers")
            source_order = 0
            for section in sections:
                data = ctx.read(section, ctx.compressed, distribution=bool(flags & 4))
                for record in ctx.record_list(data, section):
                    source_order += 1
                    if record.tag not in {84, 85}:
                        continue
                    offset = 12 if record.tag == 84 else 71
                    object_type = "ole" if record.tag == 84 else "picture"
                    if len(record.payload) < offset + 2:
                        raise CorruptedFileError(
                            f"{record.context}: truncated {object_type} reference"
                        )
                    reference = struct.unpack_from("<H", record.payload, offset)[0]
                    if not 1 <= reference <= len(entries):
                        raise CorruptedFileError(
                            f"{record.context}: missing BinData reference"
                        )
                    if entries[reference - 1].kind == 0:
                        continue
                    target = entry_paths[reference]
                    references.setdefault(target, []).append(
                        ResourceReference(
                            section,
                            record.context,
                            object_type,
                            str(reference),
                            source_order,
                        )
                    )
        return [
            (target, ctx.read(target, compressed), tuple(references.get(target, [])))
            for target, compressed in sorted(policies.items())
        ]


def load_resources(
    source: Input,
    *,
    limits: ResourceLimits | None = None,
    with_references: bool = False,
) -> list[Resource]:
    """Load unique embedded bytes with all source paths; never fetch linked data.

    Limits cover input, container entries, expanded parts and aggregate decoded
    bytes (including metadata). Optional references cover HWP picture/OLE records
    and HWPX binary-item/chart-workbook references. They identify source occurrences,
    not rendered placement, and do not decode embedded objects.
    """
    policy = limits or ResourceLimits()
    try:
        with input_path(source, policy.input_bytes) as path:
            payloads = (
                _hwp(path, policy, with_references)
                if detect_format(path) == "hwp"
                else _hwpx(path, policy, with_references)
            )
    except FileNotFoundError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, OSError, ValueError) as exc:
        raise CorruptedFileError(f"Cannot extract resources: {exc}") from exc
    grouped: dict[str, tuple[bytes, list[str], list[ResourceReference]]] = {}
    for path_name, data, references in payloads:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in grouped:
            grouped[digest] = (data, [], [])
        grouped[digest][1].append(path_name)
        grouped[digest][2].extend(references)
    result = []
    for digest, (data, paths, source_references) in grouped.items():
        fmt, kind = _identify(data)
        source_references.sort(key=lambda ref: ref.source_order)
        result.append(
            Resource(
                data,
                digest,
                paths[0],
                fmt,
                kind,
                tuple(paths),
                tuple(source_references),
            )
        )
    return result
