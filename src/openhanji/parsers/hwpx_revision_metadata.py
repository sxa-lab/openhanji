"""Source references for HWPX header changes and their authors."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field

from openhanji.exceptions import NotSupportedError


def revision_key(value: str | None) -> int | None:
    if value is None or not value.isascii() or not value.isdecimal():
        return None
    normalized = value.lstrip("0") or "0"
    if len(normalized) > 10 or int(normalized) > 0xFFFFFFFF:
        return None
    return int(normalized)


def _link(
    annotation: dict[str, object],
    prefix: str,
    value: str | None,
    records: dict[int, list[dict[str, object]]],
) -> bool:
    key = revision_key(value)
    candidates = records.get(key, []) if key is not None else []
    if key is None:
        status = "invalid"
    elif not candidates:
        status = "missing"
    elif len(candidates) == 1:
        status = "resolved"
    else:
        status = "ambiguous"
    annotation[f"{prefix}_status"] = status
    if len(candidates) == 1:
        annotation[f"{prefix}_ref"] = candidates[0]["source_ref"]
        annotation[f"{prefix}_source"] = candidates[0]["source"]
    elif candidates:
        annotation[f"{prefix}_candidate_count"] = len(candidates)
    return status == "resolved"


@dataclass
class RevisionMetadata:
    annotations: list[dict[str, object]] = field(default_factory=list)
    changes: dict[int, list[dict[str, object]]] = field(default_factory=dict)
    authors: dict[int, list[dict[str, object]]] = field(default_factory=dict)
    has_changes: bool = False

    @classmethod
    def from_header(
        cls,
        root: ET.Element,
        source: str,
        checkpoint: Callable[[], None],
        *,
        max_metadata_bytes: int | None = None,
    ) -> RevisionMetadata:
        result = cls()
        metadata_bytes = 0
        shapes: dict[str, dict[int, list[tuple[ET.Element, str]]]] = {
            "charPr": {},
            "paraPr": {},
        }

        def retain(element: ET.Element, location: str, kind: str) -> dict[str, object]:
            nonlocal metadata_bytes
            source_element = deepcopy(element)
            source_element.tail = None
            annotation: dict[str, object] = {
                "type": kind,
                "element_type": element.tag.rsplit("}", 1)[-1],
                "attributes": dict(element.attrib),
                "xml": ET.canonicalize(ET.tostring(source_element, encoding="unicode")),
                "source": source,
                "source_ref": location,
            }
            metadata_bytes += len(json.dumps(annotation).encode("utf-8"))
            if max_metadata_bytes is not None and metadata_bytes > max_metadata_bytes:
                raise NotSupportedError("Revision header metadata byte limit")
            result.annotations.append(annotation)
            return annotation

        def visit(element: ET.Element, location: str) -> None:
            checkpoint()
            tag = element.tag.rsplit("}", 1)[-1]
            if tag in shapes:
                key = revision_key(element.get("id"))
                if key is not None:
                    shapes[tag].setdefault(key, []).append((element, location))
            if tag in {"trackChange", "trackChangeAuthor"}:
                if tag == "trackChange":
                    result.has_changes = True
                annotation = retain(element, location, "revision_metadata")
                key = revision_key(element.get("id"))
                if key is not None:
                    target = result.changes if tag == "trackChange" else result.authors
                    target.setdefault(key, []).append(annotation)
            for index, child in enumerate(element):
                visit(child, f"{location}/{child.tag.rsplit('}', 1)[-1]}[{index}]")

        visit(root, f"/{root.tag.rsplit('}', 1)[-1]}")
        retained_shapes: dict[str, dict[int, list[dict[str, object]]]] = {
            "charPr": {},
            "paraPr": {},
        }
        for annotation in tuple(result.annotations):
            checkpoint()
            if annotation["element_type"] == "trackChange":
                attributes = annotation["attributes"]
                assert isinstance(attributes, dict)
                _link(annotation, "author", attributes.get("authorID"), result.authors)
                shape = {
                    "CharShape": ("charPr", "charshapeID"),
                    "ParaShape": ("paraPr", "parashapeID"),
                }.get(attributes.get("type", ""))
                if shape is not None:
                    tag, attribute = shape
                    value = attributes.get(attribute)
                    key = revision_key(value)
                    records = retained_shapes[tag]
                    if key is not None and key not in records:
                        records[key] = []
                        for element, location in shapes[tag].get(key, []):
                            checkpoint()
                            records[key].append(
                                retain(element, location, "revision_formatting")
                            )
                    _link(annotation, "formatting", value, records)
        return result

    def supports_text_change(self, value: str | None, expected: str) -> bool:
        if not self.has_changes:
            return True
        key = revision_key(value)
        records = self.changes.get(key, []) if key is not None else []
        if len(records) != 1:
            return False
        attributes = records[0]["attributes"]
        assert isinstance(attributes, dict)
        return attributes.get("type") == expected

    def validate_text_references(
        self, elements: list[ET.Element | None], checkpoint: Callable[[], None]
    ) -> None:
        if not self.has_changes:
            return
        for element in elements:
            if element is None:
                continue
            for child in element:
                checkpoint()
                tag = child.tag.rsplit("}", 1)[-1]
                if tag not in {"insertBegin", "insertEnd", "deleteBegin", "deleteEnd"}:
                    continue
                expected = "Insert" if tag.startswith("insert") else "Delete"
                if not self.supports_text_change(child.get("TcId"), expected):
                    raise NotSupportedError("Unresolved revision change metadata")

    def link_change(
        self,
        annotation: dict[str, object],
        value: str | None,
        expected: str | None = None,
    ) -> bool:
        resolved = _link(annotation, "change", value, self.changes)
        if resolved and expected and not self.supports_text_change(value, expected):
            annotation["change_status"] = "conflicting"
            return False
        return resolved
