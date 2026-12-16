"""Readable projections of resolved source numbering annotations."""

from __future__ import annotations

from dataclasses import replace
from typing import Literal

from openhanji.document import (
    Chart,
    Document,
    Drawing,
    ImageRef,
    Paragraph,
    ParagraphStyle,
    Run,
    Section,
    Table,
)

NumberingMode = Literal["generic", "source"]
Block = Paragraph | Table | ImageRef | Drawing | Chart


def _deleted_item_numbering(
    doc: Document, view: str
) -> tuple[Document, dict[str, str]] | None:
    if view not in {"final", "original"} or len(doc.sections) != 1:
        return None
    source = doc.sections[0]
    paragraphs = [p for p in source.blocks if isinstance(p, Paragraph)]
    if (
        source.headers
        or source.footers
        or len(paragraphs) != len(source.blocks)
        or not paragraphs
        or any(not p.text or p.style != ParagraphStyle.LIST_ORDERED for p in paragraphs)
        or any(r.children for p in paragraphs for r in p.runs)
    ):
        return None
    numbering = [a for a in source.annotations if a.get("type") == "numbering"]
    references = [a.get("source_ref") for a in numbering]
    starts = [a.get("revision_counter_start") for a in numbering]
    if (
        len(numbering) != len(paragraphs)
        or any(not isinstance(reference, str) for reference in references)
        or len(set(references)) != len(paragraphs)
        or set(references) != {p.source_ref for p in paragraphs}
        or any(not isinstance(a.get("definition_id"), str) for a in numbering)
        or len({a.get("definition_id") for a in numbering}) != 1
        or any(a.get("status") != "revision_context" for a in numbering)
        or any(a.get("kind") != "NUMBER" or a.get("level") != "0" for a in numbering)
        or not isinstance(starts[0], int)
        or starts[0] <= 0
        or any(start != starts[0] for start in starts)
    ):
        return None
    changed = [p for p in paragraphs if any(r.revision for r in p.runs)]
    if len(changed) != 1:
        return None
    identifiers: set[str] = set()
    has_terminator = False
    for run in changed[0].runs:
        ranges = (run.revision or {}).get("ranges")
        if not isinstance(ranges, list) or len(ranges) != 1:
            return None
        span = ranges[0]
        if not isinstance(span, dict) or span.get("kind") != "delete":
            return None
        identifiers.add(str(span.get("change_id")))
        has_terminator |= (run.semantic or {}).get("type") == "paragraph_end"
    if len(identifiers) != 1 or not has_terminator:
        return None
    markers = [a for a in source.annotations if a.get("type") == "revision"]
    if len(markers) == 1 and markers[0].get("element_type") == "native_range_record":
        ranges = markers[0].get("ranges")
        if (
            not isinstance(ranges, list)
            or len(ranges) != 1
            or not isinstance(ranges[0], dict)
            or ranges[0].get("kind_raw") != 17
            or str(ranges[0].get("change_id")) not in identifiers
        ):
            return None
    elif len(markers) == 2 and {a.get("element_type") for a in markers} == {
        "deleteBegin",
        "deleteEnd",
    }:
        for marker in markers:
            attributes = marker.get("attributes")
            if (
                marker.get("change_status") != "resolved"
                or not isinstance(attributes, dict)
                or str(attributes.get("TcId")) not in identifiers
                or (
                    marker.get("element_type") == "deleteEnd"
                    and attributes.get("paraend") not in {"1", "true"}
                )
            ):
                return None
    else:
        return None
    projected = doc._revision_projection(view)
    remaining = projected.paragraphs
    if len(remaining) != len(paragraphs) - (view == "final") or any(
        not p.text or not p.source_ref for p in remaining
    ):
        return None
    return projected, {
        p.source_ref: f"{starts[0] + index}."
        for index, p in enumerate(remaining)
        if p.source_ref is not None
    }


def _added_item_numbering(
    doc: Document, view: str
) -> tuple[Document, dict[str, str]] | None:
    if view not in {"final", "original"} or len(doc.sections) != 1:
        return None
    source = doc.sections[0]
    paragraphs = [p for p in source.blocks if isinstance(p, Paragraph)]
    if (
        source.headers
        or source.footers
        or not paragraphs
        or len(paragraphs) != len(source.blocks)
        or any(r.revision or r.children for p in paragraphs for r in p.runs)
    ):
        return None
    formats = [
        a for a in source.annotations if isinstance(a.get("formatting_revision"), dict)
    ]
    numbering = [a for a in source.annotations if a.get("type") == "numbering"]
    if len(formats) != 1 or len(numbering) != 1:
        return None
    annotation, counter = formats[0], numbering[0]
    snapshot = annotation["formatting_revision"]
    assert isinstance(snapshot, dict)
    original = snapshot.get("original")
    reference = annotation.get("source_ref")
    changed = [p for p in paragraphs if p.source_ref == reference]
    if (
        snapshot.get("kind") != "paragraph"
        or not isinstance(original, dict)
        or original.get("style") != ParagraphStyle.BODY
        or original.get("level") != 0
        or len(changed) != 1
        or changed[0].style != ParagraphStyle.LIST_ORDERED
        or changed[0].level != 0
        or any(
            p.style != ParagraphStyle.BODY for p in paragraphs if p is not changed[0]
        )
        or counter.get("source_ref") != reference
        or counter.get("source") != source.source_path
        or counter.get("shape_id")
        != (changed[0].formatting or {}).get("paragraph_shape_id")
        or counter.get("kind") != "NUMBER"
        or counter.get("level") != "0"
        or counter.get("status") not in {"resolved", "revision_context"}
        or not isinstance(reference, str)
    ):
        return None
    if counter.get("status") == "resolved":
        label = counter.get("label")
        if not isinstance(label, str) or not label:
            return None
    else:
        start = counter.get("revision_counter_start")
        if not isinstance(start, int) or start <= 0:
            return None
        label = f"{start}."
    markers = [
        a
        for a in source.annotations
        if a.get("type") in {"revision", "revision_metadata"}
    ]
    native = [a for a in markers if a.get("element_type") == "native_range_record"]
    if native:
        if len(native) != 1 or len(markers) != 2:
            return None
        ranges = native[0].get("ranges")
        if (
            not isinstance(ranges, list)
            or len(ranges) != 1
            or not isinstance(ranges[0], dict)
            or ranges[0].get("kind_raw") != 19
            or ranges[0].get("change_id") != snapshot.get("change_id")
        ):
            return None
    else:
        if any(
            a.get("element_type") not in {"trackChange", "trackChangeAuthor", "p"}
            for a in markers
        ):
            return None
        changes = [a for a in markers if a.get("element_type") == "trackChange"]
        owners = [a for a in markers if a.get("element_type") == "p"]
        if (
            len(changes) != 1
            or len(owners) != 1
            or owners[0].get("source_ref") != reference
        ):
            return None
        attributes = changes[0].get("attributes")
        if (
            not isinstance(attributes, dict)
            or attributes.get("type") != "ParaShape"
            or changes[0].get("source_ref") != snapshot.get("change_ref")
        ):
            return None
    return doc._revision_projection(view), {reference: label} if view == "final" else {}


def _formatting_history_preserves_numbering(doc: Document) -> bool:
    snapshots: set[tuple[str, str, str]] = set()
    for visit in doc.walk():
        if not isinstance(visit.node, Paragraph):
            continue
        for run in visit.node.runs:
            if not run.revision:
                continue
            snapshot = run.revision.get("formatting")
            if (
                run.revision.get("ranges") != []
                or not isinstance(snapshot, dict)
                or snapshot.get("kind") != "character"
            ):
                return False
            source, reference = snapshot.get("source"), snapshot.get("change_ref")
            if not isinstance(source, str) or not isinstance(reference, str):
                return False
            snapshots.add(("character", source, reference))
    markers: set[tuple[str, str, str]] = set()
    definitions: set[tuple[str, str, str]] = set()
    native_definitions: dict[str, tuple[str, str, str]] = {}
    native_markers: set[tuple[str, str]] = set()
    for section in doc.sections:
        for annotation in section.annotations:
            kind = annotation.get("type")
            if kind == "native_record" and annotation.get("record_tag") == 96:
                metadata = annotation.get("revision_metadata")
                identifier = annotation.get("revision_id")
                source = annotation.get("source")
                reference = annotation.get("source_ref")
                if (
                    not isinstance(metadata, dict)
                    or metadata.get("kind_raw") not in {18, 19}
                    or metadata.get("formatting_status") != "resolved"
                    or not isinstance(identifier, str)
                    or identifier in native_definitions
                    or not isinstance(source, str)
                    or not isinstance(reference, str)
                ):
                    return False
                value = (
                    "character" if metadata["kind_raw"] == 18 else "paragraph",
                    source,
                    reference,
                )
                native_definitions[identifier] = value
                definitions.add(value)
                continue
            if kind not in {"revision", "revision_metadata"}:
                continue
            element = annotation.get("element_type")
            if kind == "revision_metadata" and element == "trackChangeAuthor":
                continue
            if kind == "revision_metadata" and element == "trackChange":
                attributes = annotation.get("attributes")
                if (
                    not isinstance(attributes, dict)
                    or attributes.get("type") not in {"CharShape", "ParaShape"}
                    or annotation.get("formatting_status") != "resolved"
                ):
                    return False
                source = annotation.get("source")
                reference = annotation.get("source_ref")
                if not isinstance(source, str) or not isinstance(reference, str):
                    return False
                definitions.add(
                    (
                        "character"
                        if attributes["type"] == "CharShape"
                        else "paragraph",
                        source,
                        reference,
                    )
                )
            elif kind == "revision" and element == "native_range_record":
                ranges = annotation.get("ranges")
                if not isinstance(ranges, list) or not ranges:
                    return False
                for item in ranges:
                    if not isinstance(item, dict) or item.get("kind_raw") not in {
                        18,
                        19,
                    }:
                        return False
                    identifier = item.get("change_id")
                    if not isinstance(identifier, str):
                        return False
                    native_markers.add(
                        (
                            identifier,
                            "character" if item["kind_raw"] == 18 else "paragraph",
                        )
                    )
            elif kind == "revision" and element in {"p", "formatting_snapshot"}:
                snapshot = annotation.get("formatting_revision")
                if (
                    not isinstance(snapshot, dict)
                    or snapshot.get("kind") != "paragraph"
                    or not isinstance(snapshot.get("original"), dict)
                    or set(snapshot["original"]) != {"align"}
                    or (
                        element == "p" and annotation.get("change_status") != "resolved"
                    )
                ):
                    return False
                source, reference = snapshot.get("source"), snapshot.get("change_ref")
                if not isinstance(source, str) or not isinstance(reference, str):
                    return False
                snapshots.add(("paragraph", source, reference))
                if element == "p":
                    markers.add(("paragraph", source, reference))
            elif kind == "revision" and element == "run":
                attributes = annotation.get("attributes")
                if annotation.get("change_status") != "resolved" or not isinstance(
                    attributes, dict
                ):
                    return False
                paragraph_change = attributes.get("paraTcId", "0")
                if (
                    not isinstance(paragraph_change, str)
                    or not paragraph_change.strip()
                    or paragraph_change.strip().strip("0")
                ):
                    return False
                source = annotation.get("change_source")
                reference = annotation.get("change_ref")
                if not isinstance(source, str) or not isinstance(reference, str):
                    return False
                markers.add(("character", source, reference))
            else:
                return False
    for identifier, kind in native_markers:
        if (
            identifier not in native_definitions
            or native_definitions[identifier][0] != kind
        ):
            return False
        markers.add(native_definitions[identifier])
    return bool(snapshots) and snapshots == markers and snapshots <= definitions


def project_numbering(
    doc: Document, mode: NumberingMode, *, revision_view: str = "final"
) -> Document:
    if mode not in {"generic", "source"}:
        raise ValueError("numbering must be generic or source")
    if mode == "generic":
        return doc
    history = False
    for visit in doc.walk():
        if isinstance(visit.node, Paragraph) and any(
            r.revision for r in visit.node.runs
        ):
            history = True
    if any(
        a.get("type") in {"revision", "revision_metadata"}
        for section in doc.sections
        for a in section.annotations
    ):
        history = True
    if history and _formatting_history_preserves_numbering(doc):
        history = False
    revision_labels: dict[str, str] = {}
    if history:
        projected = _deleted_item_numbering(doc, revision_view)
        if projected is None:
            projected = _added_item_numbering(doc, revision_view)
        if projected is not None:
            doc, revision_labels = projected

    def section(source: Section) -> Section:
        labels: dict[str, str | None] = dict(revision_labels)
        for annotation in source.annotations:
            reference, label = annotation.get("source_ref"), annotation.get("label")
            if (
                not history
                and annotation.get("type") == "numbering"
                and annotation.get("status") == "resolved"
                and annotation.get("source") == source.source_path
                and isinstance(reference, str)
                and isinstance(label, str)
                and label
            ):
                labels[reference] = None if reference in labels else label
        used: set[str] = set()

        def blocks(items: list[Block]) -> list[Block]:
            result: list[Block] = []
            for node in items:
                if isinstance(node, Paragraph):
                    runs = [
                        replace(run, children=blocks(run.children)) for run in node.runs
                    ]
                    reference = node.source_ref or ""
                    label = labels.get(reference) if reference not in used else None
                    style = (
                        ParagraphStyle.BODY
                        if node.style == ParagraphStyle.LIST_ORDERED
                        else node.style
                    )
                    text = node.text
                    if label is not None:
                        used.add(reference)
                        prefix = label + (" " if text else "")
                        if not runs and text:
                            runs = [Run(text)]
                        runs.insert(0, Run(prefix))
                        text = prefix + text
                    result.append(replace(node, text=text, runs=runs, style=style))
                elif isinstance(node, Table):
                    result.append(
                        replace(
                            node,
                            caption_blocks=blocks(node.caption_blocks),
                            rows=[
                                replace(
                                    row,
                                    cells=[
                                        replace(cell, blocks=blocks(cell.blocks))
                                        for cell in row.cells
                                    ],
                                )
                                for row in node.rows
                            ],
                        )
                    )
                elif isinstance(node, Drawing):
                    result.append(
                        replace(
                            node,
                            children=blocks(node.children),
                            caption_blocks=blocks(node.caption_blocks),
                        )
                    )
                else:
                    result.append(
                        replace(node, caption_blocks=blocks(node.caption_blocks))
                    )
            return result

        return replace(
            source,
            blocks=blocks(source.blocks),
            headers=blocks(source.headers),
            footers=blocks(source.footers),
        )

    return Document(
        metadata=doc.metadata,
        report=doc.report,
        sections=[section(s) for s in doc.sections],
    )
