"""Source-order numbering annotations; independent of rendered revision views."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from openhanji.parsers.hwpx_revision_metadata import revision_key
from openhanji.parsers.numbering import NumberingCounters, NumberingLevel

NOTE_CONTAINERS = frozenset({"footNote", "endNote"})
DRAWING_CONTAINERS = frozenset({"rect", "ellipse", "arc", "polygon"})
NUMBERING_CONTAINERS = (
    frozenset({"sec", "p", "run", "ctrl", "tbl", "tr", "tc", "subList", "drawText"})
    | NOTE_CONTAINERS
    | DRAWING_CONTAINERS
)


def numbering_scope(
    kind: str, owned: bool, owner: str | None, location: str
) -> tuple[bool, str | None]:
    if owned and kind in NOTE_CONTAINERS:
        owner = "note:" + location
    elif owned and kind in DRAWING_CONTAINERS:
        owner = "drawing:" + location
    elif kind == "drawText":
        owned = owned and owner is not None and owner.startswith("drawing:")
    elif kind not in NUMBERING_CONTAINERS:
        owned = False
    return owned, owner


def numbering_child_owned(kind: str, child: str, owned: bool) -> bool:
    if kind in DRAWING_CONTAINERS:
        return owned and child == "drawText"
    if kind == "drawText":
        return owned and child == "subList"
    return owned and (child != "subList" or kind in {"tc", "footNote", "endNote"})


def reference_key(value: str | None) -> str:
    key = revision_key(value)
    return str(key) if key is not None else ""


def tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def paragraph_heading(element: ET.Element) -> ET.Element | None:
    """Select direct headings or the HWPML 2016 heading branch."""
    headings = []
    namespace = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    for child in element:
        if tag(child) == "heading":
            headings.append(child)
        elif child.tag == "{" + namespace + "}switch":
            cases = [
                case
                for case in child
                if case.tag == "{" + namespace + "}case"
                and case.get("{" + namespace + "}required-namespace")
                == "http://www.hancom.co.kr/hwpml/2016/paragraph"
            ]
            if len(cases) != 1:
                continue
            headings.extend(item for item in cases[0] if tag(item) == "heading")
    return headings[0] if len(headings) == 1 else None


@dataclass
class NumberingIndex:
    definitions: dict[str, ET.Element | None] = field(default_factory=dict)
    shapes: dict[str, ET.Element | None] = field(default_factory=dict)

    @classmethod
    def from_header(
        cls, root: ET.Element, checkpoint: Callable[[], None]
    ) -> NumberingIndex:
        result = cls()
        for element in root.iter():
            checkpoint()
            kind = tag(element)
            if kind not in {"numbering", "paraPr"}:
                continue
            key = reference_key(element.get("id"))
            if not key:
                continue
            target = result.definitions if kind == "numbering" else result.shapes
            value: ET.Element | None = element
            if kind == "paraPr":
                value = paragraph_heading(element)
                if value is None and not any(
                    tag(c) in {"heading", "switch"} for c in element
                ):
                    value = ET.Element("heading", {"type": "NONE"})
            target[key] = None if key in target else value
        return result


class NumberingState(NumberingCounters):
    def __init__(
        self,
        index: NumberingIndex,
        checkpoint: Callable[[], None] = lambda: None,
        max_text_units: int = 1_000_000,
    ) -> None:
        super().__init__(checkpoint, max_text_units)
        self.index = index
        self.outline_id: str | None = None
        self.revision_context = False
        self.ambiguous_context = False
        self.reference_owners: dict[str, set[str]] = {}

    def section(
        self,
        root: ET.Element,
        source: str,
        locations: dict[int, str],
        checkpoint: Callable[[], None],
        *,
        context_complete: bool = True,
        reserve: Callable[[dict[str, object]], None] | None = None,
        paragraphs: Sequence[tuple[ET.Element, bool]] | None = None,
        outline_ids: list[str | None] | None = None,
        has_revisions: bool = False,
        paragraph_owners: Mapping[int, str | None] | None = None,
    ) -> list[dict[str, object]]:
        if not self.index.shapes:
            return []
        if paragraphs is None or paragraph_owners is None:
            collected = []
            collected_owners: dict[int, str | None] = {}
            outlines = []
            pending: list[tuple[ET.Element, bool, str | None]] = [(root, True, "body")]
            while pending:
                checkpoint()
                element, owned, owner = pending.pop()
                kind = tag(element)
                owned, owner = numbering_scope(
                    kind, owned, owner, locations.get(id(element), str(id(element)))
                )
                if kind == "p":
                    collected.append((element, owned))
                    collected_owners[id(element)] = owner if owned else None
                elif kind == "secPr":
                    outlines.append(element.get("outlineShapeIDRef"))
                elif kind in {"insertBegin", "deleteBegin", "insertEnd", "deleteEnd"}:
                    self.revision_context = True
                pending.extend(
                    (
                        child,
                        numbering_child_owned(kind, tag(child), owned),
                        owner,
                    )
                    for child in reversed(element)
                )
            if paragraphs is None:
                paragraphs = collected
                outline_ids = outlines
            if paragraph_owners is None:
                paragraph_owners = collected_owners
        isolated_paragraphs: set[int] = set()
        for element, _ in paragraphs:
            checkpoint()
            owner = paragraph_owners.get(id(element))
            if owner is not None and owner.startswith(("note:", "drawing:")):
                isolated_paragraphs.add(id(element))
                kind, reference = owner.split(":", 1)
                owner = kind + ":" + source + reference
            elif owner is None:
                owner = "other:" + source + locations.get(id(element), str(id(element)))
            shape = self.index.shapes.get(
                reference_key(element.get("paraPrIDRef", element.get("paraPrIdRef")))
            )
            if shape is not None and shape.get("type") == "NUMBER":
                definition_ref = reference_key(shape.get("idRef"))
                if definition_ref and definition_ref != "0":
                    owners = self.reference_owners.setdefault(definition_ref, set())
                    owners.add(owner)
                    if len(owners) > 1 and any(
                        value.startswith(("note:", "drawing:")) for value in owners
                    ):
                        self.uncertain.add("number:" + definition_ref)
        self.revision_context |= has_revisions
        outline_ids = outline_ids or []
        outline_id = (
            reference_key(outline_ids[0]) or None if len(outline_ids) == 1 else None
        )
        if outline_id != self.outline_id:
            definition = self.index.definitions.get(outline_id or "")
            if definition is not None:
                start = revision_key(definition.get("start", "0"))
                if start is not None and start > 0:
                    self.outline = [None] * 10
            self.outline_id = outline_id
        result: list[dict[str, object]] = []
        for element, owned in paragraphs:
            checkpoint()
            shape_id = element.get("paraPrIDRef", element.get("paraPrIdRef", ""))
            shape = self.index.shapes.get(reference_key(shape_id))
            if shape is None and shape_id:
                self.ambiguous_context = True
                unresolved: dict[str, object] = {
                    "type": "numbering",
                    "source": source,
                    "source_ref": locations.get(id(element), ""),
                    "shape_id": shape_id,
                    "status": "unresolved_shape",
                    "label_basis": "source",
                }
                if reserve is not None:
                    reserve(unresolved)
                result.append(unresolved)
            if shape is not None:
                if shape.get("type") in {"OUTLINE", "NUMBER"}:
                    heading = shape
                    is_outline = heading.get("type") == "OUTLINE"
                    ref = outline_id if is_outline else heading.get("idRef")
                    key = "outline" if is_outline else "number:" + reference_key(ref)
                    item: dict[str, object] = {
                        "type": "numbering",
                        "source": source,
                        "source_ref": locations.get(id(element), ""),
                        "label_basis": "source",
                        "kind": heading.get("type", ""),
                        "definition_id": ref or "",
                        "shape_id": shape_id,
                        "level": heading.get("level", "0"),
                    }
                    definition = self.index.definitions.get(reference_key(ref))
                    isolated = id(element) in isolated_paragraphs
                    if isolated:
                        owned = not is_outline and (
                            len(self.reference_owners.get(reference_key(ref), set()))
                            == 1
                        )
                    if not owned:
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
                            and heading.get("level", "0") == "0"
                            and definition is not None
                            and len(definition) <= 10
                            and revision_key(definition.get("start", "0")) is not None
                        ):
                            heads = [
                                head
                                for head in definition
                                if tag(head) == "paraHead" and head.get("level") == "1"
                            ]
                            if len(heads) == 1:
                                head = heads[0]
                                start = revision_key(
                                    head.get("start", definition.get("start", "1"))
                                )
                                if (
                                    head.text == "^1."
                                    and head.get("numFormat", "DIGIT") == "DIGIT"
                                    and start is not None
                                    and start > 0
                                ):
                                    item["revision_counter_start"] = start
                    elif definition is None:
                        status = "unresolved_definition"
                        self.uncertain.add(key)
                    else:
                        status = self._advance(
                            item, definition, heading, key, is_outline
                        )
                    item["status"] = status
                    if reserve is not None:
                        reserve(item)
                    result.append(item)
        return result

    def _advance(
        self,
        item: dict[str, object],
        definition: ET.Element,
        heading: ET.Element,
        key: str,
        is_outline: bool,
    ) -> str:
        if len(definition) > 10 or revision_key(definition.get("start", "0")) is None:
            self.uncertain.add(key)
            return "invalid_definition"
        level = revision_key(heading.get("level", "0"))
        heads: dict[int, ET.Element | None] = {}
        for level_head in definition:
            if tag(level_head) != "paraHead":
                continue
            number = revision_key(level_head.get("level"))
            if number is None or not 1 <= number <= 10:
                self.uncertain.add(key)
                return "invalid_definition"
            heads[number - 1] = None if number - 1 in heads else level_head
        levels = {
            i: NumberingLevel(
                head.text or "",
                head.get("numFormat", "DIGIT"),
                revision_key(head.get("start", definition.get("start", "1"))),
            )
            if head is not None
            else None
            for i, head in heads.items()
        }
        return self.advance(item, levels, level, key, is_outline)
