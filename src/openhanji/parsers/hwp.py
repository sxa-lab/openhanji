"""Native, read-only HWP 5.x extraction into OpenHanji's shared model."""

from __future__ import annotations

import codecs
import json
import logging
import math
import pathlib
import re
import struct
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import olefile

from openhanji.diagnostics import ExtractionReport
from openhanji.document import (
    Cell,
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
    ProtectedDocumentError,
    UnknownRecordError,
)
from openhanji.parsers.base import BaseParser
from openhanji.parsers.hwp_charts import read_chart
from openhanji.parsers.hwp_distribution import decode_distribution
from openhanji.parsers.hwp_numbering import HwpNumberingState
from openhanji.parsers.hwp_records import (
    Limits,
    Reader,
    Record,
    TextToken,
    check_cancelled,
    control_id,
    decompress,
    records,
    text_tokens,
)
from openhanji.parsers.hwp_support import Asset, DocInfo
from openhanji.parsers.hwpx_charts import chart_table

logger = logging.getLogger(__name__)

Block = Paragraph | Table | ImageRef | Drawing


@dataclass
class FieldState:
    semantic: dict[str, object]
    href: str | None = None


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
        self.report = ExtractionReport()
        # All mutable parsing state lives in this per-document context.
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
                if len(header) != 256 or header[:32] != b"HWP Document File".ljust(
                    32, b"\0"
                ):
                    raise CorruptedFileError("Invalid HWP FileHeader")
                version, flags = struct.unpack_from("<II", header, 32)
                if version >> 24 != 5 or (version >> 16) & 255 not in (0, 1):
                    raise NotSupportedError(f"Unsupported HWP version: {version:08x}")
                protection = flags & (
                    (1 << 1) | (1 << 4) | (1 << 8) | (1 << 10) | (1 << 13)
                )
                if protection:
                    raise ProtectedDocumentError(
                        "Encrypted, DRM or private-security HWP is not supported"
                    )
                if flags >> 18:
                    raise NotSupportedError("Unsupported HWP FileHeader flags")
                ctx.compressed = bool(flags & 1)
                ctx.version = version
                if flags & (1 << 14):
                    ctx.unsupported("FileHeader", "revision tracking is not applied")
                ctx.docinfo = ctx.read("DocInfo", ctx.compressed)
                # Validate even currently uninterpreted DocInfo records.
                ctx.info = DocInfo(
                    ctx.record_list(ctx.docinfo, "DocInfo"),
                    ctx.unsupported,
                    ctx.version,
                )
                numbering_state = HwpNumberingState(
                    ctx.info,
                    lambda: check_cancelled(self._poll_cancellation),
                    self.limits.text_units,
                )
                ctx.assets = ctx.info.assets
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
                for index, (_, name) in enumerate(sorted(paths)):
                    if section_indices is not None and index not in section_indices:
                        continue
                    roots = tree(
                        ctx.record_list(
                            ctx.read(
                                name, ctx.compressed, distribution=bool(flags & 4)
                            ),
                            name,
                        ),
                        cancelled=self._poll_cancellation,
                    )
                    section = Section(index=index, source_path=name)

                    def reserve_numbering(item: dict[str, object]) -> None:
                        ctx.total_bytes += len(json.dumps(item).encode("utf-8"))
                        if ctx.total_bytes > self.limits.document_bytes:
                            raise NotSupportedError("HWP numbering metadata byte limit")

                    section.annotations.extend(
                        numbering_state.section(
                            roots,
                            name,
                            context_complete=(
                                section_indices is None
                                or all(
                                    previous in section_indices
                                    for previous in range(index)
                                )
                            ),
                            revision_context=bool(flags & (1 << 14)),
                            reserve=reserve_numbering,
                        )
                    )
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
                    image_sequence = ctx.reindex_images(
                        Document(sections=[section]), image_sequence
                    )
                    yield section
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
        self, node: Node, section: Section, fields: list[FieldState] | None = None
    ) -> list[Block]:
        check_cancelled(self.parser._poll_cancellation)
        reader = Reader(node.record.payload, node.record.context)
        header = reader.take(24 if self.version >= 0x05000302 else 22)
        para_ref = struct.unpack_from("<H", header, 8)[0]
        style_ref = header[10]
        spans: list[tuple[int, int]] = []
        tokens: list[TextToken] = []
        source_position = 0
        controls: dict[str, list[Node]] = {}
        for child in node.children:
            tag = child.record.tag
            if tag == 67:
                fragment = text_tokens(
                    child.record.payload,
                    child.record.context,
                    self.parser.limits.text_units - source_position,
                    cancelled=self.parser._poll_cancellation,
                )
                tokens.extend(
                    replace(t, position=t.position + source_position) for t in fragment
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
                controls.setdefault(control_id(child.record.payload), []).append(child)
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
        if source_position > self.parser.limits.text_units:
            raise NotSupportedError(f"{node.record.context}: paragraph text unit limit")
        blocks: list[Block] = []
        buffer: list[Run] = []
        chunks: list[str] = []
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

        def flush() -> None:
            nonlocal buffer, chunks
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

        def append_run(run: Run) -> None:
            nonlocal chunks
            if (
                buffer
                and run.semantic is None
                and buffer[-1].semantic is None
                and replace(buffer[-1], text="") == replace(run, text="")
            ):
                chunks.append(run.text)
            else:
                if buffer:
                    buffer[-1].text = "".join(chunks)
                buffer.append(run)
                chunks = [run.text]

        span_index = -1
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
                run.href = field_stack[-1].href if field_stack else None
                append_run(run)
            if token.code == 4:
                if not field_stack:
                    raise CorruptedFileError(
                        f"{node.record.context}: field end without start"
                    )
                ended = field_stack.pop()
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
                    blocks.append(self.table(ctrl, section))
                elif name == "gso ":
                    flush()
                    blocks.extend(self.drawing(ctrl, section))
                elif name in {"head", "foot"}:
                    destination = section.headers if name == "head" else section.footers
                    destination.extend(self.control_paragraphs(ctrl, section))
                elif name in {"fn  ", "en  "}:
                    content = self.control_paragraphs(ctrl, section)
                    note = Document(body=content).to_text()
                    label = "footnote" if name == "fn  " else "endnote"
                    append_run(
                        Run(
                            text=f"[{label}: {note}]",
                            children=content,
                            semantic={"type": label, "source": ctrl.record.context},
                        )
                    )
                elif name == "eqed":
                    append_run(self.equation(ctrl))
                elif name.startswith("%"):
                    field_stack[-1] = self.field_start(ctrl)
                    append_run(Run(text="", semantic=field_stack[-1].semantic))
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
                    self.check_layout_control(ctrl)
                else:
                    self.unsupported(
                        ctrl.record.context,
                        f"unsupported control {name!r}; subtree skipped",
                    )
                    append_run(self.raw_control(ctrl, name))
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
                    self.check_layout_control(ctrl)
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
        return blocks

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
                blocks.extend(self.paragraph(child, section, fields))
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
        """Retain the common field record without interpreting its instruction."""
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
        if r.pos < len(r.data):
            semantic["raw_payload_hex"] = r.data.hex()
            self.unsupported(node.record.context, "unknown trailing field properties")
        if node.children:
            semantic["records"] = self.raw_records(node)
            self.unsupported(node.record.context, "unsupported field child records")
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
        href = self.hyperlink(node, command) if name == "%hlk" else None
        return FieldState(semantic, href)

    def hyperlink(self, node: Node, command: str) -> str | None:
        # Hancom hyperlink command starts with the target, followed by ; options.
        # Only explicit HTTP(S)/mailto targets are currently interpreted.
        target = re.split(r"(?<!\\);", command, maxsplit=1)[0].replace("\\;", ";")
        if target.startswith(("https://", "http://", "mailto:")):
            return target
        self.unsupported(node.record.context, "unsupported hyperlink target")
        return None

    def automatic_number(self, node: Node) -> str | None:
        r = Reader(node.record.payload, node.record.context)
        r.take(4)
        flags = r.number("I")
        value = r.number("H")
        if (flags >> 4) & 255:
            self.unsupported(node.record.context, "unsupported automatic number format")
            return None
        return str(value)

    def missing(self, context: str, kind: str, ref: int) -> None:
        key = f"{kind}:{ref}"
        if key not in self.reported:
            self.reported.add(key)
            self.unsupported(context, f"missing {kind} reference {ref}")

    def formatted_run(self, text: str, ref: int | None, context: str) -> Run:
        run = Run(text=text)
        if ref is None:
            return run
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
        elif style:
            match = re.search(r"(?:heading|제목)\s*([1-6])", style.name, re.IGNORECASE)
            if match:
                level = int(match[1])
        if level:
            para.style = ParagraphStyle[f"HEADING{level}"]
            return
        if self.parser.heading_detection == "auto" and len(para.text) <= 120:
            faces = {r.font_face for r in para.runs}
            size = max((r.font_size or 0 for r in para.runs), default=0)
            if "맑은 고딕" in faces:
                return
            heading_face = bool(
                faces & {"HY헤드라인M", "HY헤드라인B", "HY울릉도M", "HY견고딕", "바탕"}
            )
            bold = any(r.bold for r in para.runs)
            if heading_face:
                level = 1 if size >= 14 else 2 if size >= 12 else None
            elif bold:
                level = 1 if size >= 18 else 2 if size >= 16 else None
            if level:
                para.style = ParagraphStyle[f"HEADING{level}"]

    def next_index(self) -> int:
        index = self.block_index
        self.block_index += 1
        return index

    def check_layout_control(self, node: Node) -> None:
        for child in node.children:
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
        # Early 5.x writers stop at the 40-byte common header. Later writers
        # append page-break prevention and then an optional description.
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
                    caption_blocks.extend(self.paragraph(child, section, fields))
                elif current is not None:
                    current.blocks.extend(self.paragraph(child, section, fields))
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
        return Document(body=blocks).to_text() or None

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
            if child.record.tag == 76:
                blocks.extend(
                    self.drawing_component(child, section, (width, height), root=True)
                )
            elif child.record.tag == 66:
                captions.extend(self.paragraph(child, section, fields))
            elif child.record.tag == 72:
                Reader(child.record.payload, child.record.context).take(8)
            else:
                self.unsupported(
                    child.record.context, "unsupported drawing record; subtree skipped"
                )
        if fields:
            self.unsupported(node.record.context, "unterminated field span in caption")
        if (
            description
            and not captions
            and any(isinstance(block, Drawing) for block in blocks)
        ):
            captions = [
                Paragraph(
                    text=description,
                    runs=[Run(text=description)],
                    source_ref=node.record.context,
                    index=self.next_index(),
                )
            ]
        # A simple picture's caption remains attached to that picture. Group
        # text belongs to its own member and never becomes an image caption.
        if len(blocks) == 1 and isinstance(blocks[0], ImageRef):
            blocks[0].caption_blocks = captions
            blocks[0].caption = (
                self.caption_text(captions, node.record.context) or description or None
            )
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
        if len(blocks) == 1 and isinstance(blocks[0], (Drawing, ImageRef)):
            geometry = blocks[0].geometry
            previous = geometry.get("unparsed")
            geometry.update(placement)
            current = geometry.get("unparsed")
            if isinstance(previous, dict) and isinstance(current, dict):
                geometry["unparsed"] = {**previous, **current}
        return blocks

    def unknown_drawing_component(
        self, node: Node, name: str, geometry: dict[str, object] | None = None
    ) -> list[Block]:
        self.unsupported(
            node.record.context,
            f"unsupported drawing member {name!r}; raw records preserved",
        )
        return [
            Drawing(
                kind="unknown",
                source_ref=node.record.context,
                geometry=geometry if geometry is not None else {},
                source_properties={
                    "control_id": name,
                    "raw_records": self.raw_records(node),
                },
                index=self.next_index(),
            )
        ]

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
            name not in content_types | {"$ole"} and self.parser.strict
        ):
            return self.unknown_drawing_component(node, name)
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
            return self.unknown_drawing_component(node, name, geometry)
        size = fallback_size if root else (width, height)
        blocks: list[Block] = []
        fields: list[FieldState] = []
        pictures = 0
        for child in node.children:
            tag = child.record.tag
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
                blocks.extend(self.paragraph(child, section, fields))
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
            return [
                Drawing(
                    kind="group" if name == "$con" else "textbox",
                    geometry=geometry,
                    children=blocks,
                    width=size[0],
                    height=size[1],
                    source_ref=node.record.context,
                    source_properties={
                        "control_id": name,
                        "payload_hex": node.record.payload.hex(),
                    },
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
        paths = [
            "/".join(path)
            for path in self.ole.listdir()
            if len(path) == 2
            and path[0].casefold() == "bindata"
            and path[1].casefold().split(".")[0] == stem
            and (
                entry.extension is None
                or path[1].casefold() == stem + "." + entry.extension
            )
        ]
        if len(paths) != 1:
            self.unsupported(node.record.context, "missing or ambiguous OLE stream")
            return None
        path = paths[0]
        if path not in self.asset_cache:
            compressed = entry.compression == 1 or (
                entry.compression == 0 and self.compressed
            )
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
        template = chart_table(
            ET.Element("chartSpace"),
            data=data,
            checkpoint=checkpoint,
            max_elements=self.parser.max_xml_elements - self.total_xml_elements,
        )
        if template is None:
            self.unsupported(
                node.record.context,
                "incomplete embedded chart cache; raw records retained",
            )
            return Drawing(
                kind="unknown",
                geometry=geometry,
                source_ref=node.record.context,
                source_properties={
                    "chart_data": json.loads(metadata),
                    "raw_records": self.raw_records(node),
                },
                index=self.next_index(),
            )
        self.total_xml_elements += sum(1 for _ in template.iter())
        if self.total_xml_elements > self.parser.max_xml_elements:
            raise NotSupportedError("Embedded chart expansion element limit")
        rows = []
        for row in template:
            cells = []
            for cell in row:
                checkpoint()
                text = "".join(t.text or "" for t in cell.iter("t"))
                if len(text.encode("utf-16le")) // 2 > self.parser.limits.text_units:
                    raise NotSupportedError("Embedded chart text unit limit")
                cells.append(
                    Cell(
                        blocks=[
                            Paragraph(
                                text=text,
                                runs=[Run(text=text)],
                                index=self.next_index(),
                            )
                        ]
                    )
                )
            rows.append(Row(cells=cells))
        for header_cell in rows[0].cells:
            header_cell.is_header = True
        result = Table(
            rows=rows,
            index=self.next_index(),
            source_ref=node.record.context,
            semantic=json.loads(metadata),
            header_rows=(0,),
            caption=template.get("caption"),
        )
        return result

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
        paths = [
            name
            for name in self.ole.listdir()
            if len(name) == 2
            and name[0].casefold() == "bindata"
            and name[1].casefold() == f"bin{entry.storage_id:04x}.{entry.extension}"
        ]
        if not paths:
            self.unsupported(node.record.context, "missing embedded image stream")
            return image
        if entry.compression == 3:
            self.unsupported(node.record.context, "unsupported asset compression")
            return image
        if self.parser.with_images:
            path = "/".join(paths[0])
            if path not in self.asset_cache:
                compressed = entry.compression == 1 or (
                    entry.compression == 0 and self.compressed
                )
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
        # Preflight before olefile's property decoder materializes the stream.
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
            for i in range(count):
                _, offset = struct.unpack_from("<II", data, section_offset + 8 + i * 8)
                if offset < 8 + count * 8 or offset > section_size - 4:
                    raise CorruptedFileError("Invalid metadata property offset")
            props = self.ole.getproperties(name, convert_time=True)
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
