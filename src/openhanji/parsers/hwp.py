"""Native, read-only HWP 5.x extraction into OpenHanji's shared model."""

from __future__ import annotations

import codecs
import logging
import pathlib
import re
import struct
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, cast

import olefile

from openhanji.document import (
    Cell,
    Document,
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
from openhanji.parsers.hwp_records import (
    Limits,
    Reader,
    Record,
    TextToken,
    control_id,
    decompress,
    records,
    text_tokens,
)
from openhanji.parsers.hwp_support import Asset, DocInfo

logger = logging.getLogger(__name__)

Block = Paragraph | Table | ImageRef


@dataclass
class Node:
    record: Record
    children: list[Node] = field(default_factory=list)


def tree(items: list[Record]) -> list[Node]:
    roots: list[Node] = []
    stack: list[Node] = []
    for record in items:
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


class HwpParser(BaseParser):
    """HWP 5.x parser. Unsupported content warns or raises in strict mode."""

    limits = Limits()

    def parse(self, path: pathlib.Path) -> Document:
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
                    (1 << 1) | (1 << 2) | (1 << 4) | (1 << 8) | (1 << 10) | (1 << 13)
                )
                if protection:
                    raise NotSupportedError(
                        "Encrypted, DRM, private-security or distribution HWP "
                        "is not supported"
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
                ctx.assets = ctx.info.assets
                sections = []
                paths = []
                for name in ole.listdir():
                    if len(name) == 2 and name[0].casefold() == "bodytext":
                        match = re.fullmatch(r"Section(\d+)", name[1], re.IGNORECASE)
                        if match:
                            paths.append((int(match[1]), "/".join(name)))
                if not paths:
                    raise CorruptedFileError("Missing BodyText sections")
                if len({number for number, _ in paths}) != len(paths):
                    raise CorruptedFileError("Duplicate BodyText section numbers")
                for index, (_, name) in enumerate(sorted(paths)):
                    roots = tree(ctx.record_list(ctx.read(name, ctx.compressed), name))
                    section = Section(index=index, source_path=name)
                    section_fields: list[str | None] = []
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
                    sections.append(section)
                doc = Document(metadata=ctx.metadata(), sections=sections)
                ctx.reindex_images(doc)
                return doc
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
        self.docinfo = b""
        self.block_index = 0
        self.assets: list[Asset] = []
        self.asset_cache: dict[str, bytes] = {}
        self.info = DocInfo([], self.unsupported)
        self.reported: set[str] = set()

    def unsupported(self, context: str, message: str) -> None:
        if self.parser.strict:
            raise UnknownRecordError(f"{context}: {message}")
        logger.warning("%s: %s", context, message)

    def read(self, path: str, compressed: bool) -> bytes:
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
            data = stream.read()
        if len(data) != size:
            raise CorruptedFileError(f"{path}: truncated OLE stream")
        if compressed:
            data = decompress(data, path, limit)
        self.total_bytes += len(data)
        return cast(bytes, data)

    def record_list(self, data: bytes, name: str) -> list[Record]:
        found: list[Record] = []
        for record in records(data, name, self.parser.limits):
            self.total_records += 1
            if self.total_records > self.parser.limits.records:
                raise NotSupportedError(f"{name}: document record limit")
            found.append(record)
        return found

    def paragraph(
        self, node: Node, section: Section, fields: list[str | None] | None = None
    ) -> list[Block]:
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
        field_stack: list[str | None] = fields if fields is not None else []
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
                )
                self.paragraph_style(para, para_ref, style_ref, node.record.context)
                blocks.append(para)
                buffer = []
                chunks = []

        def append_run(run: Run) -> None:
            nonlocal chunks
            if buffer and replace(buffer[-1], text="") == replace(run, text=""):
                chunks.append(run.text)
            else:
                if buffer:
                    buffer[-1].text = "".join(chunks)
                buffer.append(run)
                chunks = [run.text]

        span_index = -1
        for token in tokens:
            while (
                span_index + 1 < len(spans)
                and spans[span_index + 1][0] <= token.position
            ):
                span_index += 1
            if token.text:
                shape_ref = spans[span_index][1] if span_index >= 0 else None
                run = self.formatted_run(token.text, shape_ref, node.record.context)
                run.href = field_stack[-1] if field_stack else None
                append_run(run)
            if token.code == 4:
                if not field_stack:
                    raise CorruptedFileError(
                        f"{node.record.context}: field end without start"
                    )
                field_stack.pop()
            if token.code == 3:
                field_stack.append(None)
            if token.code in {1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23}:
                candidates = controls.get(token.control or "", [])
                if not candidates:
                    self.unsupported(
                        node.record.context,
                        f"unsupported or missing control {token.control!r}",
                    )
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
                    note = Document(
                        body=self.control_paragraphs(ctrl, section)
                    ).to_text()
                    label = "footnote" if name == "fn  " else "endnote"
                    append_run(Run(text=f"[{label}: {note}]"))
                elif name == "eqed":
                    append_run(Run(text="[수식]"))
                elif name == "%hlk":
                    field_stack[-1] = self.hyperlink(ctrl)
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
        if not blocks:
            empty = Paragraph(index=self.next_index())
            self.paragraph_style(empty, para_ref, style_ref, node.record.context)
            blocks.append(empty)
        return blocks

    def control_paragraphs(self, node: Node, section: Section) -> list[Block]:
        blocks: list[Block] = []
        fields: list[str | None] = []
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

    def hyperlink(self, node: Node) -> str | None:
        r = Reader(node.record.payload, node.record.context)
        r.take(9)
        command = r.string()
        r.take(4)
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
        r.take(20)
        return width, height, r.string()

    def table(self, node: Node, section: Section) -> Table:
        self.object_properties(node)
        result = Table(index=self.next_index())
        definition = next((n for n in node.children if n.record.tag == 77), None)
        if definition is None:
            raise CorruptedFileError(f"{node.record.context}: missing table definition")
        r = Reader(definition.record.payload, definition.record.context)
        r.take(4)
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
        fields: list[str | None] = []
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
                r.take(8)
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
                current = Cell(col_span=cspan, row_span=rspan)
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
        result.caption = self.caption_text(caption_blocks, node.record.context)
        return result

    def caption_text(self, blocks: list[Block], context: str) -> str | None:
        if any(not isinstance(b, Paragraph) for b in blocks):
            self.unsupported(context, "complex caption structure is flattened to text")
        return Document(body=blocks).to_text() or None

    def drawing(self, node: Node, section: Section) -> list[Block]:
        """Drawing containers are transparent to logical content, not captions."""
        width, height, description = self.object_properties(node)
        blocks: list[Block] = []
        captions: list[Block] = []
        fields: list[str | None] = []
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
        # A simple picture's caption remains attached to that picture. Group
        # text belongs to its own member and never becomes an image caption.
        if len(blocks) == 1 and isinstance(blocks[0], ImageRef):
            blocks[0].caption = (
                self.caption_text(captions, node.record.context) or description or None
            )
        elif captions:
            blocks.extend(captions)
        return blocks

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
        if name not in {"$con", "$pic", "$rec"}:
            self.unsupported(
                node.record.context,
                f"unsupported drawing member {name!r}; subtree skipped",
            )
            return []
        if root and node.record.payload[:4] == node.record.payload[4:8]:
            r.take(4)  # GenShapeObject repeats its ID before element properties.
        r.take(20)
        width, height = r.number("I"), r.number("I")
        r.take(14)  # remaining fixed flags/rotation-center properties
        size = fallback_size if root else (width, height)
        blocks: list[Block] = []
        fields: list[str | None] = []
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
                blocks.append(self.embedded_picture(child, size))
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
                    "unsupported drawing member content; subtree skipped",
                )
        if fields:
            self.unsupported(node.record.context, "unterminated field span in text box")
        if name == "$pic" and pictures != 1:
            raise CorruptedFileError(f"{node.record.context}: missing picture record")
        return blocks

    def embedded_picture(self, node: Node, size: tuple[int, int]) -> ImageRef:
        pr = Reader(node.record.payload, node.record.context)
        pr.take(71)
        reference = pr.number("H")
        pr.take(5)
        image = ImageRef(index=self.next_index(), width=size[0], height=size[1])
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
    def reindex_images(doc: Document) -> None:
        sequence = 0

        def walk(blocks: list[Block]) -> None:
            nonlocal sequence
            for block in blocks:
                if isinstance(block, ImageRef):
                    block.image_seq = sequence
                    sequence += 1
                elif isinstance(block, Table):
                    for row in block.rows:
                        for cell in row.cells:
                            walk(cell.blocks)

        for section in doc.sections:
            walk(section.headers)
            walk(section.blocks)
            walk(section.footers)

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
