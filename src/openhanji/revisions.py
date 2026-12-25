"""Conservative HWPX revision ranges within one source paragraph.

Source: hancom-io/hwpx-owpml-model on GitHub,
commit 1453388472c703a4b299a0834f425cdac16644b9.
OWPML/Class/Para/trackchangetag.cpp defines case-sensitive Id/TcId and
end-marker paraend attributes. OWPML/Class/Para/t.cpp registers
insertBegin/insertEnd/deleteBegin/deleteEnd as text children.
This module does not interpret HWP binary revision records, formatting changes,
or ranges spanning source paragraphs. Paragraph-end revisions are opt-in for
callers that preserve boundary metadata separately from displayed text.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable

from openhanji.exceptions import NotSupportedError

_MARKERS = {
    "insertBegin": ("insert", True),
    "insertEnd": ("insert", False),
    "deleteBegin": ("delete", True),
    "deleteEnd": ("delete", False),
}
_SEPARATORS = {"lineBreak": "\n", "tab": "\t", "nbSpace": "\u00a0", "fwSpace": "\u3000"}


class RevisionLimitError(NotSupportedError):
    """Revision metadata exceeds the configured resource budget."""


def _uint_attribute(element: ET.Element, name: str) -> tuple[str, int]:
    value = element.get(name)
    if value is None or not value.isascii() or not value.isdecimal():
        raise NotSupportedError(f"Revision marker requires unsigned {name}")
    # Avoid parsing unbounded integer strings supplied outside the XML reader.
    normalized = value.lstrip("0") or "0"
    if len(normalized) > 10 or int(normalized) > 0xFFFFFFFF:
        raise NotSupportedError(f"Revision marker {name} exceeds uint32")
    return value, int(normalized)


def split_revision_text(
    element: ET.Element,
) -> list[tuple[str, dict[str, object] | None]]:
    """Return exact text chunks and their outer-to-inner revision ranges.

    Inside a range, metadata is ``{"ranges": [{"kind": "insert" | "delete",
    "id": str, "change_id": str}, ...]}``; outside it is ``None``. Literal XML
    text and tails are preserved without normalization. Empty ranges emit no
    invented text. The caller must retain source markers separately if needed.

    Every begin/end must balance inside this one ``t`` element. Unsupported or
    ambiguous boundaries raise before any partial result is returned. ``paraend``
    accepts XML boolean false/0, while true/1 is explicitly unsupported.
    """
    if element.tag.rsplit("}", 1)[-1] != "t":
        raise NotSupportedError("Revision splitting requires a single t element")
    return split_revision_scope([element])[id(element)]


def split_revision_scope(
    elements: Iterable[ET.Element | None],
    *,
    max_depth: int = 128,
    checkpoint: Callable[[], None] | None = None,
    paragraph_end_ranges: list[dict[str, str]] | None = None,
    allow_repeated_ends: bool = False,
    object_ranges: dict[int, list[dict[str, str]]] | None = None,
    allow_overlapping_kinds: bool = False,
) -> dict[int, list[tuple[str, dict[str, object] | None]]]:
    """Validate an ordered text scope before returning any revision chunks.

    ``None`` denotes a structural interruption that an active range cannot span.
    Marker pairs may cross text elements, but the caller owns paragraph and
    nested-content boundaries. ``object_ranges`` opts into whole-table, picture and
    recognized chart ranges; cells remain separate text scopes. Unknown children
    invalidate the scope.
    ``allow_overlapping_kinds`` permits crossing insert/delete history when the
    closing marker does not delete a paragraph boundary. Same-kind crossings
    remain unsupported.
    ``paragraph_end_ranges`` opts into terminal paragraph-mark revisions; its
    contents are extended only after validation succeeds. Repeated endpoints
    are optional and must agree with an already closed range in this scope.
    """
    stack: list[tuple[tuple[str, int, int], dict[str, str]]] = []
    active: set[tuple[str, int, int]] = set()
    closed: dict[tuple[str, int, int], bool] = {}
    adjacent_end: tuple[str, int, int] | None = None
    chunks: dict[int, list[tuple[str, dict[str, object] | None]]] = {}
    result: list[tuple[str, dict[str, object] | None]] = []
    boundary: dict[tuple[str, int, int], dict[str, str]] = {}
    pending_objects: dict[int, list[dict[str, str]]] = {}

    def append(text: str | None) -> None:
        nonlocal adjacent_end
        if text:
            adjacent_end = None
            if boundary:
                raise NotSupportedError("Text follows a paragraph-end revision")
            revision: dict[str, object] | None = (
                {"ranges": [item.copy() for _, item in stack]} if stack else None
            )
            result.append((text, revision))

    for element in elements:
        if checkpoint:
            checkpoint()
        if element is None:
            adjacent_end = None
            if stack or boundary:
                raise NotSupportedError("Revision range spans a structural object")
            continue
        tag = element.tag.rsplit("}", 1)[-1]
        if tag in {"tbl", "pic", "chart", "ole"} and object_ranges is not None:
            adjacent_end = None
            if boundary:
                raise NotSupportedError("Object follows a paragraph-end revision")
            if stack:
                pending_objects[id(element)] = [item.copy() for _, item in stack]
            continue
        if tag != "t":
            raise NotSupportedError("Revision scope requires t elements")
        result = []
        chunks[id(element)] = result
        append(element.text)
        for child in element:
            if checkpoint:
                checkpoint()
            name = child.tag.rsplit("}", 1)[-1]
            if name in _MARKERS:
                if len(child) or child.text:
                    raise NotSupportedError("Revision markers must contain no content")
                kind, begin = _MARKERS[name]
                field_id, numeric_id = _uint_attribute(child, "Id")
                change_id, numeric_change_id = _uint_attribute(child, "TcId")
                paraend = child.get("paraend")
                if paraend is not None:
                    if paraend not in {"true", "false", "1", "0"}:
                        raise NotSupportedError(
                            "Revision paraend must be an XML boolean"
                        )
                    if begin:
                        raise NotSupportedError("Revision begin marker has paraend")
                    if paraend in {"true", "1"} and paragraph_end_ranges is None:
                        raise NotSupportedError(
                            "Paragraph-end revisions are unsupported"
                        )
                key = (kind, numeric_id, numeric_change_id)
                if begin:
                    adjacent_end = None
                    if boundary:
                        raise NotSupportedError("Revision begins after paragraph end")
                    if key in active:
                        raise NotSupportedError("Duplicate active revision range")
                    if len(stack) >= max_depth:
                        raise RevisionLimitError("Revision range depth limit")
                    active.add(key)
                    stack.append(
                        (
                            key,
                            {"kind": kind, "id": field_id, "change_id": change_id},
                        )
                    )
                elif (
                    allow_repeated_ends
                    and (not stack or key == adjacent_end)
                    and key in closed
                    and closed[key] == (paraend in {"true", "1"})
                ):
                    pass
                elif key not in active:
                    raise NotSupportedError("Mismatched or crossing revision range")
                else:
                    position = next(
                        i
                        for i, (active_key, _) in enumerate(stack)
                        if active_key == key
                    )
                    if position != len(stack) - 1 and (
                        not allow_overlapping_kinds
                        or paraend in {"true", "1"}
                        or any(
                            active_key[0] == kind
                            for active_key, _ in stack[position + 1 :]
                        )
                    ):
                        raise NotSupportedError("Mismatched or crossing revision range")
                    if paraend in {"true", "1"}:
                        for active_key, metadata in stack:
                            boundary[active_key] = metadata.copy()
                    stack.pop(position)
                    active.remove(key)
                    closed[key] = paraend in {"true", "1"}
                    adjacent_end = None if closed[key] else key
            elif name in _SEPARATORS:
                if len(child) or child.text:
                    raise NotSupportedError("Inline separator has unexpected content")
                append(_SEPARATORS[name])
            else:
                raise NotSupportedError(f"Unsupported revision text child: {name}")
            append(child.tail)
    if stack:
        raise NotSupportedError("Revision range extends beyond its text scope")
    if paragraph_end_ranges is not None:
        paragraph_end_ranges.extend(boundary.values())
    if object_ranges is not None:
        object_ranges.update(pending_objects)
    return chunks
