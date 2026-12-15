"""HWP memo body ownership and explicit comment relationships."""

from __future__ import annotations

import json
import struct
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from openhanji.document import Chart, Drawing, ImageRef, Paragraph, Run, Section, Table
from openhanji.parsers.comments import resolve_threads
from openhanji.parsers.hwp_drawing_text import drawing_text_list
from openhanji.parsers.hwp_records import Reader, control_id, text_tokens

if TYPE_CHECKING:
    from openhanji.parsers.hwp import FieldState, Node

Block = Paragraph | Table | ImageRef | Drawing | Chart
_OWNED_CONTROL_CODES = {
    "tbl ": 11,
    "gso ": 11,
    "fn  ": 17,
    "en  ": 17,
    "head": 16,
    "foot": 16,
}


def memo_number(command: str, trailing: bytes) -> int | None:
    parts = command.split("/", 3)
    if (
        len(parts) != 4
        or parts[0] != "MEMO"
        or not parts[2].isascii()
        or not parts[2].isdecimal()
        or len(parts[2]) > 10
        or len(trailing) != 4
    ):
        return None
    number = struct.unpack("<I", trailing)[0]
    return number if number == int(parts[2]) else None


class NativeComments:
    def __init__(
        self,
        checkpoint: Callable[[], None],
        unsupported: Callable[[str, str], None],
        reserve: Callable[[int], None],
        raw_records: Callable[[Node], list[dict[str, object]]],
        max_depth: int,
        *,
        max_text_units: int = 1_000_000,
    ) -> None:
        self.checkpoint = checkpoint
        self.unsupported = unsupported
        self.reserve = reserve
        self.raw_records = raw_records
        self.max_depth = max_depth
        self.max_text_units = max_text_units
        self.nodes: set[int] = set()
        self.anchors: dict[int, str] = {}
        self.bodies: dict[int, list[list[Node]]] = {}
        self.records: dict[int, list[list[Node]]] = {}
        self.field_counts: dict[int, int] = {}
        self.used_bodies: set[int] = set()
        self.annotations: list[dict[str, object]] = []
        self.comment_sizes: list[int] = []
        self.complete = True

    def index(self, roots: list[Node]) -> None:
        self.nodes.clear()
        self.anchors.clear()
        self.bodies.clear()
        self.annotations.clear()
        self.comment_sizes.clear()
        self.records.clear()
        self.field_counts.clear()
        self.used_bodies.clear()
        for root in roots:
            if root.record.tag != 66:
                continue
            children = root.children
            position = 0
            while position < len(children):
                self.checkpoint()
                marker = children[position]
                position += 1
                if marker.record.tag != 93:
                    continue
                if len(marker.record.payload) != 4:
                    self.unsupported(
                        marker.record.context, "unsupported memo body marker"
                    )
                    continue
                number = struct.unpack("<I", marker.record.payload)[0]
                owned = [marker]
                body: list[Node] = []
                while position < len(children) and children[position].record.tag in {
                    72,
                    66,
                }:
                    child = children[position]
                    owned.append(child)
                    if child.record.tag == 66:
                        body.append(child)
                    position += 1
                if body:
                    self.bodies.setdefault(number, []).append(body)
                    self.records.setdefault(number, []).append(owned)
                    self.nodes.update(id(node) for node in owned)

        pending: list[tuple[Node, str | None]] = [
            (root, "") for root in reversed(roots)
        ]
        while pending:
            node, owner = pending.pop()
            self.checkpoint()
            if node.record.tag != 66 or id(node) in self.nodes:
                continue
            anchored = (
                self._anchored_controls(node)
                if self.bodies
                and any(
                    child.record.tag == 71
                    and control_id(child.record.payload) in _OWNED_CONTROL_CODES
                    for child in node.children
                )
                else None
            )
            control_counts: dict[str, int] = {}
            for child in node.children:
                self.checkpoint()
                if child.record.tag != 71:
                    continue
                kind = control_id(child.record.payload)
                if kind == "%unk":
                    reader = Reader(child.record.payload, child.record.context)
                    reader.take(9)
                    command = reader.string()
                    reader.take(4)
                    number = memo_number(command, reader.data[reader.pos :])
                    if number is not None:
                        if owner is not None:
                            self.anchors[id(child)] = owner
                        self.field_counts[number] = self.field_counts.get(number, 0) + 1
                elif kind in _OWNED_CONTROL_CODES:
                    control_counts[kind] = control_counts.get(kind, 0) + 1
                    if (
                        kind not in {"head", "foot"}
                        and anchored is not None
                        and control_counts[kind] > anchored.get(kind, 0)
                    ):
                        continue
                    if kind != "tbl ":
                        if self.bodies:
                            if kind == "gso ":
                                drawing_paragraphs = self._drawing_paragraphs(child)
                                pending.extend(
                                    (
                                        paragraph,
                                        drawing_owner if owner is not None else None,
                                    )
                                    for paragraph, drawing_owner in drawing_paragraphs
                                )
                            else:
                                pending.extend(
                                    (entry, None)
                                    for entry in child.children
                                    if entry.record.tag == 66
                                )
                        continue
                    cell_owner = None
                    before_definition = True
                    for entry in child.children:
                        self.checkpoint()
                        if entry.record.tag == 77:
                            before_definition = False
                        elif entry.record.tag == 72 and not before_definition:
                            cell_owner = entry.record.context
                        elif entry.record.tag == 66:
                            if before_definition and self.bodies:
                                pending.append((entry, None))
                            elif cell_owner is not None:
                                pending.append(
                                    (entry, cell_owner if owner is not None else None)
                                )

    def _text_checkpoint(self) -> bool:
        self.checkpoint()
        return False

    def _anchored_controls(self, paragraph: Node) -> dict[str, int]:
        counts: dict[str, int] = {}
        remaining = self.max_text_units
        for child in paragraph.children:
            self.checkpoint()
            if child.record.tag != 67:
                continue
            for token in text_tokens(
                child.record.payload,
                child.record.context,
                remaining,
                cancelled=self._text_checkpoint,
            ):
                name = token.control
                if (
                    name is not None
                    and name in _OWNED_CONTROL_CODES
                    and token.code == _OWNED_CONTROL_CODES[name]
                ):
                    counts[name] = counts.get(name, 0) + 1
            remaining -= len(child.record.payload) // 2
        return counts

    def _drawing_paragraphs(self, control: Node) -> Iterator[tuple[Node, str | None]]:
        pending = []
        for child in control.children:
            self.checkpoint()
            if child.record.tag == 66:
                yield child, None
            elif child.record.tag == 76:
                pending.append(child)
        while pending:
            component = pending.pop()
            self.checkpoint()
            kind = control_id(component.record.payload)
            paragraphs = drawing_text_list(component, self.checkpoint)
            if paragraphs is not None:
                for paragraph in paragraphs:
                    yield paragraph, component.record.context
                continue
            for child in component.children:
                self.checkpoint()
                if kind == "$rec" and child.record.tag == 66:
                    yield child, component.record.context
                elif kind == "$con" and child.record.tag == 76:
                    pending.append(child)

    def run(
        self,
        state: FieldState,
        ctrl: Node,
        section: Section,
        parse: Callable[[Node, Section], list[Block]],
    ) -> Run:
        children: list[Block] = []
        if state.semantic.get("field_type") == "MEMO":
            number = state.semantic.get("memo_number")
            assert isinstance(number, int)
            bodies = self.bodies.get(number, [])
            unique_body = (
                len(bodies) == 1
                and id(ctrl) in self.anchors
                and self.field_counts.get(number) == 1
                and number not in self.used_bodies
            )
            if unique_body:
                self.used_bodies.add(number)
                for paragraph in bodies[0]:
                    children.extend(parse(paragraph, section))
            state.comment = {
                "type": "comment",
                "element_type": "fieldBegin",
                "comment_id": state.semantic["field_id"],
                "source": section.source_path,
                "source_ref": ctrl.record.context,
                "anchor_owner_ref": self.anchors.get(id(ctrl), ctrl.record.context)
                or section.source_path,
                "anchor_status": "missing",
                "body_status": "resolved"
                if unique_body
                else "ambiguous"
                if bodies
                else "missing",
            }
            command = state.semantic.get("instruction")
            if isinstance(command, str):
                parts = command.split("/")
                if len(parts) == 7 and parts[-1] in {r"\;;", r"\\;;"}:
                    state.comment["author"] = parts[5]
            size = len(json.dumps(state.comment).encode("utf-8"))
            self.reserve(size)
            self.comment_sizes.append(size)
            self.annotations.append(state.comment)
        return Run(text="", semantic=state.semantic, children=children)

    def finish(self, section: Section, relationships: list[dict[str, object]]) -> None:
        resolve_threads(
            self.annotations,
            relationships,
            self.checkpoint,
            self.max_depth,
            complete=self.complete,
        )
        for comment, reserved in zip(self.annotations, self.comment_sizes):
            difference = len(json.dumps(comment).encode("utf-8")) - reserved
            if difference:
                self.reserve(difference)
        section.annotations.extend(self.annotations)
        for number, groups in self.records.items():
            if number not in self.used_bodies:
                for group in groups:
                    annotation: dict[str, object] = {
                        "type": "comment",
                        "element_type": "orphan_memo_body",
                        "source": section.source_path,
                        "source_ref": group[0].record.context,
                        "memo_number": number,
                        "records": [
                            record
                            for node in group
                            for record in self.raw_records(node)
                        ],
                    }
                    self.reserve(len(json.dumps(annotation).encode("utf-8")))
                    section.annotations.append(annotation)
                    self.unsupported(
                        group[0].record.context,
                        "unresolved memo body ownership; source records retained",
                    )
        resolved = {
            c["comment_id"]
            for c in self.annotations
            if c["thread_status"] == "resolved"
        }
        known_ids = {c["comment_id"] for c in self.annotations}
        if any(
            relation["id"] in known_ids and relation["id"] not in resolved
            for relation in relationships
        ):
            self.unsupported("MemoExtended", "unresolved memo reply relationship")
        for comment in self.annotations:
            if (
                comment["anchor_status"] != "resolved"
                or comment["body_status"] != "resolved"
                or comment["thread_status"] not in {"root", "resolved"}
            ):
                self.unsupported(
                    str(comment["source_ref"]),
                    "unresolved memo body, anchor or reply relationship",
                )
