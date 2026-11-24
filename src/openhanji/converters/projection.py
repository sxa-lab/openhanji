"""Readable export projections of source charts and owned notes."""

from __future__ import annotations

from dataclasses import replace

from openhanji.converters.charts import chart_to_table
from openhanji.document import Chart, Document, Drawing, ImageRef, Paragraph, Run, Table


def project_readable(doc: Document) -> Document:
    needs_projection = False
    for visit in doc.walk():
        if isinstance(visit.node, Chart):
            needs_projection = True
        if isinstance(visit.node, Paragraph) and any(
            not run.text and (run.semantic or {}).get("type") in {"footnote", "endnote"}
            for run in visit.node.runs
        ):
            needs_projection = True
    if not needs_projection:
        return doc

    def blocks(
        items: list[Paragraph | Table | ImageRef | Drawing | Chart],
    ) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
        result: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
        for item in items:
            if isinstance(item, Chart):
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
                    runs.append(replace(run, text=text, children=children))
                result.append(
                    replace(
                        item,
                        text="".join(r.text for r in runs) if runs else item.text,
                        runs=runs,
                    )
                )
            elif isinstance(item, Table):
                result.append(
                    replace(
                        item,
                        caption_blocks=blocks(item.caption_blocks),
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

    return Document(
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
