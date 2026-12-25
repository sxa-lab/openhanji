"""Readable export projections of source charts and owned notes."""

from __future__ import annotations

from dataclasses import replace

from openhanji.converters.charts import chart_to_table
from openhanji.document import (
    Chart,
    Document,
    Drawing,
    ImageRef,
    Paragraph,
    Run,
    Table,
    _blocks_to_plain_text,
)


def _is_floating(item: Paragraph | Table | ImageRef | Drawing | Chart) -> bool:
    if not isinstance(item, (ImageRef, Drawing)):
        return False
    anchor = item.geometry.get("anchor")
    return isinstance(anchor, dict) and anchor.get("inline") is False


def _anchored_to(
    item: Paragraph | Table | ImageRef | Drawing | Chart, source_ref: str
) -> bool:
    if not isinstance(item, (ImageRef, Drawing)):
        return False
    anchor = item.geometry.get("anchor")
    if isinstance(anchor, dict) and "paragraph_source_ref" in anchor:
        owner = anchor["paragraph_source_ref"]
        return isinstance(owner, str) and owner == source_ref
    return bool(item.source_ref and item.source_ref.startswith(source_ref + "/"))


def _paragraph_flow(
    items: list[Paragraph | Table | ImageRef | Drawing | Chart],
) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
    """Rejoin source paragraph fragments around explicitly floating objects."""
    result: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
    changed = False
    index = 0
    while index < len(items):
        first = items[index]
        leading: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
        first_index = index
        if _is_floating(first):
            cursor = index
            while cursor < len(items) and _is_floating(items[cursor]):
                leading.append(items[cursor])
                cursor += 1
            candidate = items[cursor] if cursor < len(items) else None
            if (
                isinstance(candidate, Paragraph)
                and candidate.source_ref
                and all(_anchored_to(obj, candidate.source_ref) for obj in leading)
            ):
                first = candidate
                first_index = cursor
            else:
                result.extend(leading)
                index = cursor
                continue
        if not isinstance(first, Paragraph) or first.source_ref is None:
            result.append(first)
            index += 1
            continue
        paragraphs = [first]
        deferred = leading
        pending: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
        end = cursor = first_index + 1
        while cursor < len(items):
            candidate = items[cursor]
            if _is_floating(candidate):
                pending.append(candidate)
            elif (
                pending
                and isinstance(candidate, Paragraph)
                and candidate.source_ref == first.source_ref
                and all(_anchored_to(obj, first.source_ref) for obj in pending)
                and (
                    candidate.style,
                    candidate.level,
                    candidate.align,
                    candidate.style_name,
                    candidate.formatting,
                )
                == (
                    first.style,
                    first.level,
                    first.align,
                    first.style_name,
                    first.formatting,
                )
            ):
                paragraphs.append(candidate)
                deferred.extend(pending)
                pending.clear()
                end = cursor + 1
            else:
                break
            cursor += 1
        if len(paragraphs) > 1 or leading:
            changed = True
            runs = [
                run
                for paragraph in paragraphs
                for run in (paragraph.runs or [Run(paragraph.text)])
            ]
            result.append(replace(first, text="".join(r.text for r in runs), runs=runs))
            result.extend(deferred)
            index = end
        else:
            result.append(first)
            index += 1
    return result if changed else items


def project_readable(doc: Document) -> Document:
    needs_projection = False
    for visit in doc.walk():
        if isinstance(visit.node, Chart):
            needs_projection = True
        if _is_floating(visit.node):
            needs_projection = True
        if isinstance(visit.node, Paragraph) and any(
            not run.text and (run.semantic or {}).get("type") in {"footnote", "endnote"}
            for run in visit.node.runs
        ):
            needs_projection = True
    if not needs_projection:
        return doc

    changed = False

    def blocks(
        items: list[Paragraph | Table | ImageRef | Drawing | Chart],
    ) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
        nonlocal changed
        result: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
        flowing = _paragraph_flow(items)
        if flowing is not items:
            changed = True
        for item in flowing:
            if isinstance(item, Chart):
                changed = True
                table = chart_to_table(item)
                if table is not None:
                    result.extend(blocks([table]))
                elif item.caption_blocks:
                    result.extend(blocks(item.caption_blocks))
                elif item.caption:
                    result.append(
                        Paragraph(
                            text=item.caption,
                            runs=[Run(item.caption)],
                            index=item.index,
                            source_ref=item.source_ref,
                        )
                    )
            elif isinstance(item, Paragraph):
                runs = []
                for run in item.runs:
                    children = blocks(run.children)
                    text = run.text
                    kind = (run.semantic or {}).get("type")
                    if kind in {"footnote", "endnote"}:
                        content = Document(body=children).to_text(revision_view="all")
                        text = f"[{kind}: {content}]"
                        if text != run.text:
                            changed = True
                    runs.append(replace(run, text=text, children=children))
                result.append(
                    replace(
                        item,
                        text="".join(r.text for r in runs) if runs else item.text,
                        runs=runs,
                    )
                )
            elif isinstance(item, Table):
                captions = blocks(item._readable_caption_blocks())
                caption = item.caption
                if captions:
                    caption = _blocks_to_plain_text(captions).strip() or None
                result.append(
                    replace(
                        item,
                        caption_blocks=captions,
                        caption=caption,
                        rows=[
                            replace(
                                row,
                                cells=[
                                    replace(cell, blocks=blocks(cell.blocks))
                                    for cell in row.cells
                                ],
                            )
                            for row in item.rows
                        ],
                    )
                )
            elif isinstance(item, Drawing):
                result.append(
                    replace(
                        item,
                        children=blocks(item.children),
                        caption_blocks=blocks(item.caption_blocks),
                    )
                )
            else:
                result.append(replace(item, caption_blocks=blocks(item.caption_blocks)))
        return result

    projected = Document(
        metadata=doc.metadata,
        report=doc.report,
        sections=[
            replace(
                section,
                blocks=blocks(section.blocks),
                headers=blocks(section.headers),
                footers=blocks(section.footers),
            )
            for section in doc.sections
        ],
    )
    return projected if changed else doc
