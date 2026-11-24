"""Optional projections of verified source numbering, without counter inference."""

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


def project_numbering(doc: Document, mode: NumberingMode) -> Document:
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

    def section(source: Section) -> Section:
        labels: dict[str, str | None] = {}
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
