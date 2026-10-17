"""Conservative HWPX revision ranges contained in one text element.

Source: hancom-io/hwpx-owpml-model on GitHub,
commit 1453388472c703a4b299a0834f425cdac16644b9.
OWPML/Class/Para/trackchangetag.cpp defines case-sensitive Id/TcId and
end-marker paraend attributes. OWPML/Class/Para/t.cpp registers
insertBegin/insertEnd/deleteBegin/deleteEnd as text children.
This module does not interpret HWP binary revision records, formatting changes,
paragraph-end changes, or ranges spanning text elements.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from openhanji.exceptions import NotSupportedError

_MARKERS = {
    "insertBegin": ("insert", True),
    "insertEnd": ("insert", False),
    "deleteBegin": ("delete", True),
    "deleteEnd": ("delete", False),
}
_SEPARATORS = {"lineBreak": "\n", "tab": "\t", "nbSpace": "\u00a0", "fwSpace": "\u3000"}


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
    stack: list[tuple[tuple[str, int, int], dict[str, str]]] = []
    result: list[tuple[str, dict[str, object] | None]] = []

    def append(text: str | None) -> None:
        if text:
            revision: dict[str, object] | None = (
                {"ranges": [item.copy() for _, item in stack]} if stack else None
            )
            result.append((text, revision))

    append(element.text)
    for child in element:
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
                    raise NotSupportedError("Revision paraend must be an XML boolean")
                if begin:
                    raise NotSupportedError("Revision begin marker has paraend")
                if paraend in {"true", "1"}:
                    raise NotSupportedError("Paragraph-end revisions are unsupported")
            key = (kind, numeric_id, numeric_change_id)
            if begin:
                if any(active == key for active, _ in stack):
                    raise NotSupportedError("Duplicate active revision range")
                stack.append(
                    (
                        key,
                        {
                            "kind": kind,
                            "id": field_id,
                            "change_id": change_id,
                        },
                    )
                )
            elif not stack or stack[-1][0] != key:
                raise NotSupportedError("Mismatched or crossing revision range")
            else:
                stack.pop()
        elif name in _SEPARATORS:
            if len(child) or child.text:
                raise NotSupportedError("Inline separator has unexpected content")
            append(_SEPARATORS[name])
        else:
            raise NotSupportedError(f"Unsupported revision text child: {name}")
        append(child.tail)
    if stack:
        raise NotSupportedError("Revision range extends beyond a single t element")
    return result
