"""ViewText ranges on the HWP UTF-16 source axis."""

from __future__ import annotations

import json
import struct
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from openhanji.exceptions import NotSupportedError
from openhanji.parsers.hwp_drawing_text import drawing_text_list
from openhanji.parsers.hwp_records import (
    TextToken,
    control_id,
    ordinary_range,
    text_tokens,
)

if TYPE_CHECKING:
    from openhanji.document import Paragraph, Run
    from openhanji.parsers.hwp import Node
    from openhanji.parsers.hwp_records import Limits
    from openhanji.parsers.hwp_support import DocInfo


@dataclass
class History:
    change_ids: set[str] = field(default_factory=set)
    paragraphs: dict[str, list[tuple[int, int, dict[str, object]]]] = field(
        default_factory=dict
    )
    objects: dict[str, dict[str, object]] = field(default_factory=dict)
    ends: dict[str, dict[str, object]] = field(default_factory=dict)
    next_paragraph: dict[str, str] = field(default_factory=dict)
    annotations: list[dict[str, object]] = field(default_factory=list)
    formatting: dict[str, tuple[int, int, dict[str, object]]] = field(
        default_factory=dict
    )

    def preserves_numbering(
        self, roots: list[Node], info: DocInfo, checkpoint: Callable[[], None]
    ) -> bool:
        if not self.formatting or not self.annotations:
            return False
        paragraph_ranges = 0
        for annotation in self.annotations:
            checkpoint()
            if annotation.get("type") == "paragraph_range":
                continue
            ranges = annotation.get("ranges")
            if (
                annotation.get("element_type") != "native_range_record"
                or not isinstance(ranges, list)
                or not ranges
            ):
                return False
            for item in ranges:
                checkpoint()
                if not isinstance(item, dict) or item.get("kind_raw") not in {18, 19}:
                    return False
                if (
                    item.get("status") == "unassigned"
                    and item.get("scope") != "paragraph_end"
                ):
                    return False
                paragraph_ranges += item.get("kind_raw") == 19
        if not paragraph_ranges:
            return True
        checked = 0
        pending = list(roots)
        while pending:
            checkpoint()
            node = pending.pop()
            candidate = self.formatting.get(node.record.context)
            if candidate is not None and candidate[2]["kind_raw"] == 19:
                original_ref = int(str(candidate[2]["original_shape_id"]))
                current_ref = struct.unpack_from("<H", node.record.payload, 8)[0]
                if not (
                    0 <= original_ref < len(info.paras)
                    and 0 <= current_ref < len(info.paras)
                ):
                    return False
                original, current = info.paras[original_ref], info.paras[current_ref]
                if (original.kind, original.level, original.numbering) != (
                    current.kind,
                    current.level,
                    current.numbering,
                ):
                    return False
                checked += 1
            pending.extend(node.children)
        return checked == paragraph_ranges

    def finish_formatting_history(
        self,
        paragraphs: Iterable[Paragraph],
        annotations: list[dict[str, object]],
        checkpoint: Callable[[], None],
    ) -> list[tuple[int, str, str, bool]]:
        counts: dict[tuple[int, str], int] = {}
        for annotation in self.annotations:
            checkpoint()
            for item in cast(list[dict[str, object]], annotation.get("ranges", [])):
                checkpoint()
                kind = item.get("kind_raw")
                if kind in {18, 19} and item.get("scope") != "paragraph_end":
                    key = (kind, str(item["change_id"]))
                    counts[key] = counts.get(key, 0) + 1
        if not counts:
            return []
        runs: dict[tuple[int, str], list[Run]] = defaultdict(list)
        owners: dict[tuple[int, str], set[str | None]] = defaultdict(set)
        shapes: dict[tuple[int, str], set[str | None]] = defaultdict(set)
        paragraph_shapes: dict[str, str | None] = {}
        paragraph_snapshots: dict[tuple[int, str], list[dict[str, object]]] = (
            defaultdict(list)
        )
        paragraph_groups = any(key[0] == 19 for key in counts)
        for paragraph in paragraphs:
            checkpoint()
            if paragraph.source_ref is not None and paragraph_groups:
                shape = (paragraph.formatting or {}).get("paragraph_shape_id")
                shape = shape if isinstance(shape, str) else None
                reference = paragraph.source_ref
                if (
                    reference in paragraph_shapes
                    and paragraph_shapes[reference] != shape
                ):
                    paragraph_shapes[reference] = None
                else:
                    paragraph_shapes[reference] = shape
            for run in paragraph.runs:
                checkpoint()
                snapshot = (run.revision or {}).get("formatting")
                if not isinstance(snapshot, dict):
                    continue
                key = (18, str(snapshot.get("change_id")))
                if key in counts:
                    runs[key].append(run)
                    owners[key].add(paragraph.source_ref)
        for annotation in annotations if paragraph_groups else ():
            checkpoint()
            snapshot = annotation.get("formatting_revision")
            if not isinstance(snapshot, dict) or snapshot.get("kind") != "paragraph":
                continue
            key = (19, str(snapshot.get("change_id")))
            if key not in counts:
                continue
            paragraph_snapshots[key].append(annotation)
            snapshot_reference = annotation.get("source_ref")
            original = snapshot.get("original")
            if (
                isinstance(snapshot_reference, str)
                and isinstance(original, dict)
                and (counts[key] == 1 or set(original) == {"align"})
            ):
                owners[key].add(snapshot_reference)
                shapes[key].add(paragraph_shapes.get(snapshot_reference))
        unresolved: list[tuple[int, str, str, bool]] = []
        discarded: set[int] = set()
        for key, count in counts.items():
            checkpoint()
            if key == (18, "0"):
                unresolved.append((*key, "unassigned character ranges", False))
                continue
            if len(owners[key]) != count or None in owners[key]:
                reason = f"snapshot owners {len(owners[key])}, ranges {count}"
            elif key[0] == 19 and None in shapes[key]:
                reason = "unresolved current paragraph shape"
            elif key[0] == 19 and len(shapes[key]) != 1:
                reason = "conflicting current paragraph shapes"
            else:
                continue
            unresolved.append((*key, reason, count > 1))
            discarded.update(id(item) for item in paragraph_snapshots.get(key, ()))
            for run in runs.get(key, ()):
                checkpoint()
                assert run.revision is not None
                del run.revision["formatting"]
                if not run.revision.get("ranges"):
                    run.revision = None
        if discarded:
            retained = []
            for item in annotations:
                checkpoint()
                if id(item) not in discarded:
                    retained.append(item)
            annotations[:] = retained
        return unresolved


class UnsupportedHistory(NotSupportedError):
    pass


def _owned_paragraphs(
    roots: list[Node], checkpoint: Callable[[], None], reserve: Callable[[int], None]
) -> tuple[list[Node], dict[str, str], set[str]]:
    paragraphs: list[Node] = []
    following: dict[str, str] = {}
    cell_joins: set[str] = set()
    pending: list[tuple[list[Node], Node | None]] = [(roots, None)]
    if any(node.record.tag != 66 for node in roots):
        raise UnsupportedHistory("non-paragraph history root")
    while pending:
        siblings, parent = pending.pop()
        drawing_owner = True
        if parent is not None and parent.record.tag == 76:
            kind = control_id(parent.record.payload)
            drawing_owner = (
                kind == "$rec" or drawing_text_list(parent, checkpoint) is not None
            )
        previous: Node | None = None
        memo_body = False
        table_body = False
        for node in siblings:
            checkpoint()
            if (
                node.record.tag == 77
                and parent is not None
                and parent.record.tag == 71
                and control_id(parent.record.payload) == "tbl "
            ):
                table_body = True
            if parent is not None and parent.record.tag == 66:
                if node.record.tag == 93:
                    if len(node.record.payload) != 4:
                        raise UnsupportedHistory("invalid memo paragraph owner")
                    memo_body = True
                elif node.record.tag not in {66, 72}:
                    memo_body = False
            if node.record.tag == 66:
                if parent is not None and parent.record.tag not in {66, 71, 76}:
                    raise UnsupportedHistory(
                        f"{node.record.context}: unknown paragraph owner"
                    )
                if (
                    parent is not None
                    and parent.record.tag == 71
                    and control_id(parent.record.payload)
                    not in {"tbl ", "gso ", "head", "foot", "fn  ", "en  "}
                ):
                    raise UnsupportedHistory(
                        f"{node.record.context}: unknown control paragraph owner"
                    )
                if parent is not None and parent.record.tag == 76 and not drawing_owner:
                    raise UnsupportedHistory(
                        f"{node.record.context}: unknown drawing paragraph owner"
                    )
                if parent is not None and parent.record.tag == 66 and not memo_body:
                    raise UnsupportedHistory(
                        f"{node.record.context}: unknown nested paragraph owner"
                    )
                paragraphs.append(node)
                if previous is not None:
                    reference = previous.record.context
                    next_reference = node.record.context
                    reserve(
                        len(json.dumps({reference: next_reference}).encode("utf-8"))
                    )
                    following[reference] = next_reference
                    if table_body:
                        reserve(len(reference.encode("utf-8")))
                        cell_joins.add(reference)
                previous = node
            else:
                # List headers and memo markers start distinct source owners.
                previous = None
            if node.children:
                pending.append((node.children, node))
    return (
        sorted(paragraphs, key=lambda node: node.record.offset),
        following,
        cell_joins,
    )


def section_history(
    roots: list[Node],
    definitions: list[dict[str, object]],
    limits: Limits,
    checkpoint: Callable[[], None],
    reserve: Callable[[int], None],
) -> History:
    changes = {
        str(item["revision_id"]): item.get("revision_metadata")
        for item in definitions
        if item.get("record_tag") == 96 and "revision_id" in item
    }
    formatting_only = bool(changes) and all(
        isinstance(change, dict) and change.get("kind_raw") in {18, 19}
        for change in changes.values()
    )
    change_refs = {
        str(item["revision_id"]): item.get("source_ref")
        for item in definitions
        if item.get("record_tag") == 96 and "revision_id" in item
    }
    formatting_candidates: dict[str, list[tuple[int, int, dict[str, object]]]] = {}
    formatting_counts: dict[str, int] = {}
    result = History()
    merged_paragraphs: set[str] = set()
    deleted_paragraphs: set[str] = set()
    empty_body_paragraphs: set[str] = set()
    paragraph_format_joins: set[str] = set()
    paragraphs, result.next_paragraph, cell_joins = _owned_paragraphs(
        roots, checkpoint, reserve
    )

    def poll() -> bool:
        checkpoint()
        return False

    for node in paragraphs:
        checkpoint()
        if len(node.record.payload) < 24:
            raise UnsupportedHistory("truncated history paragraph header")
        merged = struct.unpack_from("<H", node.record.payload, 22)[0]
        if merged not in {0, 1}:
            raise UnsupportedHistory(
                f"{node.record.context}: unsupported merged paragraph flag"
            )
        if merged:
            merged_paragraphs.add(node.record.context)
        tokens: list[tuple[int, TextToken]] = []
        position = 0
        range_records = []
        controls: dict[str, list[Node]] = {}
        for child in node.children:
            checkpoint()
            tag = child.record.tag
            if tag == 67:
                fragment = text_tokens(
                    child.record.payload,
                    child.record.context,
                    limits.text_units - position,
                    cancelled=poll,
                )
                tokens.extend((position + t.position, t) for t in fragment)
                position += len(child.record.payload) // 2
            elif tag == 70:
                if child.children:
                    raise UnsupportedHistory("unexpected range-tag child")
                range_records.append(child.record)
            elif tag == 71:
                controls.setdefault(control_id(child.record.payload), []).append(child)
            elif tag not in {66, 68, 69, 72, 93}:
                raise UnsupportedHistory("unknown history paragraph record")
        declared_units = struct.unpack_from("<I", node.record.payload)[0] & 0x7FFFFFFF
        if position == 0 and declared_units == 1:
            # Empty HWP paragraphs may omit PARA_TEXT but still own a terminator.
            tokens.append((0, TextToken("", 0, 1, 13)))
            position = 1
        if node.record.level == 0 and len(tokens) == 1 and tokens[0][1].code == 13:
            reserve(len(node.record.context.encode("utf-8")))
            empty_body_paragraphs.add(node.record.context)
        boundaries = {p for p, _ in tokens} | {position}
        if position != declared_units and not (position == 0 and declared_units <= 1):
            raise UnsupportedHistory("history paragraph text count mismatch")
        excluded_positions = [
            p
            for p, t in tokens
            if not t.text
            and t.code != 13
            and not (t.code == 11 and t.control in {"tbl ", "gso "})
        ]
        if any(t.code == 13 and p + t.units != position for p, t in tokens):
            raise UnsupportedHistory("nonterminal paragraph terminator")
        events: dict[int, list[tuple[int, bool]]] = {}
        ranges: list[dict[str, object]] = []
        total_ranges = 0
        for record in range_records:
            checkpoint()
            if not record.payload or len(record.payload) % 12:
                raise UnsupportedHistory("invalid range-tag length")
            markers: list[dict[str, int]] = []
            decoded: list[dict[str, object]] = []
            annotation: dict[str, object] = {
                "type": "revision",
                "element_type": "native_range_record",
                "record_offset": record.offset,
                "source": record.stream,
                "source_ref": record.context,
                "record_tag": record.tag,
                "payload_hex": "",
                "ranges": [],
            }
            for start, end, tag in struct.iter_unpack("<III", record.payload):
                checkpoint()
                total_ranges += 1
                marker = ordinary_range(start, end, tag)
                if marker is not None:
                    if start >= end or start not in boundaries or end not in boundaries:
                        raise UnsupportedHistory(
                            f"{record.context}: invalid paragraph range"
                        )
                    reserve(len(json.dumps(marker)) + (2 if markers else 0))
                    markers.append(marker)
                    continue
                kind, identifier = tag >> 24, str(tag & 0xFFFFFF)
                change = changes.get(identifier)
                terminated = kind == 18 and bool(tokens) and tokens[-1][1].code == 13
                character_end = (
                    terminated and start == tokens[-1][0] and end == position
                )
                unassigned = identifier == "0" and terminated and (
                    character_end
                    or (
                        formatting_only
                        and start == 0
                        and end in (tokens[-1][0], position)
                    )
                )
                if not unassigned and (
                    kind not in {16, 17, 18, 19}
                    or not isinstance(change, dict)
                    or change.get("kind_raw") != kind
                    or (kind in {16, 17} and change.get("hide_raw") not in {0, 1})
                    or change.get("author_status") == "unavailable"
                ):
                    raise UnsupportedHistory(
                        f"{record.context}: "
                        "unresolved range kind, identity or visibility"
                    )
                if end > position:
                    raise UnsupportedHistory(
                        f"{record.context}: change {identifier} range [{start}, {end}) "
                        f"exceeds paragraph length {position} UTF-16 units"
                    )
                excluded = bisect_left(excluded_positions, start)
                if (
                    start not in boundaries
                    or end not in boundaries
                    or start >= end
                    or (
                        kind in {16, 17}
                        and excluded < len(excluded_positions)
                        and excluded_positions[excluded] < end
                    )
                ):
                    raise UnsupportedHistory(
                        f"{record.context}: "
                        f"change {identifier} range [{start}, {end}) has an invalid "
                        f"boundary or control in a {position}-unit paragraph"
                    )
                if not unassigned:
                    result.change_ids.add(identifier)
                decoded_range: dict[str, object] = {
                    "start": start,
                    "end": end,
                    "kind_raw": kind,
                    "change_id": identifier,
                }
                if character_end:
                    decoded_range["scope"] = "paragraph_end"
                if unassigned:
                    decoded_range["status"] = "unassigned"
                reserve(
                    len(json.dumps(decoded_range).encode("utf-8"))
                    + (2 if decoded else 0)
                )
                decoded.append(decoded_range)
                if character_end:
                    continue
                if kind in {18, 19}:
                    reference = node.record.context
                    formatting_counts[reference] = (
                        formatting_counts.get(reference, 0) + 1
                    )
                    if unassigned:
                        continue
                    assert isinstance(change, dict)
                    shape_id = change.get("formatting_id")
                    change_ref = change_refs.get(identifier)
                    if (
                        change.get("formatting_status") == "resolved"
                        and isinstance(shape_id, str)
                        and isinstance(change_ref, str)
                    ):
                        descriptor: dict[str, object] = {
                            "kind_raw": kind,
                            "original_shape_id": shape_id,
                            "change_id": identifier,
                            "source": "DocInfo",
                            "change_ref": change_ref,
                        }
                        reserve(len(json.dumps(descriptor).encode("utf-8")))
                        formatting_candidates.setdefault(reference, []).append(
                            (start, end, descriptor)
                        )
                        if kind == 19 and start == 0 and end == position:
                            reserve(len(reference.encode("utf-8")))
                            paragraph_format_joins.add(reference)
                    continue
                value: dict[str, object] = {
                    "kind": "insert" if kind == 16 else "delete",
                    "change_id": identifier,
                    "source_ref": record.context,
                    "start": start,
                    "end": end,
                }
                index = len(ranges)
                ranges.append(value)
                events.setdefault(start, []).append((index, True))
                events.setdefault(end, []).append((index, False))
            if decoded:
                reserve(
                    len(json.dumps(annotation).encode("utf-8"))
                    + 2 * len(record.payload)
                )
                annotation["ranges"] = decoded
                annotation["payload_hex"] = record.payload.hex()
                result.annotations.append(annotation)
            if markers:
                ordinary = {
                    "type": "paragraph_range",
                    "record_offset": record.offset,
                    "source": record.stream,
                    "source_ref": record.context,
                    "paragraph_ref": node.record.context,
                    "ranges": [],
                }
                reserve(len(json.dumps(ordinary).encode("utf-8")))
                ordinary["ranges"] = markers
                result.annotations.append(ordinary)
        declared = struct.unpack_from("<H", node.record.payload, 14)[0]
        if declared != total_ranges:
            raise UnsupportedHistory("range-tag count mismatch")
        active: dict[int, dict[str, object]] = {}
        segments: list[tuple[int, int, dict[str, object]]] = []
        previous_position = 0
        for position, changes_at_position in sorted(events.items()):
            checkpoint()
            if active and previous_position < position:
                metadata: dict[str, object] = {"ranges": list(active.values())}
                reserve(len(json.dumps(metadata).encode("utf-8")))
                segments.append((previous_position, position, metadata))
            for index, beginning in changes_at_position:
                if not beginning:
                    active.pop(index)
            for index, beginning in changes_at_position:
                if beginning:
                    active[index] = ranges[index]
            if len(active) > limits.depth:
                raise NotSupportedError("HWP revision range depth limit")
            previous_position = position
        result.paragraphs[node.record.context] = segments
        segment_index = 0
        control_counts: dict[str, int] = {}
        wholly_deleted = bool(tokens)
        for token_index, (position, token) in enumerate(tokens):
            if token_index % 1024 == 0:
                checkpoint()
            while (
                segment_index < len(segments) and segments[segment_index][1] <= position
            ):
                segment_index += 1
            token_revision = (
                segments[segment_index][2]
                if segment_index < len(segments)
                and segments[segment_index][0] <= position
                else None
            )
            if token.control not in {None, "secd", "cold"}:
                wholly_deleted = False
            if (token.text or token.code == 13) and not (
                token_revision is not None
                and any(
                    entry["kind"] == "delete"
                    for entry in cast(list[dict[str, object]], token_revision["ranges"])
                )
            ):
                wholly_deleted = False
            if token.code == 13 and token_revision is not None:
                result.ends[node.record.context] = token_revision
            elif token.code == 11 and token.control in {"tbl ", "gso "}:
                name = token.control
                ordinal = control_counts.get(name, 0)
                candidates = controls.get(name, [])
                if ordinal >= len(candidates):
                    raise UnsupportedHistory("missing object control")
                control_counts[name] = ordinal + 1
                if token_revision is not None:
                    result.objects[candidates[ordinal].record.context] = token_revision
        if wholly_deleted:
            deleted_paragraphs.add(node.record.context)
    if not result.change_ids:
        raise UnsupportedHistory("no verified revision ranges")
    expected_merged: set[str] = set()
    optional_merged: set[str] = set()
    for reference, revision in result.ends.items():
        checkpoint()
        following = result.next_paragraph.get(reference)
        if following is not None and any(
            entry["kind"] == "delete"
            for entry in cast(list[dict[str, object]], revision["ranges"])
        ):
            # The successor can record a full paragraph-format change instead
            # of a merged flag; cell and empty-body joins can omit both.
            if (
                reference in deleted_paragraphs
                or reference in cell_joins
                or following in empty_body_paragraphs
                or (
                    following in paragraph_format_joins
                    and formatting_counts[following] == 1
                )
            ):
                optional_merged.add(following)
            else:
                expected_merged.add(following)
    missing = expected_merged - merged_paragraphs
    unexpected = merged_paragraphs - expected_merged - optional_merged
    if missing or unexpected:
        mismatch = min(missing | unexpected)
        raise UnsupportedHistory(
            f"{mismatch}: inconsistent merged paragraph ownership or boundary"
        )
    for reference, format_candidates in formatting_candidates.items():
        checkpoint()
        if formatting_counts[reference] == 1 and len(format_candidates) == 1:
            result.formatting[reference] = format_candidates[0]
    result.annotations.sort(key=lambda item: int(str(item["record_offset"])))
    return result
