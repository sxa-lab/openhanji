"""HWP-specific document-wide indexes; independent of HWPX XML decoding."""

from __future__ import annotations

import json
import struct
from collections.abc import Callable
from dataclasses import dataclass, replace

from openhanji.exceptions import (
    CorruptedFileError,
    NotSupportedError,
    ProtectedDocumentError,
)
from openhanji.parsers.hwp_records import Reader, Record, decode_utf16
from openhanji.parsers.hwp_revision_metadata import (
    complete_revision_record,
    link_revision_metadata,
    revision_metadata,
)


def validate_file_header(data: bytes) -> tuple[int, int]:
    if len(data) != 256 or data[:32] != b"HWP Document File".ljust(32, b"\0"):
        raise CorruptedFileError("Invalid HWP FileHeader")
    version, flags = struct.unpack_from("<II", data, 32)
    if version >> 24 != 5 or (version >> 16) & 255 not in (0, 1):
        raise NotSupportedError(f"Unsupported HWP version: {version:08x}")
    if flags & ((1 << 1) | (1 << 4) | (1 << 8) | (1 << 10) | (1 << 13)):
        raise ProtectedDocumentError(
            "Encrypted, DRM or private-security HWP is not supported"
        )
    if flags >> 18:
        raise NotSupportedError("Unsupported HWP FileHeader flags")
    return version, flags


def asset_paths(
    names: list[list[str]], filename: str, *, storage: bool = False
) -> list[str]:
    expected = filename.casefold()
    stem = expected.split(".")[0]
    return [
        "/".join(name)
        for name in names
        if len(name) == 2
        and name[0].casefold() == "bindata"
        and (
            name[1].casefold() == expected
            or (storage and name[1].casefold().split(".")[0] == stem)
        )
    ]


@dataclass(frozen=True)
class Asset:
    kind: int
    compression: int
    storage_id: int | None = None
    extension: str | None = None


def asset_compressed(entry: Asset, document_compressed: bool) -> bool:
    return entry.compression == 1 or (entry.compression == 0 and document_compressed)


def asset(record: Record) -> Asset:
    reader = Reader(record.payload, record.context)
    flags = reader.number("H")
    kind = flags & 15
    storage_id = None
    extension = None
    if kind == 0:
        reader.string()
        reader.string()
    elif kind in (1, 2):
        storage_id = reader.number("H")
        if kind == 1:
            extension = reader.string().lower()
    return Asset(kind, (flags >> 4) & 3, storage_id, extension)


@dataclass(frozen=True)
class CharFormat:
    faces: tuple[int, ...]
    size: float
    flags: int
    color: int


@dataclass(frozen=True)
class ParaFormat:
    align: str | None
    kind: int
    level: int
    numbering: int


@dataclass(frozen=True)
class Style:
    name: str
    para: int
    char: int


@dataclass(frozen=True)
class NumberLevel:
    flags: int
    font_ref: int
    format: str
    start: int = 1


@dataclass(frozen=True)
class Numbering:
    levels: tuple[NumberLevel, ...]
    start: int = 1


@dataclass(frozen=True)
class Bullet:
    flags: int
    font_ref: int
    character: str


def number_level(reader: Reader) -> NumberLevel:
    flags = reader.number("I")
    reader.take(4)  # signed width/distance fields
    font_ref = reader.number("I")
    return NumberLevel(flags, font_ref, reader.string())


def numbering(record: Record, version: int) -> Numbering:
    r = Reader(record.payload, record.context)
    levels = [number_level(r) for _ in range(7)]
    start = r.number("H")
    levels = [replace(level, start=start) for level in levels]
    if version >= 0x05000205:
        levels = [replace(level, start=r.number("I")) for level in levels]
    if version >= 0x05010000:
        extended = [number_level(r) for _ in range(3)]
        levels.extend(replace(level, start=r.number("I")) for level in extended)
    return Numbering(tuple(levels), start)


def docinfo_leaf(record: Record, parent: int | None) -> dict[str, object] | None:
    data = record.payload
    if record.tag == 32 and parent == 30 and len(data) == 1032:
        return {"track_change_flags": struct.unpack_from("<I", data)[0]}
    if record.tag == 92 and parent == 17 and len(data) == 22:
        keys = (
            "width",
            "line_type",
            "line_width",
            "line_color",
            "fill_color",
            "active_color",
            "trailing_word_raw",
        )
        return {
            "memo_shape": dict(
                zip(keys, struct.unpack("<IBBIIII", data), strict=True)
            )
        }
    return None


class DocInfo:
    def __init__(
        self,
        items: list[Record],
        unknown: Callable[[str, str], None],
        version: int = 0x05000302,
        *,
        max_metadata_bytes: int = 256 * 1024 * 1024,
        checkpoint: Callable[[], None] = lambda: None,
    ) -> None:
        self.annotations: list[dict[str, object]] = []
        definition_counts: dict[int, int] = {}
        self.retained_bytes = 0
        self.assets: list[Asset] = []
        self.fonts: list[list[str]] = [[] for _ in range(7)]
        self.chars: list[CharFormat] = []
        self.paras: list[ParaFormat] = []
        self.styles: list[Style] = []
        self.numberings: list[Numbering] = []
        self.bullets: list[Bullet] = []
        counts: list[int] = []
        faces: list[str] = []
        skipped_level: int | None = None
        ancestors: list[Record] = []

        def reserve(size: int) -> None:
            self.retained_bytes += size
            if self.retained_bytes > max_metadata_bytes:
                raise NotSupportedError("HWP DocInfo metadata byte limit")

        for position, record in enumerate(items):
            checkpoint()
            while ancestors and ancestors[-1].level >= record.level:
                ancestors.pop()
            revision_scope = record.level == 0 or (
                bool(ancestors)
                and ancestors[-1].tag == 17
                and record.level == ancestors[-1].level + 1
            )
            parent = ancestors[-1].tag if ancestors else None
            ancestors.append(record)
            skipped = skipped_level is not None and record.level > skipped_level
            formatting = record.tag in {17, 19, 21, 23, 24, 25, 26} and not skipped
            definition: dict[str, object] = {
                "type": "formatting_definition" if formatting else "native_record",
                "source": "DocInfo",
                "source_ref": record.context,
                "record_tag": record.tag,
                "level": record.level,
                "payload_hex": record.payload.hex(),
            }
            has_children = (
                position + 1 < len(items) and items[position + 1].level > record.level
            )
            metadata = None
            if (
                version >= 0x05000302
                and revision_scope
                and record.tag in {96, 97}
                and not skipped
            ):
                index = definition_counts.get(record.tag, 0) + 1
                definition_counts[record.tag] = index
                definition["revision_id"] = str(index)
                metadata = revision_metadata(record)
                if metadata is not None:
                    definition["revision_metadata"] = metadata
            leaf = None
            if not skipped and record.level == 1 and not has_children:
                leaf = docinfo_leaf(record, parent)
                if leaf is not None:
                    definition.update(leaf)
            if formatting:
                definition["definition_id"] = str(definition_counts.get(record.tag, 0))
                definition_counts[record.tag] = definition_counts.get(record.tag, 0) + 1
            reserve(len(json.dumps(definition).encode("utf-8")))
            self.annotations.append(definition)
            if skipped:
                continue
            skipped_level = None
            if leaf is not None:
                continue
            r = Reader(record.payload, record.context)
            if record.tag == 17:
                if len(record.payload) < 60 or len(record.payload) % 4:
                    raise CorruptedFileError(f"{record.context}: invalid ID mappings")
                counts = [r.number("I") for _ in range(len(record.payload) // 4)]
            elif record.tag == 18:
                self.assets.append(asset(record))
            elif record.tag == 19:
                flags = r.number("B")
                faces.append(r.string())
                if flags & 0x80:
                    r.take(1)
                    r.string()
                if flags & 0x40:
                    r.take(10)
                if flags & 0x20:
                    r.string()
            elif record.tag == 21:
                ids = tuple(r.number("H") for _ in range(7))
                r.take(28)
                size = r.number("i") / 100
                if size < 0:
                    raise CorruptedFileError(f"{record.context}: invalid font size")
                flags = r.number("I")
                r.take(2)
                color = r.number("I")
                r.take(12)
                if version >= 0x05000201:
                    r.take(2)
                if version >= 0x05000300:
                    r.take(4)
                self.chars.append(CharFormat(ids, size, flags, color))
            elif record.tag == 23:
                self.numberings.append(numbering(record, version))
            elif record.tag == 24:
                flags = r.number("I")
                r.take(4)
                font_ref = r.number("I")
                character = decode_utf16(r.take(2), record.context)
                self.bullets.append(Bullet(flags, font_ref, character))
                # Image/check-bullet extensions do not alter generic list kind.
            elif record.tag == 25:
                flags = r.number("I")
                r.take(26)
                numbering_ref = r.number("H")
                r.take(10)
                if version >= 0x05000107:
                    r.take(4)
                if version >= 0x05000205:
                    r.take(8)
                level = (flags >> 25) & 7
                # Observed HWP 5.1 extended levels saturate the legacy field at six.
                if version >= 0x05010000 and len(record.payload) == 58:
                    extended = r.number("I")
                    if level == 6 and 7 <= extended <= 9:
                        level = extended
                align = {
                    0: "justify",
                    1: "left",
                    2: "right",
                    3: "center",
                    4: "distribute",
                    5: "distribute",
                }.get((flags >> 2) & 7)
                self.paras.append(
                    ParaFormat(align, (flags >> 23) & 3, level, numbering_ref)
                )
            elif record.tag == 26:
                name = r.string()
                english = r.string()
                r.take(4)
                self.styles.append(Style(name or english, r.number("H"), r.number("H")))
            elif metadata is not None:
                skipped_level = record.level
                if has_children or not complete_revision_record(record, metadata):
                    unknown(
                        record.context,
                        "partially decoded HWP revision record; raw fields retained",
                    )
            elif record.tag not in {16, 20, 22, 23, 24, 27, 30, 31, 94}:
                skipped_level = record.level
                unknown(
                    record.context,
                    "unsupported DocInfo record; extraction may be partial",
                )
        link_revision_metadata(self.annotations, counts, checkpoint, reserve, unknown)
        if counts:
            for index, actual in (
                (0, len(self.assets)),
                (9, len(self.chars)),
                (11, len(self.numberings)),
                (12, len(self.bullets)),
                (13, len(self.paras)),
                (14, len(self.styles)),
            ):
                if counts[index] != actual:
                    raise CorruptedFileError(
                        "DocInfo: declared table counts do not match records"
                    )
        if faces or (counts and sum(counts[1:8])):
            if not counts or sum(counts[1:8]) != len(faces):
                raise CorruptedFileError(
                    "DocInfo: font counts do not match ID mappings"
                )
            offset = 0
            for language, count in enumerate(counts[1:8]):
                self.fonts[language] = faces[offset : offset + count]
                offset += count
