"""Explicit memo relationships; IDs never establish a link across source owners."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import deque
from collections.abc import Callable, Container
from typing import cast

from openhanji.parsers.hwpx_revision_metadata import revision_key


def resolve_threads(
    comments: list[dict[str, object]],
    relationships: list[dict[str, object]],
    checkpoint: Callable[[], None],
    max_depth: int,
    *,
    complete: bool = True,
) -> None:
    candidates: dict[int, list[dict[str, object]]] = {}
    edges: dict[int, list[dict[str, object]]] = {}
    for comment in comments:
        checkpoint()
        for field in (
            "parent_id",
            "relationship_source",
            "relationship_ref",
            "parent_source",
            "parent_ref",
        ):
            comment.pop(field, None)
        if not complete:
            comment["thread_status"] = "unavailable"
            continue
        key = revision_key(cast(str | None, comment.get("comment_id")))
        if key is not None:
            candidates.setdefault(key, []).append(comment)
    if not complete:
        return
    for relation in relationships:
        checkpoint()
        key = revision_key(cast(str | None, relation.get("id")))
        if key is not None:
            edges.setdefault(key, []).append(relation)

    statuses: dict[int, str] = {}
    parents: dict[int, int] = {}
    for key, records in candidates.items():
        checkpoint()
        links = edges.get(key, [])
        if len(records) != 1 or len(links) > 1:
            statuses[key] = "ambiguous"
        elif not links:
            statuses[key] = "root"
        else:
            parent = revision_key(cast(str | None, links[0].get("parent_id")))
            records[0]["parent_id"] = links[0].get("parent_id")
            records[0]["relationship_source"] = links[0]["source"]
            records[0]["relationship_ref"] = links[0]["source_ref"]
            if parent is None:
                statuses[key] = "invalid"
            elif parent not in candidates:
                statuses[key] = "missing"
            elif len(candidates[parent]) != 1:
                statuses[key] = "ambiguous"
            elif (records[0].get("source"), records[0].get("anchor_owner_ref")) != (
                candidates[parent][0].get("source"),
                candidates[parent][0].get("anchor_owner_ref"),
            ):
                statuses[key] = "cross_owner"
            else:
                parents[key] = parent

    children: dict[int, list[int]] = {}
    for child, parent in parents.items():
        checkpoint()
        children.setdefault(parent, []).append(child)
    pending = deque((key, status, 0) for key, status in statuses.items())
    while pending:
        checkpoint()
        key, status, depth = pending.popleft()
        for child in children.get(key, []):
            checkpoint()
            child_depth = depth + 1
            child_status = status
            if status in {"root", "resolved"}:
                child_status = "resolved" if child_depth <= max_depth else "depth_limit"
            statuses[child] = child_status
            pending.append((child, child_status, child_depth))
    for key in candidates:
        checkpoint()
        if key not in statuses:
            statuses[key] = "cyclic"

    for comment in comments:
        checkpoint()
        key = revision_key(cast(str | None, comment.get("comment_id")))
        status = statuses[key] if key is not None else "invalid"
        comment["thread_status"] = status
        if status == "resolved" and key is not None:
            parent_comment = candidates[parents[key]][0]
            comment["parent_source"] = parent_comment["source"]
            comment["parent_ref"] = parent_comment["source_ref"]


def _tag(element_tag: str) -> str:
    return element_tag.rsplit("}", 1)[-1]


def index_hwpx_comments(
    root: ET.Element,
    source: str,
    locations: dict[int, str],
    checkpoint: Callable[[], None],
    regions: Container[str],
) -> dict[int, dict[str, object]]:
    for element in root.iter():
        checkpoint()
        if _tag(element.tag) == "fieldBegin" and element.get("type") == "MEMO":
            break
    else:
        return {}
    starts: dict[tuple[int, int], list[tuple[int, ET.Element]]] = {}
    ends: dict[tuple[int, int], list[tuple[int, ET.Element]]] = {}
    memos: list[tuple[int, int, ET.Element]] = []
    pending = [(root, id(root))]
    position = 0
    while pending:
        element, owner = pending.pop()
        checkpoint()
        tag = _tag(element.tag)
        if tag in regions:
            owner = id(element)
        if tag == "fieldBegin":
            key = revision_key(element.get("id"))
            if key is not None:
                starts.setdefault((owner, key), []).append((position, element))
            if element.get("type") == "MEMO":
                memos.append((owner, position, element))
        elif tag == "fieldEnd":
            key = revision_key(element.get("beginIDRef"))
            if key is not None:
                ends.setdefault((owner, key), []).append((position, element))
        pending.extend((child, owner) for child in reversed(element))
        position += 1
    links: dict[int, dict[str, object]] = {}
    for owner, position, element in memos:
        checkpoint()
        key = revision_key(element.get("id"))
        begins = starts.get((owner, key), []) if key is not None else []
        targets = ends.get((owner, key), []) if key is not None else []
        link: dict[str, object] = {}
        link["anchor_owner_ref"] = locations[owner]
        if key is None:
            status = "invalid"
        elif len(begins) > 1 or len(targets) > 1:
            status = "ambiguous"
            link["anchor_begin_candidate_count"] = len(begins)
            link["anchor_end_candidate_count"] = len(targets)
        elif not targets:
            status = "missing"
        elif targets[0][0] < position:
            status = "conflicting"
        else:
            status = "resolved"
            link["anchor_end_ref"] = locations[id(targets[0][1])]
            link["anchor_end_source"] = source
        link["anchor_status"] = status
        link.update(
            comment_id=element.get("id"),
            source=source,
            source_ref=locations[id(element)],
            body_status="resolved"
            if sum(_tag(child.tag) == "subList" for child in element) == 1
            else "missing",
        )
        authors = [
            "".join(param.itertext())
            for container in element
            if _tag(container.tag) == "parameters"
            for param in container
            if param.get("name") == "Author"
        ]
        if len(authors) == 1:
            link["author"] = authors[0]
        links[id(element)] = link
    return links
