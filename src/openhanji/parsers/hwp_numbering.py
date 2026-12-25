"""HWP record adapters for source-order numbering annotations."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from openhanji.parsers.hwp_drawing_text import drawing_text_list
from openhanji.parsers.hwp_records import Reader, control_id
from openhanji.parsers.hwp_support import DocInfo
from openhanji.parsers.numbering import (
    NUMBER_FORMATS,
    NumberingCounters,
    NumberingLevel,
)

if TYPE_CHECKING:
    from openhanji.parsers.hwp import Node


class HwpNumberingState(NumberingCounters):
    def __init__(
        self,
        info: DocInfo,
        checkpoint: Callable[[], None],
        max_text_units: int,
        missing: Callable[[str, str, int], None],
    ) -> None:
        super().__init__(checkpoint, max_text_units)
        self.info = info
        self.missing = missing
        self.outline_id: int | None = None
        self.revision_context = False
        self.ambiguous_context = False
        self.reference_owners: dict[int, set[str]] = {}

    def section(
        self,
        roots: list[Node],
        source: str,
        *,
        context_complete: bool,
        revision_context: bool,
        reserve: Callable[[dict[str, object]], None],
        formatting_history: bool = False,
        ordinary_ranges: set[str] | frozenset[str] = frozenset(),
    ) -> list[dict[str, object]]:
        if not self.info.paras:
            return []
        outline_ids = []
        pending = [(root, "body") for root in reversed(roots)]
        isolated_paragraphs: set[str] = set()
        self.revision_context |= revision_context and not formatting_history
        while pending:
            self.checkpoint()
            node, owner = pending.pop()
            record = node.record
            if record.tag == 71:
                name = control_id(record.payload)
                if name in {"fn  ", "en  "}:
                    owner = "note:" + record.context
                elif name == "gso ":
                    owner = "drawing-control:" + record.context
                elif name not in {"tbl ", "secd", "cold"}:
                    owner = "other:" + record.context
            elif (
                record.tag == 76
                and owner.startswith("drawing-control:")
                and drawing_text_list(node, self.checkpoint) is not None
            ):
                owner = "drawing:" + record.context
            elif record.tag == 66 and len(record.payload) >= 10:
                reader = Reader(record.payload, record.context)
                reader.take(8)
                shape_id = reader.number("H")
                if owner.startswith(("note:", "drawing:")):
                    isolated_paragraphs.add(record.context)
                if 0 <= shape_id < len(self.info.paras):
                    shape = self.info.paras[shape_id]
                    if shape.kind == 2 and shape.numbering > 0:
                        owners = self.reference_owners.setdefault(
                            shape.numbering, set()
                        )
                        owners.add(owner)
                        if len(owners) > 1 and any(
                            value.startswith(("note:", "drawing:")) for value in owners
                        ):
                            self.uncertain.add(f"number:{shape.numbering}")
            if record.tag == 71 and control_id(record.payload) == "secd":
                reader = Reader(record.payload, record.context)
                reader.take(18)
                outline_ids.append(reader.number("H"))
            if (
                record.tag == 70
                and not formatting_history
                and record.context not in ordinary_ranges
            ):
                self.revision_context = True
            pending.extend((child, owner) for child in reversed(node.children))
        outline_id = outline_ids[0] if len(outline_ids) == 1 else None
        if outline_id != self.outline_id:
            if outline_id is not None and 1 <= outline_id <= len(self.info.numberings):
                if self.info.numberings[outline_id - 1].start > 0:
                    self.outline = [None] * 10
            self.outline_id = outline_id
        result = []
        stack = [(root, True) for root in reversed(roots)]
        while stack:
            self.checkpoint()
            node, owned = stack.pop()
            record = node.record
            if record.tag == 66:
                reader = Reader(record.payload, record.context)
                reader.take(8)
                shape_id = reader.number("H")
                if not 0 <= shape_id < len(self.info.paras):
                    self.ambiguous_context = True
                else:
                    shape = self.info.paras[shape_id]
                    if shape.kind in (1, 2):
                        is_outline = shape.kind == 1
                        ref = outline_id if is_outline else shape.numbering
                        if (
                            is_outline
                            and ref is not None
                            and ref > len(self.info.numberings)
                        ):
                            self.missing(record.context, "numbering", ref)
                        key = "outline" if is_outline else f"number:{ref}"
                        item: dict[str, object] = {
                            "type": "numbering",
                            "source": source,
                            "source_ref": record.context,
                            "label_basis": "source",
                            "kind": "OUTLINE" if is_outline else "NUMBER",
                            "shape_id": str(shape_id),
                            "definition_id": str(ref) if ref is not None else "",
                            "level": str(shape.level),
                        }
                        isolated = record.context in isolated_paragraphs
                        if not owned or (
                            isolated
                            and (
                                is_outline
                                or len(self.reference_owners.get(ref or 0, set())) != 1
                            )
                        ):
                            status = "unsupported_owner"
                            self.uncertain.add(key)
                        elif (
                            not context_complete
                            or self.ambiguous_context
                            or key in self.uncertain
                        ):
                            status = "missing_context"
                        elif self.revision_context:
                            status = "revision_context"
                            if (
                                not is_outline
                                and shape.level == 0
                                and ref is not None
                                and 1 <= ref <= len(self.info.numberings)
                                and self.info.numberings[ref - 1].levels
                            ):
                                head = self.info.numberings[ref - 1].levels[0]
                                if (
                                    head.format == "^1."
                                    and ((head.flags >> 5) & 255) == 0
                                    and head.start is not None
                                    and head.start > 0
                                ):
                                    item["revision_counter_start"] = head.start
                        elif ref is None or not 1 <= ref <= len(self.info.numberings):
                            status = "unresolved_definition"
                            self.uncertain.add(key)
                        else:
                            definition = self.info.numberings[ref - 1]
                            levels: dict[int, NumberingLevel | None] = {
                                i: NumberingLevel(
                                    head.format,
                                    NUMBER_FORMATS[(head.flags >> 5) & 255]
                                    if ((head.flags >> 5) & 255) < len(NUMBER_FORMATS)
                                    else "UNSUPPORTED",
                                    head.start,
                                )
                                for i, head in enumerate(definition.levels)
                            }
                            status = self.advance(
                                item, levels, shape.level, key, is_outline
                            )
                        item["status"] = status
                        reserve(item)
                        result.append(item)
            if record.tag == 71:
                name = control_id(record.payload)
                if name == "tbl ":
                    before_definition = True
                    children = []
                    for child in node.children:
                        if child.record.tag == 77:
                            before_definition = False
                        children.append((child, owned and not before_definition))
                    stack.extend(reversed(children))
                elif name == "gso ":
                    stack.extend(
                        (child, owned and child.record.tag == 76)
                        for child in reversed(node.children)
                    )
                elif name in {"fn  ", "en  "}:
                    stack.extend((child, owned) for child in reversed(node.children))
                else:
                    stack.extend((child, False) for child in reversed(node.children))
            elif record.tag == 76:
                stack.extend(
                    (child, owned and child.record.context in isolated_paragraphs)
                    for child in reversed(node.children)
                )
            else:
                stack.extend(
                    (child, owned and record.tag in {66, 72})
                    for child in reversed(node.children)
                )
        return result
