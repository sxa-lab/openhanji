"""Read-only HWP 5.x extraction into OpenHanji's shared model."""

from __future__ import annotations

import codecs
import json
import logging
import math
import pathlib
import re
import struct
from array import array
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any

import olefile

from openhanji.document import (
    Cell,
    Chart,
    Document,
    Drawing,
    ImageRef,
    Metadata,
    Paragraph,
    ParagraphStyle,
    Row,
    Run,
    Section,
    Table,
)
from openhanji.exceptions import (
    CorruptedFileError,
    NotSupportedError,
    OpenHanjiError,
    UnknownRecordError,
)
from openhanji.parsers.base import BaseParser
from openhanji.parsers.comments import resolve_threads
from openhanji.parsers.fields import (
    checkbox_properties,
    control_parameters,
    hyperlink_command_target,
    native_field_name,
)
from openhanji.parsers.hwp_charts import read_chart
from openhanji.parsers.hwp_comments import NativeComments, memo_number
from openhanji.parsers.hwp_distribution import decode_distribution
from openhanji.parsers.hwp_drawing_text import (
    arc_geometry,
    drawing_text_list,
    ellipse_geometry,
    line_geometry,
    polygon_geometry,
    rectangle_geometry,
)
from openhanji.parsers.hwp_numbering import HwpNumberingState
from openhanji.parsers.hwp_records import (
    Limits,
    Reader,
    Record,
    TextToken,
    check_cancelled,
    composed_text,
    control_id,
    decompress,
    ordinary_range,
    records,
    text_tokens,
)
from openhanji.parsers.hwp_revisions import History, UnsupportedHistory, section_history
from openhanji.parsers.hwp_support import (
    Asset,
    DocInfo,
    asset_compressed,
    asset_paths,
    validate_file_header,
)
from openhanji.parsers.hwpx_charts import validate_chart_cache
from openhanji.parsers.numbering import NUMBER_FORMATS, format_auto_number

logger = logging.getLogger(__name__)

Block = Paragraph | Table | ImageRef | Drawing | Chart


@dataclass
class FieldState:
    semantic: dict[str, object]
    href: str | None = None
    comment: dict[str, object] | None = None


@dataclass
class Node:
    record: Record
    children: list[Node] = field(default_factory=list)


def tree(
    items: list[Record], *, cancelled: Callable[[], bool] | None = None
) -> list[Node]:
    roots: list[Node] = []
    stack: list[Node] = []
    for index, record in enumerate(items):
        if index % 256 == 0:
            check_cancelled(cancelled)
        while stack and stack[-1].record.level >= record.level:
            stack.pop()
        if not stack and record.level != 0:
            raise CorruptedFileError(f"{record.context}: orphan nested record")
        if stack and record.level > stack[-1].record.level + 1:
            raise CorruptedFileError(f"{record.context}: skipped nesting level")
        node = Node(record)
        (stack[-1].children if stack else roots).append(node)
        stack.append(node)
    return roots


class _CancellationCallbackFailure(Exception):
    """Carry application exceptions through parser format-error handlers."""

    def __init__(self, error: Exception) -> None:
        self.error = error


class HwpParser(BaseParser):
    """HWP 5.x parser. Unsupported content warns or raises in strict mode."""

    limits = Limits()
    max_parts = 10_000
    max_xml_elements = 1_000_000
    cancelled: Callable[[], bool] | None = None

    def _poll_cancellation(self) -> bool:
        if self.cancelled is None:
            return False
        try:
            return self.cancelled()
        except Exception as exc:
            raise _CancellationCallbackFailure(exc) from exc

    def parse(self, path: pathlib.Path) -> Document:
        sections = list(self.iter_sections(path))
        return Document(metadata=self.metadata, sections=sections, report=self.report)

    def iter_sections(
        self, path: pathlib.Path, *, section_indices: frozenset[int] | None = None
    ) -> Iterator[Section]:
        """Yield decoded sections while owning the OLE handle until closed."""
        check_cancelled(self.cancelled)
        self.metadata = Metadata()
        self._start_report(path, "hwp")
        try:
            if not olefile.isOleFile(str(path)):
                with path.open("rb") as source:
                    prefix = source.read(32)
                if prefix.startswith(b"HWP Document File V3."):
                    raise NotSupportedError("HWP 3.x is not supported")
                raise CorruptedFileError("Not an OLE HWP container")
            with olefile.OleFileIO(
                str(path), raise_defects=olefile.DEFECT_INCORRECT
            ) as ole:
                if len(ole.listdir()) > self.max_parts:
                    raise NotSupportedError("HWP container part count limit")
                ctx = Context(self, ole)
                header = ctx.read("FileHeader", False)
                version, flags = validate_file_header(header)
                ctx.compressed = bool(flags & 1)
                ctx.version = version
                tracked = bool(flags & (1 << 14))
                ctx.docinfo = ctx.read("DocInfo", ctx.compressed)
                # Validate even currently uninterpreted DocInfo records.
                ctx.info = DocInfo(
                    ctx.record_list(ctx.docinfo, "DocInfo"),
                    ctx.unsupported,
                    ctx.version,
                    max_metadata_bytes=self.limits.document_bytes - ctx.total_bytes,
                    checkpoint=lambda: check_cancelled(self._poll_cancellation),
                )
                ctx.total_bytes += ctx.info.retained_bytes
                history_complete = True
                pending_changes = {
                    str(a["revision_id"])
                    for a in ctx.info.annotations
                    if a.get("record_tag") == 96 and "revision_id" in a
                }
                numbering_state = HwpNumberingState(
                    ctx.info,
                    lambda: check_cancelled(self._poll_cancellation),
                    self.limits.text_units,
                    ctx.missing,
                )
                ctx.assets = ctx.info.assets
                memo_annotations: list[dict[str, object]] = []
                memo_relations: list[dict[str, object]] = []
                if ole.exists("MemoExtended"):
                    memo_data = ctx.read("MemoExtended", ctx.compressed)
                    for item in ctx.record_list(memo_data, "MemoExtended"):
                        annotation: dict[str, object] = {
                            "type": "comment",
                            "element_type": "memo_relationships",
                            "source": "MemoExtended",
                            "source_ref": item.context,
                            "record_tag": item.tag,
                            "level": item.level,
                            "payload_hex": item.payload.hex(),
                        }
                        ctx.total_bytes += len(json.dumps(annotation).encode("utf-8"))
                        if ctx.total_bytes > self.limits.document_bytes:
                            raise NotSupportedError("HWP comment metadata byte limit")
                        memo_annotations.append(annotation)
                        if item.tag != 101 or item.level != 0:
                            ctx.comments.complete = False
                            ctx.unsupported(
                                item.context, "unsupported memo relationship record"
                            )
                            continue
                        reader = Reader(item.payload, item.context)
                        count = reader.number("I")
                        if len(item.payload) != 4 + 8 * count:
                            raise CorruptedFileError(
                                "Invalid MemoExtended relationship count"
                            )
                        for _ in range(count):
                            check_cancelled(self._poll_cancellation)
                            memo_relations.append(
                                {
                                    "id": str(reader.number("I")),
                                    "parent_id": str(reader.number("I")),
                                    "source": "MemoExtended",
                                    "source_ref": item.context,
                                }
                            )
                section_storage = "ViewText" if flags & 4 else "BodyText"
                self.metadata = ctx.metadata()
                image_sequence = 0
                paths = []
                for name in ole.listdir():
                    if (
                        len(name) == 2
                        and name[0].casefold() == section_storage.casefold()
                    ):
                        match = re.fullmatch(r"Section(\d+)", name[1], re.IGNORECASE)
                        if match:
                            paths.append((int(match[1]), "/".join(name)))
                if not paths:
                    raise CorruptedFileError(f"Missing {section_storage} sections")
                if len({number for number, _ in paths}) != len(paths):
                    raise CorruptedFileError(
                        f"Duplicate {section_storage} section numbers"
                    )
                self._validate_sections(section_indices, len(paths))
                definitions_emitted = False
                memos_emitted = False
                document_comments: list[dict[str, object]] = []
                for index, (_, name) in enumerate(sorted(paths)):
                    if section_indices is not None and index not in section_indices:
                        continue
                    roots = None
                    section = Section(index=index, source_path=name)

                    ctx.history = History()
                    history_name = f"ViewText/{name.rsplit('/', 1)[-1]}"
                    if tracked and (flags & 4 or not ole.exists(history_name)):
                        history_complete = False
                        ctx.unsupported(name, "HWP revision history stream unavailable")
                    elif tracked:
                        history_roots = tree(
                            ctx.record_list(
                                ctx.read(history_name, ctx.compressed), history_name
                            ),
                            cancelled=self._poll_cancellation,
                        )
                        history_metadata_start = ctx.total_bytes
                        try:
                            ctx.history = section_history(
                                history_roots,
                                ctx.info.annotations,
                                self.limits,
                                lambda: check_cancelled(self._poll_cancellation),
                                ctx.reserve_history,
                            )
                        except UnsupportedHistory as exc:
                            history_complete = False
                            ctx.total_bytes = history_metadata_start
                            ctx.unsupported(
                                history_name,
                                f"unsupported HWP history: {exc}; BodyText retained",
                            )
                        else:
                            pending_changes.difference_update(ctx.history.change_ids)
                            roots = history_roots
                            name = history_name
                            section.source_path = name
                            section.annotations.extend(ctx.history.annotations)
                    if roots is None:
                        roots = tree(
                            ctx.record_list(
                                ctx.read(
                                    name, ctx.compressed, distribution=bool(flags & 4)
                                ),
                                name,
                            ),
                            cancelled=self._poll_cancellation,
                        )

                    numbering_index = len(section.annotations)
                    if not definitions_emitted:
                        section.annotations.extend(ctx.info.annotations)
                        definitions_emitted = True
                    if not memos_emitted:
                        section.annotations.extend(memo_annotations)
                        memos_emitted = True
                    ctx.comments.index(roots)
                    section_fields: list[FieldState] = []
                    for node in roots:
                        if node.record.tag != 66:
                            if node.record.tag == 67:
                                raise CorruptedFileError(
                                    f"{node.record.context}: text outside paragraph"
                                )
                            ctx.unsupported(
                                node.record.context, "unsupported root record"
                            )
                            continue
                        section.blocks.extend(
                            ctx.paragraph(node, section, section_fields)
                        )
                    if section_fields:
                        ctx.unsupported(
                            name, "unterminated field span at section boundary"
                        )

                    def reserve_numbering(item: dict[str, object]) -> None:
                        ctx.reserve_metadata(
                            len(json.dumps(item).encode("utf-8")),
                            "HWP numbering metadata byte limit",
                        )

                    labels = numbering_state.section(
                        roots,
                        name,
                        context_complete=(
                            section_indices is None
                            or all(
                                previous in section_indices for previous in range(index)
                            )
                        ),
                        revision_context=tracked,
                        reserve=reserve_numbering,
                        ordinary_ranges={
                            str(item["source_ref"])
                            for item in section.annotations
                            if item.get("type") == "paragraph_range"
                        },
                        formatting_history=ctx.history.preserves_numbering(
                            roots,
                            ctx.info,
                            lambda: check_cancelled(self._poll_cancellation),
                        ),
                    )
                    section.annotations[numbering_index:numbering_index] = labels
                    ctx.comments.finish(section, memo_relations)
                    unresolved = ctx.history.finish_formatting_history(
                        (
                            visit.node
                            for visit in Document(sections=[section]).walk()
                            if isinstance(visit.node, Paragraph)
                        ),
                        section.annotations,
                        lambda: check_cancelled(self._poll_cancellation),
                    )
                    for kind, identifier, reason, shared in unresolved:
                        ctx.unsupported(
                            name,
                            f"{'shared ' if shared else ''}"
                            f"{'character' if kind == 18 else 'paragraph'} "
                            f"history {identifier}: {reason}",
                        )
                    document_comments.extend(ctx.comments.annotations)
                    image_sequence = ctx.reindex_images(
                        Document(sections=[section]), image_sequence
                    )
                    yield section
                resolve_threads(
                    document_comments,
                    memo_relations,
                    lambda: check_cancelled(self._poll_cancellation),
                    self.limits.depth,
                    complete=ctx.comments.complete,
                )
                resolved = {
                    c["comment_id"]
                    for c in document_comments
                    if c["thread_status"] == "resolved"
                }
                for comment in document_comments:
                    if comment["thread_status"] not in {"root", "resolved"}:
                        ctx.unsupported(
                            str(comment["source_ref"]),
                            "unresolved document memo identity or reply relationship",
                        )
                all_sections = section_indices is None or all(
                    index in section_indices for index in range(len(paths))
                )
                if all_sections and history_complete and pending_changes:
                    ctx.unsupported(
                        "DocInfo",
                        f"{len(pending_changes)} HWP changes without verified ranges",
                    )
                ctx.resolve_outline_links(all_sections)
                if all_sections and any(
                    relation["id"] not in resolved for relation in memo_relations
                ):
                    ctx.unsupported(
                        "MemoExtended",
                        "unresolved memo relationship in document",
                    )
        except _CancellationCallbackFailure as exc:
            raise exc.error
        except OpenHanjiError:
            raise
        except (OSError, ValueError, struct.error, OverflowError) as exc:
            raise CorruptedFileError(
                f"Invalid HWP container or field: {type(exc).__name__}"
            ) from exc


class Context:
    def __init__(self, parser: HwpParser, ole: Any) -> None:
        self.parser = parser
        self.ole = ole
        self.compressed = False
        self.version = 0
        self.total_bytes = 0
        self.total_records = 0
        self.total_xml_elements = 0
        self.docinfo = b""
        self.block_index = 0
        self.assets: list[Asset] = []
        self.asset_cache: dict[str, bytes] = {}
        self.info = DocInfo([], self.unsupported)
        self.reported: set[str] = set()
        self.outlines: dict[int, str | None] = {}
        self.other_instances = array("I")
        self.outline_links: list[tuple[str, int, dict[str, str]]] = []
        self.history = History()
        self.comments = NativeComments(
            lambda: check_cancelled(self.parser._poll_cancellation),
            self.unsupported,
            self.reserve_comment_metadata,
            self.raw_records,
            self.parser.limits.depth,
            max_text_units=self.parser.limits.text_units,
        )

    def reserve_metadata(self, size: int, message: str) -> None:
        self.total_bytes += size
        if self.total_bytes > self.parser.limits.document_bytes:
            raise NotSupportedError(message)

    def reserve_history(self, size: int) -> None:
        self.reserve_metadata(size, "HWP revision metadata byte limit")

    def reserve_comment_metadata(self, size: int) -> None:
        self.reserve_metadata(size, "HWP comment metadata byte limit")

    def unsupported(self, context: str, message: str) -> None:
        if self.parser.strict:
            raise UnknownRecordError(f"{context}: {message}")
        self.parser.report.add("unsupported_content", message, context)
        logger.warning("%s: %s", context, message)

    def read(self, path: str, compressed: bool, *, distribution: bool = False) -> bytes:
        if not self.ole.exists(path):
            raise CorruptedFileError(f"Missing required stream: {path}")
        size = self.ole.get_size(path)
        limit = min(
            self.parser.limits.stream_bytes,
            self.parser.limits.document_bytes - self.total_bytes,
        )
        if size > limit or limit < 0:
            raise NotSupportedError(f"{path}: stream/document byte limit")
        with self.ole.openstream(path) as stream:
            chunks: list[bytes] = []
            while True:
                check_cancelled(self.parser._poll_cancellation)
                chunk = stream.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            data = b"".join(chunks)
        if len(data) != size:
            raise CorruptedFileError(f"{path}: truncated OLE stream")
        if distribution:
            data = decode_distribution(data, path, compressed=compressed, limit=limit)
        elif compressed:
            data = decompress(
                data, path, limit, cancelled=self.parser._poll_cancellation
            )
        check_cancelled(self.parser._poll_cancellation)
        self.total_bytes += len(data)
        return data

    def record_list(self, data: bytes, name: str) -> list[Record]:
        found: list[Record] = []
        for record in records(
            data, name, self.parser.limits, cancelled=self.parser._poll_cancellation
        ):
            self.total_records += 1
            if self.total_records > self.parser.limits.records:
                raise NotSupportedError(f"{name}: document record limit")
            found.append(record)
        return found

    def paragraph(
        self,
        node: Node,
        section: Section,
        fields: list[FieldState] | None = None,
        *,
        owned_formatting_history: bool = False,
    ) -> list[Block]:
        check_cancelled(self.parser._poll_cancellation)
        reader = Reader(node.record.payload, node.record.context)
        header = reader.take(24 if self.version >= 0x05000302 else 22)
        para_ref = struct.unpack_from("<H", header, 8)[0]
        style_ref = header[10]
        spans: list[tuple[int, int]] = []
        tokens: list[TextToken] = []
        source_position = 0
        ranges: list[Node] = []
        controls: dict[str, list[Node]] = {}
        memo_numbers: list[int] = []
        for child in node.children:
            if id(child) in self.comments.nodes:
                continue
            tag = child.record.tag
            if tag == 67:
                fragment = text_tokens(
                    child.record.payload,
                    child.record.context,
                    self.parser.limits.text_units - source_position,
                    cancelled=self.parser._poll_cancellation,
                )
                tokens.extend(
                    fragment
                    if source_position == 0
                    else (
                        replace(t, position=t.position + source_position)
                        for t in fragment
                    )
                )
                source_position += len(child.record.payload) // 2
            elif tag == 68:
                if len(child.record.payload) % 8:
                    raise CorruptedFileError(
                        f"{child.record.context}: invalid character spans"
                    )
                spans.extend(struct.iter_unpack("<II", child.record.payload))
            elif tag == 71:
                Reader(child.record.payload, child.record.context).take(4)
                name = control_id(child.record.payload)
                if name == "%unk":
                    reader = Reader(child.record.payload, child.record.context)
                    reader.take(9)
                    command = reader.string()
                    reader.take(4)
                    memo_id = memo_number(command, reader.data[reader.pos :])
                    if memo_id is not None:
                        memo_numbers.append(memo_id)
                        name = "%%me"
                controls.setdefault(name, []).append(child)
            elif tag == 70:
                ranges.append(child)
            elif tag not in (68, 69):
                self.unsupported(
                    child.record.context,
                    "unsupported paragraph record; subtree skipped",
                )
        declared = struct.unpack_from("<I", header)[0] & 0x7FFFFFFF
        if source_position != declared and not (source_position == 0 and declared <= 1):
            raise CorruptedFileError(
                f"{node.record.context}: paragraph text count mismatch"
            )
        count = struct.unpack_from("<H", header, 14)[0]
        if (count or ranges) and node.record.context not in self.history.paragraphs:
            if len(ranges) != 1 or not self.paragraph_ranges(
                section, node, ranges[0], count, declared, tokens
            ):
                self.unsupported(
                    ranges[0].record.context if ranges else node.record.context,
                    "unsupported paragraph range",
                )
        if source_position > self.parser.limits.text_units:
            raise NotSupportedError(f"{node.record.context}: paragraph text unit limit")
        blocks: list[Block] = []
        buffer: list[Run] = []
        chunks: list[str] = []
        last_run_key: tuple[object, ...] | None = None
        field_stack: list[FieldState] = fields if fields is not None else []
        forbidden_positions = {
            t.position + 1 for t in tokens if t.units == 2 and t.code is None
        }
        if any(pos in forbidden_positions for pos, _ in spans):
            raise CorruptedFileError(
                f"{node.record.context}: character span splits surrogate pair"
            )
        previous_span = -1
        for position, _ in spans:
            if position <= previous_span or position >= max(source_position, 1):
                raise CorruptedFileError(
                    f"{node.record.context}: invalid character span position"
                )
            previous_span = position
        if spans and spans[0][0] != 0:
            raise CorruptedFileError(
                f"{node.record.context}: character spans must start at zero"
            )

        numbered_parent = 0 <= para_ref < len(self.info.paras) and self.info.paras[
            para_ref
        ].kind in (1, 2)

        def flush() -> None:
            nonlocal buffer, chunks, last_run_key
            if buffer or (numbered_parent and not blocks):
                if buffer:
                    buffer[-1].text = "".join(chunks)
                para = Paragraph(
                    text="".join(r.text for r in buffer),
                    runs=buffer,
                    index=self.next_index(),
                    source_ref=node.record.context,
                )
                self.paragraph_style(para, para_ref, style_ref, node.record.context)
                blocks.append(para)
                buffer = []
                chunks = []
                last_run_key = None

        rendered_units = 0

        def append_run(run: Run) -> None:
            nonlocal chunks, last_run_key, rendered_units
            rendered_units += len(run.text.encode("utf-16le")) // 2
            if rendered_units > self.parser.limits.text_units:
                raise NotSupportedError(
                    f"{node.record.context}: paragraph rendered text unit limit"
                )
            key = (
                (
                    run.bold,
                    run.italic,
                    run.underline,
                    run.font_size,
                    run.color,
                    run.font_face,
                    run.href,
                    run.children,
                    run.revision,
                    run.formatting,
                )
                if run.semantic is None
                else None
            )
            if buffer and key is not None and key == last_run_key:
                chunks.append(run.text)
            else:
                if buffer:
                    buffer[-1].text = "".join(chunks)
                buffer.append(run)
                chunks = [run.text]
                last_run_key = key

        formatting_history = self.formatting_history(
            node, tokens, spans, para_ref, section, memo_numbers,
            owned_formatting_history=owned_formatting_history
        )
        formatting_cache: dict[str | None, dict[str, object]] = {}
        span_index = -1
        history = self.history.paragraphs.get(node.record.context, [])
        history_index = 0
        for token_index, token in enumerate(tokens):
            if token_index % 1024 == 0:
                check_cancelled(self.parser._poll_cancellation)
            while (
                span_index + 1 < len(spans)
                and spans[span_index + 1][0] <= token.position
            ):
                span_index += 1
            if token.text:
                shape_ref = spans[span_index][1] if span_index >= 0 else None
                run = self.formatted_run(token.text, shape_ref, node.record.context)
                while (
                    history_index < len(history)
                    and history[history_index][1] <= token.position
                ):
                    history_index += 1
                if (
                    history_index < len(history)
                    and history[history_index][0] <= token.position
                ):
                    run.revision = history[history_index][2]
                if (
                    formatting_history is not None
                    and formatting_history[0] <= token.position < formatting_history[1]
                ):
                    _, _, original_ref, descriptor = formatting_history
                    original = self.formatted_run(
                        token.text, original_ref, node.record.context
                    )
                    snapshot = formatting_cache.get(original.font_face)
                    if snapshot is None:
                        snapshot = {
                            "kind": "character",
                            "change_id": descriptor["change_id"],
                            "source": descriptor["source"],
                            "change_ref": descriptor["change_ref"],
                            "original_character_shape_id": str(original_ref),
                            "original": {
                                "bold": original.bold,
                                "italic": original.italic,
                                "underline": original.underline,
                                "font_size": original.font_size,
                                "color": original.color,
                                "font_face": original.font_face,
                            },
                        }
                        self.reserve_history(len(json.dumps(snapshot).encode("utf-8")))
                        formatting_cache[original.font_face] = snapshot
                    run.revision = {
                        "ranges": [],
                        **(run.revision or {}),
                        "formatting": snapshot,
                    }
                run.href = field_stack[-1].href if field_stack else None
                append_run(run)
            if token.code == 4:
                if not field_stack:
                    raise CorruptedFileError(
                        f"{node.record.context}: field end without start"
                    )
                if token.comment_number is not None:
                    matching = [
                        i
                        for i, field in enumerate(field_stack)
                        if field.semantic.get("field_type") == "MEMO"
                        and field.semantic.get("memo_number") == token.comment_number
                    ]
                    if len(matching) != 1:
                        message = f"unresolved memo endpoint {token.comment_number}"
                        if len(field_stack) == 1 and field_stack[0].comment is not None:
                            number = field_stack[0].semantic["memo_number"]
                            message += f"; open memo {number}"
                        self.unsupported(node.record.context, message)
                        continue
                    ended = field_stack.pop(matching[0])
                else:
                    ended = field_stack.pop()
                if ended.comment is not None:
                    ended.comment.update(
                        anchor_status="resolved",
                        anchor_end_source=section.source_path,
                        anchor_end_ref=(
                            f"{node.record.context}, text offset {token.position}"
                        ),
                    )
                append_run(
                    Run(
                        text="",
                        semantic={
                            "type": "field_end",
                            "field_id": ended.semantic.get("field_id"),
                            "field_type": ended.semantic.get("field_type"),
                            "source": node.record.context,
                        },
                    )
                )
            if token.code == 3:
                field_stack.append(
                    FieldState(
                        {
                            "type": "field_start",
                            "field_type": token.control,
                            "source": node.record.context,
                        }
                    )
                )
            if token.code in {1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23}:
                candidates = controls.get(token.control or "", [])
                if not candidates:
                    self.unsupported(
                        node.record.context,
                        f"unsupported or missing control {token.control!r}",
                    )
                    if token.code == 3:
                        append_run(Run(text="", semantic=field_stack[-1].semantic))
                    continue
                ctrl = candidates.pop(0)
                name = token.control or ""
                expected_code = {
                    "tbl ": 11,
                    "gso ": 11,
                    "eqed": 11,
                    "head": 16,
                    "foot": 16,
                    "fn  ": 17,
                    "en  ": 17,
                    "%hlk": 3,
                    "atno": 18,
                    "secd": 2,
                    "cold": 2,
                }.get(name)
                if name.startswith("%"):
                    expected_code = 3
                if expected_code is not None and token.code != expected_code:
                    raise CorruptedFileError(
                        f"{ctrl.record.context}: inconsistent control category"
                    )
                if name == "tbl ":
                    flush()
                    table = self.table(ctrl, section)
                    self.revision_objects(ctrl, [table], section)
                    blocks.append(table)
                elif name == "gso ":
                    flush()
                    objects = self.drawing(ctrl, section)
                    for item in objects:
                        if isinstance(item, (Drawing, ImageRef, Chart)):
                            anchor = item.geometry.get("anchor")
                            if isinstance(anchor, dict):
                                anchor["paragraph_source_ref"] = node.record.context
                    self.revision_objects(ctrl, objects, section)
                    blocks.extend(objects)
                elif name in {"head", "foot"}:
                    destination = section.headers if name == "head" else section.footers
                    destination.extend(self.control_paragraphs(ctrl, section))
                elif name in {"fn  ", "en  "}:
                    content = self.control_paragraphs(ctrl, section)
                    label = "footnote" if name == "fn  " else "endnote"
                    append_run(
                        Run(
                            text="",
                            children=content,
                            semantic={"type": label, "source": ctrl.record.context},
                        )
                    )
                elif name == "eqed":
                    append_run(self.equation(ctrl))
                elif name.startswith("%"):
                    field_stack[-1] = self.field_start(ctrl)
                    append_run(
                        self.comments.run(
                            field_stack[-1], ctrl, section, self.paragraph
                        )
                    )
                elif name == "form" and token.code == 11:
                    append_run(self.form_control(ctrl))
                elif name == "tcps" and token.code == 23 and not ctrl.children:
                    composed = composed_text(ctrl.record)
                    if composed is None:
                        self.unsupported(
                            ctrl.record.context, "unsupported composed text"
                        )
                        append_run(self.raw_control(ctrl, name))
                    else:
                        text, properties = composed
                        ref = spans[span_index][1] if span_index >= 0 else None
                        run = self.formatted_run(text, ref, node.record.context)
                        self.reserve_metadata(
                            len(json.dumps(properties)),
                            "HWP composition metadata byte limit",
                        )
                        run.semantic = properties
                        run.href = field_stack[-1].href if field_stack else None
                        append_run(run)
                elif name == "atno":
                    number = self.automatic_number(ctrl)
                    if number:
                        append_run(Run(text=number))
                elif name in {
                    "secd",
                    "cold",
                    "pghd",
                    "pgnp",
                    "pgct",
                    "nwno",
                    "bokm",
                    "idxm",
                }:
                    self.check_layout_control(ctrl, section)
                else:
                    self.unsupported(
                        ctrl.record.context,
                        f"unsupported control {name!r}; subtree skipped",
                    )
                    append_run(self.raw_control(ctrl, name))
            elif token.code == 8 and token.control == "Mtit":
                mark: dict[str, object] = {
                    "type": "title_mark",
                    "source": node.record.context,
                    "offset": token.position,
                }
                self.reserve_metadata(
                    len(json.dumps(mark)), "HWP title mark byte limit"
                )
                append_run(Run(text="", semantic=mark))
            elif token.code is not None and token.code not in {
                0,
                4,
                9,
                10,
                13,
                24,
                30,
                31,
            }:
                self.unsupported(
                    node.record.context, f"unsupported text control code {token.code}"
                )
        if fields is None and field_stack:
            self.unsupported(node.record.context, "unterminated field span")
        end_revision = self.history.ends.get(node.record.context)
        if end_revision is not None:
            append_run(
                Run(
                    text="",
                    semantic={
                        "type": "paragraph_end",
                        "next_source_ref": self.history.next_paragraph.get(
                            node.record.context
                        ),
                    },
                    revision=end_revision,
                )
            )
        flush()
        for name, remaining in controls.items():
            for ctrl in remaining:
                if name in {
                    "secd",
                    "cold",
                    "pghd",
                    "pgnp",
                    "pgct",
                    "nwno",
                    "bokm",
                    "idxm",
                }:
                    self.check_layout_control(ctrl, section)
                elif name in {"head", "foot"}:
                    destination = section.headers if name == "head" else section.footers
                    destination.extend(self.control_paragraphs(ctrl, section))
                else:
                    self.unsupported(
                        ctrl.record.context,
                        f"unsupported unanchored control {name!r}; subtree skipped",
                    )
                    append_run(self.raw_control(ctrl, name))
        flush()
        if not blocks:
            empty = Paragraph(index=self.next_index(), source_ref=node.record.context)
            self.paragraph_style(empty, para_ref, style_ref, node.record.context)
            blocks.append(empty)
        instance = struct.unpack_from("<I", header, 18)[0]
        if instance:
            if (
                para_ref < len(self.info.paras)
                and self.info.paras[para_ref].kind == 1
                and any(isinstance(block, Paragraph) for block in blocks)
            ):
                self.outlines[instance] = (
                    None if instance in self.outlines else node.record.context
                )
            else:
                self.other_instances.append(instance)
        return blocks

    def revision_objects(
        self, control: Node, objects: list[Block], section: Section
    ) -> None:
        metadata = self.history.objects.get(control.record.context)
        if metadata is None:
            return
        for item in objects:
            if not isinstance(item, (Table, Chart, Drawing, ImageRef)):
                raise CorruptedFileError(
                    f"{control.record.context}: unsupported revision object"
                )
            annotation: dict[str, object] = {
                "type": "revision",
                "element_type": "object_range",
                "source": section.source_path,
                "source_ref": item.source_ref,
                "control_ref": control.record.context,
                "ranges": metadata["ranges"],
            }
            self.reserve_history(len(json.dumps(annotation).encode("utf-8")))
            section.annotations.append(annotation)

    @staticmethod
    def raw_records(node: Node) -> list[dict[str, object]]:
        """Preserve opaque subtrees within the already validated record budgets."""
        result: list[dict[str, object]] = []
        pending = [node]
        while pending:
            current = pending.pop()
            record = current.record
            result.append(
                {
                    "tag": record.tag,
                    "level": record.level,
                    "offset": record.offset,
                    "payload_hex": record.payload.hex(),
                }
            )
            pending.extend(reversed(current.children))
        return result

    def form_control(self, node: Node) -> Run:
        if (
            len(node.record.payload) == 46
            and len(node.children) == 1
            and not node.children[0].children
        ):
            record = node.children[0].record
            if record.tag == 91:
                props = checkbox_properties(record.payload, record.context)
                if props is not None:
                    button = props["ButtonSet"]
                    assert isinstance(button, dict)
                    semantic: dict[str, object] = {
                        "type": "checkbox",
                        "source": record.context,
                        "properties": props,
                        "records": self.raw_records(node),
                    }
                    self.reserve_metadata(
                        len(json.dumps(semantic)), "HWP form metadata byte limit"
                    )
                    return Run(text=button["Caption"], semantic=semantic)
        self.unsupported(node.record.context, "unsupported form control")
        return self.raw_control(node, "form")

    def raw_control(self, node: Node, name: str) -> Run:
        return Run(
            text="",
            semantic={
                "type": "unsupported_control",
                "control_id": name,
                "records": self.raw_records(node),
                "source": node.record.context,
            },
        )

    def control_paragraphs(self, node: Node, section: Section) -> list[Block]:
        blocks: list[Block] = []
        fields: list[FieldState] = []
        for child in node.children:
            if child.record.tag == 66:
                blocks.extend(
                    self.paragraph(
                        child, section, fields,
                        owned_formatting_history=control_id(node.record.payload) in {
                            "fn  ", "en  ", "head", "foot"
                        },
                    )
                )
            elif child.record.tag != 72:
                self.unsupported(
                    child.record.context, "unsupported control content; subtree skipped"
                )
        if fields:
            self.unsupported(node.record.context, "unterminated field span in control")
        return blocks

    def equation(self, node: Node) -> Run:
        self.object_properties(node)
        definitions = [child for child in node.children if child.record.tag == 88]
        if len(definitions) != 1:
            raise CorruptedFileError(
                f"{node.record.context}: equation requires exactly one EQEDIT record"
            )
        definition = definitions[0]
        reader = Reader(definition.record.payload, definition.record.context)
        reader.take(4)
        expression = reader.string()
        reader.take(8)  # character size and color are mandatory, including in 5.0.
        # Older writers omit later presentation fields. Validate each supplied
        # field without normalizing the equation script itself.
        if reader.pos < len(reader.data):
            reader.take(2)  # baseline
        if reader.pos < len(reader.data):
            reader.take(2)  # reserved
        if reader.pos < len(reader.data):
            reader.string()  # equation engine version
        if reader.pos < len(reader.data):
            reader.string()  # font name
        if reader.pos < len(reader.data):
            self.unsupported(definition.record.context, "unknown equation properties")
        for child in node.children:
            if child is not definition:
                self.unsupported(
                    child.record.context, "unsupported equation child; subtree skipped"
                )
        return Run(
            text=f"[수식: {expression}]" if expression else "[수식]",
            semantic={
                "type": "equation",
                "expression": expression,
                "language": "hwp-script",
                "source": definition.record.context,
            },
        )

    def field_start(self, node: Node) -> FieldState:
        """Retain field-header flags, instruction text and field ID."""
        r = Reader(node.record.payload, node.record.context)
        name = control_id(r.take(4))
        flags = r.number("I")
        extra_flags = r.number("B")
        command = r.string()
        field_id = r.number("I")
        semantic: dict[str, object] = {
            "type": "field_start",
            "field_id": str(field_id),
            "field_type": name,
            "instruction": command,
            "parameters": [
                {"name": "flags", "type": "uint32", "value": flags},
                {"name": "extra_flags", "type": "byte", "value": extra_flags},
            ],
            "source": node.record.context,
        }
        number = memo_number(command, r.data[r.pos :]) if name == "%unk" else None
        if number is not None:
            semantic.update(
                field_type="MEMO",
                control_id=name,
                memo_number=number,
                raw_payload_hex=r.data.hex(),
            )
            if node.children:
                semantic["records"] = self.raw_records(node)
                self.unsupported(
                    node.record.context, "unsupported memo field child records"
                )
            return FieldState(semantic)
        if r.pos < len(r.data):
            semantic["raw_payload_hex"] = r.data.hex()
            # hwplib writes four zero extension bytes on non-memo field headers.
            if name == "%unk" or r.data[r.pos :] != bytes(4):
                self.unsupported(
                    node.record.context, "unknown trailing field properties"
                )
        if node.children:
            semantic["records"] = self.raw_records(node)
            stored_name = None
            if (
                len(node.children) == 1
                and node.children[0].record.tag == 87
                and not node.children[0].children
            ):
                data = node.children[0].record
                stored_name = native_field_name(data.payload, data.context)
            if stored_name is None:
                self.unsupported(node.record.context, "unsupported field child records")
            else:
                self.total_bytes += len(
                    json.dumps({"name": stored_name}).encode("utf-8")
                )
                if self.total_bytes > self.parser.limits.document_bytes:
                    raise NotSupportedError("HWP field metadata byte limit")
                semantic["name"] = stored_name
        if name not in {
            "%dte",
            "%ddt",
            "%pat",
            "%bmk",
            "%mmg",
            "%xrf",
            "%fmu",
            "%clk",
            "%smr",
            "%usr",
            "%hlk",
            "%toc",
        }:
            semantic["raw_payload_hex"] = r.data.hex()
            self.unsupported(
                node.record.context,
                "field instruction retained without applying "
                "unknown/revision semantics",
            )
        href = self.hyperlink(node, command, semantic) if name == "%hlk" else None
        return FieldState(semantic, href)

    def hyperlink(
        self, node: Node, command: str, semantic: dict[str, object]
    ) -> str | None:
        target = hyperlink_command_target(command)
        if isinstance(target, str):
            return target
        if target is None:
            self.unsupported(node.record.context, "unsupported hyperlink target")
            return None
        if target["kind"] == "outline":
            self.outline_links.append(
                (node.record.context, int(target["instance_id"]), target)
            )
        semantic["target"] = target
        self.reserve_metadata(len(json.dumps(target)), "HWP field metadata byte limit")
        return None

    def resolve_outline_links(self, complete: bool) -> None:
        if not self.outline_links:
            return
        for index, instance in enumerate(self.other_instances):
            if index % 1024 == 0:
                check_cancelled(self.parser._poll_cancellation)
            self.outlines.pop(instance, None)
        for source, instance, target in self.outline_links:
            check_cancelled(self.parser._poll_cancellation)
            reference = self.outlines.get(instance) if complete else None
            if reference is None:
                self.unsupported(source, f"unresolved outline target {instance}")
                continue
            self.reserve_metadata(
                len(json.dumps({"source_ref": reference})),
                "HWP field metadata byte limit",
            )
            target["source_ref"] = reference

    def automatic_number(self, node: Node) -> str | None:
        r = Reader(node.record.payload, node.record.context)
        r.take(4)
        flags = r.number("I")
        value = r.number("H")
        user_symbol = r.take(2)
        try:
            prefix = r.take(2).decode("utf-16le").replace("\0", "")
            suffix = r.take(2).decode("utf-16le").replace("\0", "")
        except UnicodeDecodeError as exc:
            raise CorruptedFileError(
                f"{node.record.context}: invalid automatic number decoration"
            ) from exc
        shape = (flags >> 4) & 255
        # Hancom HWP 5.0 revision 1.3, tables 134 and 142–143.
        num_format = (
            NUMBER_FORMATS[shape]
            if shape < len(NUMBER_FORMATS)
            else {128: "SYMBOL", 129: "USER_CHAR"}.get(shape, "UNSUPPORTED")
        )
        try:
            user_char = user_symbol.decode("utf-16le") if shape == 129 else ""
        except UnicodeDecodeError as exc:
            raise CorruptedFileError(
                f"{node.record.context}: invalid automatic number user symbol"
            ) from exc
        number = format_auto_number(
            value,
            num_format,
            user_char.replace("\0", ""),
            max_text_units=self.parser.limits.text_units - len(prefix + suffix),
        )
        if number is None:
            self.unsupported(node.record.context, "unsupported automatic number format")
            return None
        return prefix + number + suffix

    def missing(self, context: str, kind: str, ref: int) -> None:
        key = f"{kind}:{ref}"
        if key not in self.reported:
            self.reported.add(key)
            self.unsupported(context, f"missing {kind} reference {ref}")

    def formatting_history(
        self,
        node: Node,
        tokens: list[TextToken],
        spans: list[tuple[int, int]],
        para_ref: int,
        section: Section,
        memo_numbers: list[int],
        *,
        owned_formatting_history: bool = False,
    ) -> tuple[int, int, int, dict[str, object]] | None:
        found = self.history.formatting.get(node.record.context)
        if found is None:
            return None
        start, end, descriptor = found
        changes = self.history.paragraphs.get(node.record.context, [])
        if changes and descriptor["kind_raw"] != 18:
            return None
        if node.record.level != 0 and not owned_formatting_history:
            return None
        original_ref = int(str(descriptor["original_shape_id"]))
        if descriptor["kind_raw"] == 19:
            if not (
                0 <= original_ref < len(self.info.paras)
                and 0 <= para_ref < len(self.info.paras)
            ):
                return None
            original, current = self.info.paras[original_ref], self.info.paras[para_ref]
            numbering_added = (
                original.kind == 0
                and original.level == 0
                and current.kind == 2
                and current.level == 0
            )
            numbering_level_changed = (
                original.kind == current.kind == 2
                and original.numbering == current.numbering
                and original.numbering > 0
                and 0 <= original.level < 7
                and 0 <= current.level < 7
                and original.level != current.level
            )
            if (
                original.align is None
                or current.align is None
                or (
                    not numbering_added
                    and not numbering_level_changed
                    and (original.kind, original.level, original.numbering)
                    != (current.kind, current.level, current.numbering)
                )
            ):
                return None
            original_values: dict[str, object] = {"align": original.align}
            if numbering_added:
                original_values.update(style=ParagraphStyle.BODY, level=0)
            elif numbering_level_changed:
                original_values["level"] = original.level
            annotation: dict[str, object] = {
                "type": "revision",
                "element_type": "formatting_snapshot",
                "source": section.source_path,
                "source_ref": node.record.context,
                "formatting_revision": {
                    "kind": "paragraph",
                    "change_id": descriptor["change_id"],
                    "source": descriptor["source"],
                    "change_ref": descriptor["change_ref"],
                    "original_paragraph_shape_id": str(original_ref),
                    "original": original_values,
                },
            }
            self.reserve_history(len(json.dumps(annotation).encode("utf-8")))
            section.annotations.append(annotation)
            return None
        refs = [ref for position, ref in spans if position <= start]
        current_ref = refs[-1] if refs else None
        if (
            not 0 <= original_ref < len(self.info.chars)
            or current_ref is None
            or not 0 <= current_ref < len(self.info.chars)
            or any(
                start < position < end
                and ref != current_ref
                and not (
                    tokens[-1].code == 13 and position == tokens[-1].position
                )
                for position, ref in spans
            )
        ):
            return None
        memo_ids = iter(memo_numbers)
        active_memo = None
        for token in tokens:
            if token.position >= end:
                break
            if token.text:
                continue
            if token.code == 3 and token.control == "%%me":
                number = next(memo_ids, None)
                if token.position >= start:
                    if active_memo is not None or number is None:
                        return None
                    active_memo = number
            elif token.position < start:
                continue
            elif (
                token.comment_number is not None and token.comment_number == active_memo
            ):
                active_memo = None
            elif not (
                token.code == 13
                and token is tokens[-1]
                and token.position + token.units == end
            ):
                return None
        if active_memo is not None:
            return None
        return start, end, original_ref, descriptor

    def formatted_run(self, text: str, ref: int | None, context: str) -> Run:
        run = Run(text=text)
        if ref is None:
            return run
        run.formatting = {"source": "DocInfo", "character_shape_id": str(ref)}
        if not 0 <= ref < len(self.info.chars):
            self.missing(context, "character shape", ref)
            return run
        shape = self.info.chars[ref]
        run.bold = bool(shape.flags & 2)
        run.italic = bool(shape.flags & 1)
        run.underline = bool((shape.flags >> 2) & 3)
        run.font_size = shape.size
        if shape.color & 0xFFFFFF:
            run.color = (
                "#"
                + bytes(
                    (
                        shape.color & 255,
                        (shape.color >> 8) & 255,
                        (shape.color >> 16) & 255,
                    )
                )
                .hex()
                .upper()
            )
        char = text[0]
        language = 0
        if ord(char) < 128:
            language = 1
        elif "\u4e00" <= char <= "\u9fff":
            language = 2
        elif "\u3040" <= char <= "\u30ff":
            language = 3
        faces = self.info.fonts[language] or self.info.fonts[0]
        font_ref = shape.faces[language]
        if 0 <= font_ref < len(faces):
            run.font_face = faces[font_ref]
        else:
            self.missing(context, f"font for language {language}", font_ref)
        return run

    def paragraph_style(
        self, para: Paragraph, para_ref: int, style_ref: int, context: str
    ) -> None:
        para.formatting = {
            "source": "DocInfo",
            "paragraph_shape_id": str(para_ref),
            "style_id": str(style_ref),
        }
        shape = None
        if self.info.paras:
            if 0 <= para_ref < len(self.info.paras):
                shape = self.info.paras[para_ref]
                para.align = shape.align
            else:
                self.missing(context, "paragraph shape", para_ref)
        style = None
        if self.info.styles:
            if 0 <= style_ref < len(self.info.styles):
                style = self.info.styles[style_ref]
                para.style_name = style.name
            else:
                self.missing(context, "style", style_ref)
        if shape and shape.kind in (2, 3):
            if shape.kind == 3:
                para.formatting["bullet_id"] = str(shape.numbering)
            definitions = self.info.numberings if shape.kind == 2 else self.info.bullets
            if not 1 <= shape.numbering <= len(definitions):
                self.missing(
                    context,
                    "numbering" if shape.kind == 2 else "bullet",
                    shape.numbering,
                )
            para.style = (
                ParagraphStyle.LIST_ORDERED
                if shape.kind == 2
                else ParagraphStyle.LIST_UNORDERED
            )
            para.level = shape.level
            return
        if self.parser.heading_detection == "none":
            return
        level = None
        if shape and shape.kind == 1 and shape.level < 6:
            level = shape.level + 1
        if level:
            para.style = ParagraphStyle[f"HEADING{level}"]

    def next_index(self) -> int:
        index = self.block_index
        self.block_index += 1
        return index

    def paragraph_ranges(
        self,
        section: Section,
        owner: Node,
        child: Node,
        count: int,
        units: int,
        tokens: list[TextToken],
    ) -> bool:
        record = child.record
        if child.children or not count or len(record.payload) != count * 12:
            return False
        boundaries = bytearray(units + 1)
        boundaries[0] = boundaries[units] = 1
        for token in tokens:
            boundaries[token.position] = 1
        ranges: list[dict[str, int]] = []
        for start, end, tag in struct.iter_unpack("<III", record.payload):
            if len(ranges) % 1024 == 0:
                check_cancelled(self.parser._poll_cancellation)
            marker = ordinary_range(start, end, tag)
            if (
                marker is None
                or not start < end <= units
                or not boundaries[start]
                or not boundaries[end]
            ):
                return False
            ranges.append(marker)
        self.annotate(
            section,
            {
                "type": "paragraph_range",
                "source": section.source_path,
                "source_ref": record.context,
                "paragraph_ref": owner.record.context,
                "ranges": ranges,
            },
        )
        return True

    def annotate(self, section: Section, item: dict[str, object]) -> None:
        self.reserve_metadata(
            len(json.dumps(item).encode("utf-8")), "HWP annotation byte limit"
        )
        section.annotations.append(item)

    def control_data(self, section: Section, owner: Node, child: Node) -> bool:
        record = child.record
        if child.children or len(record.payload) > 65536:
            return False
        name = control_id(owner.record.payload)
        if owner.record.tag == 71 and name not in {"secd", "bokm", "gso "}:
            return False
        item: dict[str, object] = {
            "type": "control_data",
            "control_ref": owner.record.context,
            "source_ref": record.context,
            "source": section.source_path,
            "payload_hex": record.payload.hex(),
        }
        if name == "bokm":
            bookmark = native_field_name(record.payload, record.context)
            if bookmark is None:
                return False
            item["name"] = bookmark
        else:
            params = control_parameters(record.payload, record.context)
            if params is None or (
                params["id"] != 0x021B and record.payload != bytes(6)
            ):
                return False
            item["parameters"] = params
        self.annotate(section, item)
        return True

    def master_page(self, header: Node, paragraph: Node) -> dict[str, object] | None:
        data = header.record.payload
        para = paragraph.record
        if (
            header.children
            or len(data) != 34
            or data[:8] != b"\x01" + bytes(7)
            or any(data[18:])
            or para.tag != 66
            or len(para.payload) not in (22, 24)
            or struct.unpack_from("<3H", para.payload, 12) != (1, 0, 1)
        ):
            return None
        count = struct.unpack_from("<I", para.payload)[0]
        component = None
        if count == 0x80000001:
            layout = paragraph.children
        elif count == 0x80000009 and len(paragraph.children) == 4:
            text, *layout, control = paragraph.children
            if (
                text.record.tag != 67
                or text.children
                or text.record.payload != struct.pack("<H4s8xHH", 11, b" osg", 11, 13)
                or control.record.tag != 71
                or len(control.record.payload) < 40
                or control_id(control.record.payload) != "gso "
                or len(control.children) != 1
            ):
                return None
            component = control.children[0]
        else:
            return None
        if any(c.children for c in layout) or [
            (c.record.tag, len(c.record.payload)) for c in layout
        ] != [(68, 8), (69, 36)]:
            return None
        width, height, text_mask, number_mask = struct.unpack_from("<IIBB", data, 8)
        page: dict[str, object] = {
            "width": width,
            "height": height,
            "text_mask": text_mask,
            "number_mask": number_mask,
        }
        if component is not None:
            if (
                component.record.tag != 76
                or control_id(component.record.payload) != "$lin"
            ):
                return None
            points = line_geometry(
                component, lambda: check_cancelled(self.parser._poll_cancellation)
            )
            if points is None:
                return None
            geometry, _, _ = self.component_geometry(component, root=True)
            page["line"] = {
                "source_ref": component.record.context,
                "geometry": {**geometry, **points},
            }
        return page

    def check_layout_control(self, node: Node, section: Section) -> None:
        skip = -1
        for index, child in enumerate(node.children):
            if index == skip:
                continue
            if child.record.tag == 87 and self.control_data(section, node, child):
                continue
            if (
                child.record.tag == 72
                and control_id(node.record.payload) == "secd"
                and index + 1 < len(node.children)
            ):
                para = node.children[index + 1]
                page = self.master_page(child, para)
                if page is not None:
                    skip = index + 1
                    self.annotate(
                        section,
                        {
                            "type": "master_page",
                            "source": section.source_path,
                            "source_ref": child.record.context,
                            "control_ref": node.record.context,
                            **page,
                            "records": self.raw_records(para),
                        },
                    )
                    continue
            if child.record.tag not in {73, 74, 75}:
                self.unsupported(
                    child.record.context,
                    "unsupported content in layout control; subtree skipped",
                )

    def object_properties(self, node: Node) -> tuple[int, int, str]:
        r = Reader(node.record.payload, node.record.context)
        r.take(16)
        width, height = r.number("I"), r.number("I")
        r.take(16)  # z-order, margins, and instance ID are mandatory.
        # A 40-byte object header can stand alone. Additional bytes store
        # page-break prevention and an optional description.
        if r.pos == len(r.data):
            return width, height, ""
        r.take(4)
        return width, height, r.string() if r.pos < len(r.data) else ""

    def table(self, node: Node, section: Section) -> Table:
        self.object_properties(node)
        result = Table(index=self.next_index(), source_ref=node.record.context)
        definition = next((n for n in node.children if n.record.tag == 77), None)
        if definition is None:
            raise CorruptedFileError(f"{node.record.context}: missing table definition")
        r = Reader(definition.record.payload, definition.record.context)
        table_flags = r.number("I")
        result.repeat_header = bool(table_flags & 4)
        result.header_rows = ()
        rows, cols = r.number("H"), r.number("H")
        if not rows or not cols:
            raise CorruptedFileError(
                f"{definition.record.context}: empty table dimensions"
            )
        if rows * cols > self.parser.limits.records:
            raise NotSupportedError(f"{definition.record.context}: table cell limit")
        r.take(10 + rows * 2 + 2)
        if self.version >= 0x05000100:
            r.take(r.number("H") * 10)
        row_cells: list[list[tuple[int, Cell]]] = [[] for _ in range(rows)]
        occupied: set[tuple[int, int]] = set()
        current: Cell | None = None
        caption_blocks: list[Block] = []
        before_definition = True
        fields: list[FieldState] = []
        for child in node.children:
            if child is definition:
                if fields:
                    self.unsupported(
                        child.record.context, "unterminated field span in caption"
                    )
                fields = []
                before_definition = False
                continue
            tag = child.record.tag
            if tag == 72:
                if before_definition:
                    current = None
                    continue
                if fields:
                    self.unsupported(
                        child.record.context, "unterminated field span at cell boundary"
                    )
                fields = []
                r = Reader(child.record.payload, child.record.context)
                # On-disk list header has 2 paragraph-count bytes + 2 reserved
                # bytes before its 4-byte properties (verified on Hancom files).
                r.take(4)
                cell_flags = r.number("I")
                col, row, cspan, rspan = [r.number("H") for _ in range(4)]
                r.take(18)
                if not cspan or not rspan or col + cspan > cols or row + rspan > rows:
                    raise CorruptedFileError(
                        f"{child.record.context}: invalid cell span/address"
                    )
                for y in range(row, row + rspan):
                    for x in range(col, col + cspan):
                        if (y, x) in occupied:
                            raise CorruptedFileError(
                                f"{child.record.context}: overlapping cells"
                            )
                        occupied.add((y, x))
                current = Cell(
                    col_span=cspan,
                    row_span=rspan,
                    row=row,
                    column=col,
                    is_header=bool(cell_flags & (1 << 18)),
                )
                row_cells[row].append((col, current))
            elif tag == 66:
                if before_definition:
                    caption_blocks.extend(
                        self.paragraph(
                            child, section, fields, owned_formatting_history=True
                        )
                    )
                elif current is not None:
                    current.blocks.extend(
                        self.paragraph(
                            child, section, fields, owned_formatting_history=True
                        )
                    )
                else:
                    raise CorruptedFileError(
                        f"{child.record.context}: table paragraph without cell"
                    )
            else:
                self.unsupported(
                    child.record.context, "unsupported table record; subtree skipped"
                )
        if fields:
            self.unsupported(
                node.record.context, "unterminated field span at cell boundary"
            )
        if len(occupied) != rows * cols:
            raise CorruptedFileError(
                f"{node.record.context}: incomplete table cell coverage"
            )
        result.rows = [
            Row(cells=[cell for _, cell in sorted(items)]) for items in row_cells
        ]
        result.header_rows = tuple(
            index
            for index, row in enumerate(result.rows)
            if row.cells and all(cell.is_header for cell in row.cells)
        )
        result.caption_blocks = caption_blocks
        result.caption = self.caption_text(caption_blocks, node.record.context)
        return result

    def caption_text(self, blocks: list[Block], context: str) -> str | None:
        return Cell(blocks=blocks).text or None

    def drawing_placement(
        self, node: Node, width: int, height: int
    ) -> dict[str, object]:
        flags, vertical, horizontal = struct.unpack_from("<Iii", node.record.payload, 4)
        anchor: dict[str, object] = {
            "x": horizontal,
            "y": vertical,
            "inline": bool(flags & 1),
            "allow_overlap": bool(flags & (1 << 14)),
        }
        size: dict[str, object] = {"width": width, "height": height}
        fields = (
            (anchor, "vertical_reference", (flags >> 3) & 3, ("PAPER", "PAGE", "PARA")),
            (
                anchor,
                "horizontal_reference",
                (flags >> 8) & 3,
                ("PAPER", "PAGE", "COLUMN", "PARA"),
            ),
            (
                anchor,
                "vertical_alignment",
                (flags >> 5) & 7,
                ("TOP", "CENTER", "BOTTOM", "INSIDE", "OUTSIDE"),
            ),
            (
                anchor,
                "horizontal_alignment",
                (flags >> 10) & 7,
                ("LEFT", "CENTER", "RIGHT", "INSIDE", "OUTSIDE"),
            ),
            (
                size,
                "width_relative_to",
                (flags >> 15) & 7,
                ("PAPER", "PAGE", "COLUMN", "PARA", "ABSOLUTE"),
            ),
            (
                size,
                "height_relative_to",
                (flags >> 18) & 3,
                ("PAPER", "PAGE", "ABSOLUTE"),
            ),
        )
        unparsed: dict[str, object] = {}
        for target, key, value, labels in fields:
            if value < len(labels):
                target[key] = labels[value]
            else:
                unparsed[key] = value
        result: dict[str, object] = {"unit": "hwpunit", "anchor": anchor, "size": size}
        if unparsed:
            result["unparsed"] = {"placement": unparsed}
            self.unsupported(
                node.record.context, "unknown drawing placement code; source retained"
            )
        return result

    def drawing(self, node: Node, section: Section) -> list[Block]:
        """Keep drawing membership and captions owned by their source container."""
        width, height, description = self.object_properties(node)
        placement = self.drawing_placement(node, width, height)
        blocks: list[Block] = []
        captions: list[Block] = []
        fields: list[FieldState] = []
        for child in node.children:
            if child.record.tag == 87 and self.control_data(section, node, child):
                continue
            if child.record.tag == 76:
                blocks.extend(
                    self.drawing_component(child, section, (width, height), root=True)
                )
            elif child.record.tag == 66:
                captions.extend(
                    self.paragraph(
                        child, section, fields, owned_formatting_history=True
                    )
                )
            elif child.record.tag == 72:
                Reader(child.record.payload, child.record.context).take(8)
            else:
                self.unsupported(
                    child.record.context, "unsupported drawing record; subtree skipped"
                )
        if fields:
            self.unsupported(node.record.context, "unterminated field span in caption")
        # A single picture's caption remains attached to that picture. Group
        # text belongs to its own member and never becomes an image caption.
        if len(blocks) == 1 and isinstance(blocks[0], ImageRef):
            blocks[0].caption_blocks = captions
            blocks[0].caption = self.caption_text(captions, node.record.context)
            if description:
                self.annotate(
                    section,
                    {
                        "type": "image_description",
                        "source": section.source_path,
                        "source_ref": node.record.context,
                        "image_ref": blocks[0].source_ref,
                        "description": description,
                    },
                )
        elif len(blocks) == 1 and isinstance(blocks[0], Chart):
            chart = blocks[0]
            chart.caption_blocks = captions
            chart.caption = self.caption_text(captions, node.record.context)
            source_object = chart.data["source_object"]
            assert isinstance(source_object, dict)
            source_object["control_description"] = description
            source_object["control_record"] = {
                "source": node.record.context,
                "payload_hex": node.record.payload.hex(),
            }
        elif len(blocks) == 1 and isinstance(blocks[0], Drawing):
            blocks[0].caption_blocks = captions
            blocks[0].source_properties["control_description"] = description
            blocks[0].source_properties["control_record"] = {
                "source": node.record.context,
                "payload_hex": node.record.payload.hex(),
            }
        elif blocks or captions:
            blocks = [
                Drawing(
                    kind="group",
                    children=blocks,
                    caption_blocks=captions,
                    width=width,
                    height=height,
                    source_ref=node.record.context,
                    source_properties={"control_description": description},
                    index=self.next_index(),
                )
            ]
        if len(blocks) == 1 and isinstance(blocks[0], (Drawing, ImageRef, Chart)):
            geometry = blocks[0].geometry
            previous = geometry.get("unparsed")
            geometry.update(placement)
            current = geometry.get("unparsed")
            if isinstance(previous, dict) and isinstance(current, dict):
                geometry["unparsed"] = {**previous, **current}
        return blocks

    def unknown_drawing_component(
        self,
        node: Node,
        name: str,
        geometry: dict[str, object] | None = None,
        *,
        children: list[Block] | None = None,
    ) -> list[Block]:
        self.unsupported(
            node.record.context,
            f"unsupported drawing member {name!r}; raw records preserved",
        )
        return [
            Drawing(
                kind="unknown",
                children=children if children is not None else [],
                source_ref=node.record.context,
                geometry=geometry if geometry is not None else {},
                source_properties={
                    "control_id": name,
                    "raw_records": self.raw_records(node),
                },
                index=self.next_index(),
            )
        ]

    def component_geometry(
        self, node: Node, *, root: bool
    ) -> tuple[dict[str, object], int, int]:
        r = Reader(node.record.payload, node.record.context)
        r.take(4)
        if root and node.record.payload[:4] == node.record.payload[4:8]:
            r.take(4)  # GenShapeObject repeats its ID before element properties.
        offset_x, offset_y = r.number("i"), r.number("i")
        r.take(4)
        original_width, original_height = r.number("I"), r.number("I")
        width, height = r.number("I"), r.number("I")
        flags, angle = r.number("I"), r.number("h")
        center_x, center_y = r.number("i"), r.number("i")
        geometry: dict[str, object] = {
            "unit": "hwpunit",
            "offset": {"x": offset_x, "y": offset_y},
            "original_size": {"width": original_width, "height": original_height},
            "current_size": {"width": width, "height": height},
            "flip": {"horizontal": bool(flags & 1), "vertical": bool(flags & 2)},
            "rotation": {
                "angle_degrees": angle,
                "center_x": center_x,
                "center_y": center_y,
            },
        }
        count = r.number("H")
        if 48 + count * 96 > len(r.data) - r.pos:
            raise CorruptedFileError(
                f"{node.record.context}: truncated rendering matrices"
            )
        transforms: list[dict[str, object]] = []
        unparsed: dict[str, object] = {}
        for matrix_index in range(1 + 2 * count):
            if matrix_index % 128 == 0:
                check_cancelled(self.parser._poll_cancellation)
            payload = r.take(48)
            coefficients = list(struct.unpack("<6d", payload))
            if not all(math.isfinite(value) for value in coefficients):
                if not unparsed:
                    self.unsupported(
                        node.record.context,
                        "non-finite drawing matrix; source retained",
                    )
                unparsed[f"matrix[{matrix_index}]"] = payload.hex()
                continue
            transforms.append(
                {
                    "kind": "translation"
                    if matrix_index == 0
                    else "scale"
                    if matrix_index % 2
                    else "rotation",
                    "matrix": coefficients,
                }
            )
        geometry["transforms"] = transforms
        if unparsed:
            geometry["unparsed"] = unparsed
        return geometry, width, height

    def drawing_component(
        self,
        node: Node,
        section: Section,
        fallback_size: tuple[int, int],
        *,
        root: bool = False,
    ) -> list[Block]:
        r = Reader(node.record.payload, node.record.context)
        name = control_id(r.take(4))
        content_types = {"$con", "$pic", "$rec"}
        geometry_types = content_types | {
            "$lin",
            "$ell",
            "$arc",
            "$pol",
            "$cur",
            "$ole",
        }
        if name not in geometry_types or (
            name not in content_types | {"$ole", "$ell", "$lin", "$arc", "$pol"}
            and self.parser.strict
        ):
            return self.unknown_drawing_component(node, name)
        geometry, width, height = self.component_geometry(node, root=root)
        if name == "$ole":
            objects = [child for child in node.children if child.record.tag == 84]
            if len(objects) > 1:
                raise CorruptedFileError(f"{node.record.context}: duplicate OLE record")
            if objects:
                if any(child.record.tag != 84 for child in node.children):
                    self.unsupported(
                        node.record.context,
                        "unsupported OLE child; raw records retained",
                    )
                chart = self.embedded_chart(objects[0], geometry, node)
                if chart is not None:
                    return [chart]
        if name not in content_types:
            children: list[Block] = []
            paragraphs = drawing_text_list(
                node, lambda: check_cancelled(self.parser._poll_cancellation)
            )
            if paragraphs is not None:
                text_fields: list[FieldState] = []
                for paragraph in paragraphs:
                    children.extend(
                        self.paragraph(
                            paragraph, section, text_fields,
                            owned_formatting_history=name in {"$ell", "$arc", "$pol"},
                        )
                    )
                if text_fields:
                    self.unsupported(
                        node.record.context,
                        "unterminated field span in drawing text",
                    )
            geometry_decoders: dict[
                str, Callable[[Node, Callable[[], None]], dict[str, object] | None]
            ] = {
                "$ell": ellipse_geometry,
                "$lin": line_geometry,
                "$arc": arc_geometry,
                "$pol": partial(
                    polygon_geometry, reserve_metadata=self.reserve_metadata
                ),
            }
            decode_geometry = geometry_decoders.get(name)
            if decode_geometry is not None:
                points = decode_geometry(
                    node, lambda: check_cancelled(self.parser._poll_cancellation)
                )
                if points is not None:
                    geometry.update(points)
                    size = fallback_size if root else (width, height)
                    return [
                        Drawing(
                            kind="textbox" if children else "shape",
                            geometry=geometry,
                            children=children,
                            width=size[0],
                            height=size[1],
                            source_ref=node.record.context,
                            source_properties={
                                "control_id": name,
                                "raw_records": self.raw_records(node),
                            },
                            index=self.next_index(),
                        )
                    ]
            return self.unknown_drawing_component(
                node, name, geometry, children=children
            )
        size = fallback_size if root else (width, height)
        blocks: list[Block] = []
        fields: list[FieldState] = []
        pictures = 0
        for child in node.children:
            tag = child.record.tag
            if tag == 87 and self.control_data(section, node, child):
                continue
            if name == "$con" and tag == 76:
                blocks.extend(self.drawing_component(child, section, size))
            elif name == "$pic" and tag == 85:
                pictures += 1
                if pictures > 1:
                    raise CorruptedFileError(
                        f"{child.record.context}: multiple picture records "
                        "in one member"
                    )
                image = self.embedded_picture(child, size)
                image.geometry.update(geometry)
                blocks.append(image)
            elif name == "$rec" and tag == 66:
                blocks.extend(
                    self.paragraph(
                            child, section, fields, owned_formatting_history=True
                        )
                )
            elif name == "$rec" and tag == 72:
                Reader(child.record.payload, child.record.context).take(8)
            elif name == "$rec" and tag == 79:
                Reader(child.record.payload, child.record.context).take(33)
            elif name == "$con" and tag == 86:
                definition = Reader(child.record.payload, child.record.context)
                definition.take(definition.number("H") * 4)
            else:
                self.unsupported(
                    child.record.context,
                    "unsupported drawing member content; raw records preserved",
                )
                blocks.append(
                    Drawing(
                        kind="unknown",
                        source_ref=child.record.context,
                        source_properties={"raw_records": self.raw_records(child)},
                        index=self.next_index(),
                    )
                )
        if fields:
            self.unsupported(node.record.context, "unterminated field span in text box")
        if name == "$pic" and pictures != 1:
            raise CorruptedFileError(f"{node.record.context}: missing picture record")
        if name in {"$con", "$rec"}:
            source_properties: dict[str, object] = {
                "control_id": name,
                "payload_hex": node.record.payload.hex(),
            }
            definitions = [child for child in node.children if child.record.tag == 79]
            if name == "$rec" and definitions:
                source_properties["raw_records"] = [
                    record
                    for child in definitions
                    for record in self.raw_records(child)
                ]
                points = (
                    rectangle_geometry(definitions[0].record.payload)
                    if len(definitions) == 1 and not definitions[0].children
                    else None
                )
                if points is not None:
                    geometry.update(points)
                else:
                    self.unsupported(
                        node.record.context,
                        "unsupported rectangle geometry; raw records preserved",
                    )
            return [
                Drawing(
                    kind="group" if name == "$con" else "textbox",
                    geometry=geometry,
                    children=blocks,
                    width=size[0],
                    height=size[1],
                    source_ref=node.record.context,
                    source_properties=source_properties,
                    index=self.next_index(),
                )
            ]
        return blocks

    def embedded_chart(
        self, node: Node, geometry: dict[str, object], component: Node
    ) -> Block | None:
        reader = Reader(node.record.payload, node.record.context)
        flags = reader.number("I")
        reader.take(8)
        reference = reader.number("H")
        if (flags >> 16) & 63 == 2:
            return None
        if not 1 <= reference <= len(self.assets):
            self.unsupported(node.record.context, "missing OLE BinData reference")
            return None
        entry = self.assets[reference - 1]
        if entry.kind == 0:
            return None
        if entry.kind not in (1, 2) or entry.compression == 3:
            self.unsupported(node.record.context, "unsupported OLE storage/compression")
            return None
        stem = f"bin{entry.storage_id:04x}"
        filename = stem + ("." + entry.extension if entry.extension is not None else "")
        paths = asset_paths(
            self.ole.listdir(), filename, storage=entry.extension is None
        )
        if len(paths) != 1:
            self.unsupported(node.record.context, "missing or ambiguous OLE stream")
            return None
        path = paths[0]
        if path not in self.asset_cache:
            compressed = asset_compressed(entry, self.compressed)
            self.asset_cache[path] = self.read(path, compressed)

        def checkpoint() -> None:
            check_cancelled(self.parser._poll_cancellation)

        try:
            decoded = read_chart(
                self.asset_cache[path],
                max_part_bytes=self.parser.limits.stream_bytes,
                max_document_bytes=self.parser.limits.document_bytes - self.total_bytes,
                max_parts=self.parser.max_parts,
                max_depth=self.parser.limits.depth,
                max_elements=self.parser.max_xml_elements - self.total_xml_elements,
                checkpoint=checkpoint,
            )
        except CorruptedFileError:
            if self.parser.strict:
                raise
            self.unsupported(
                node.record.context, "malformed embedded chart; raw records retained"
            )
            return None
        if decoded is None:
            return None
        data, xml_bytes, elements = decoded
        self.total_bytes += xml_bytes
        self.total_xml_elements += elements
        data["source_part"] = path + "/" + (data["source_part"] or "OOXMLChartContents")
        data["source_object"] = {
            "geometry": geometry,
            "source_ref": node.record.context,
            "raw_records": self.raw_records(component),
        }
        metadata = json.dumps(data, ensure_ascii=False)
        self.total_bytes += len(metadata.encode("utf-8"))
        if self.total_bytes > self.parser.limits.document_bytes:
            raise NotSupportedError("Embedded chart metadata byte limit")
        if data["workbooks"]:
            self.unsupported(node.record.context, "unresolved embedded chart workbook")
        validate_chart_cache(data, self.parser.limits.text_units, checkpoint)
        if not data["supported"]:
            self.unsupported(
                node.record.context,
                "incomplete embedded chart cache; raw records retained",
            )
        cache = json.loads(metadata)
        cache["source_object"]["geometry"] = geometry
        return Chart(
            data=cache,
            geometry=geometry,
            source_ref=node.record.context,
            index=self.next_index(),
        )

    def embedded_picture(self, node: Node, size: tuple[int, int]) -> ImageRef:
        pr = Reader(node.record.payload, node.record.context)
        pr.take(71)
        reference = pr.number("H")
        if self.version >= 0x05000202:
            pr.take(1)
        if self.version >= 0x05000205:
            pr.take(4)
        left, top, right, bottom = struct.unpack_from("<4i", node.record.payload, 44)
        image = ImageRef(
            geometry={
                "unit": "hwpunit",
                "crop": {
                    "left": left,
                    "top": top,
                    "right": right,
                    "bottom": bottom,
                },
            },
            index=self.next_index(),
            width=size[0],
            height=size[1],
            source_ref=node.record.context,
            source_resource=f"BinData:{reference}",
        )
        if not 1 <= reference <= len(self.assets):
            self.unsupported(node.record.context, "missing image BinData reference")
            return image
        entry = self.assets[reference - 1]
        if not entry.extension or not re.fullmatch(r"[a-z0-9]+", entry.extension):
            self.unsupported(node.record.context, "unsupported image extension")
            return image
        image.format = entry.extension
        if entry.kind != 1 or entry.storage_id is None:
            self.unsupported(
                node.record.context,
                "unsupported linked/storage image; not fetched",
            )
            return image
        paths = asset_paths(
            self.ole.listdir(), f"bin{entry.storage_id:04x}.{entry.extension}"
        )
        if not paths:
            self.unsupported(node.record.context, "missing embedded image stream")
            return image
        if entry.compression == 3:
            self.unsupported(node.record.context, "unsupported asset compression")
            return image
        if self.parser.with_images:
            path = paths[0]
            if path not in self.asset_cache:
                compressed = asset_compressed(entry, self.compressed)
                self.asset_cache[path] = self.read(path, compressed)
            image.data = self.asset_cache[path]
        return image

    @staticmethod
    def reindex_images(doc: Document, sequence: int = 0) -> int:
        for image in doc.iter_images():
            image.image_seq = sequence
            sequence += 1
        return sequence

    def metadata(self) -> Metadata:
        meta = Metadata()
        name = "\x05HwpSummaryInformation"
        if not self.ole.exists(name):
            return meta
        # Property offsets and string lengths are relative to this bounded section.
        data = self.read(name, False)
        try:
            r = Reader(data, name)
            r.take(24)
            sets = r.number("I")
            if sets != 1:
                self.unsupported(name, "unsupported metadata property-set count")
                return meta
            r.take(16)
            section_offset = r.number("I")
            if section_offset < 48 or section_offset > len(data) - 8:
                raise CorruptedFileError("Invalid metadata section offset")
            section_size, count = struct.unpack_from("<II", data, section_offset)
            if (
                section_size < 8
                or section_size > len(data) - section_offset
                or count > (section_size - 8) // 8
            ):
                raise CorruptedFileError("Invalid metadata section size/count")
            if count > self.parser.limits.records:
                raise NotSupportedError("Metadata property count limit")
            entries = [
                struct.unpack_from("<II", data, section_offset + 8 + i * 8)
                for i in range(count)
            ]
            offsets = sorted({offset for _, offset in entries} | {section_size})
            bounds = dict(zip(offsets, offsets[1:]))
            props: dict[int, object] = {}
            for key, offset in entries:
                if offset < 8 + count * 8 or offset > section_size - 4:
                    raise CorruptedFileError("Invalid metadata property offset")
                property_reader = Reader(
                    data[section_offset + offset : section_offset + bounds[offset]],
                    name,
                )
                kind = property_reader.number("I")
                if kind in {2, 3, 19}:
                    props[key] = property_reader.number({2: "h", 3: "i", 19: "I"}[kind])
                elif kind in {30, 31}:
                    length = property_reader.number("I")
                    raw = property_reader.take(length * 2 if kind == 31 else length)
                    props[key] = raw.decode("utf-16le") if kind == 31 else raw
                elif kind == 64:
                    ticks = property_reader.number("Q")
                    props[key] = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(
                        microseconds=ticks // 10
                    )
            codepage = props.get(1, 1200)
            if isinstance(codepage, int):
                codepage &= 0xFFFF
            encoding = "utf-16le" if codepage == 1200 else f"cp{codepage}"
            codecs.lookup(encoding)

            def string(value: object) -> str | None:
                if isinstance(value, bytes):
                    return value.decode(encoding).rstrip("\0")
                return value.rstrip("\0") if isinstance(value, str) else None

            meta.title = string(props.get(2))
            meta.subject = string(props.get(3))
            meta.author = string(props.get(4))
            keywords = string(props.get(5))
            meta.keywords = [
                k.strip() for k in re.split("[,\n]", keywords or "") if k.strip()
            ]
            for key, attr in ((12, "created_at"), (13, "modified_at")):
                value = props.get(key)
                if isinstance(value, datetime):
                    setattr(meta, attr, value.replace(tzinfo=timezone.utc))
            count = props.get(14)
            if isinstance(count, int) and count >= 0:
                meta.page_count = count
        except (
            CorruptedFileError,
            OSError,
            ValueError,
            LookupError,
            UnicodeError,
            OverflowError,
            struct.error,
            IndexError,
        ):
            self.unsupported(name, "unsupported or malformed optional metadata")
        return meta
