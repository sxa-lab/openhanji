"""Explicit readable projections of source chart caches."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import replace
from typing import cast

from openhanji.document import (
    Cell,
    Chart,
    Document,
    Drawing,
    ImageRef,
    Paragraph,
    Row,
    Run,
    Table,
)
from openhanji.exceptions import NotSupportedError
from openhanji.parsers.hwpx_charts import MAX_CHART_POINTS, ChartData, PointRole


def _cache_rows(
    data: ChartData, max_elements: int, checkpoint: Callable[[], None] | None
) -> Iterator[list[str]]:
    xy = any(item["x"] or item["y"] for item in data["series"])
    bubble = any(item["bubble"] for item in data["series"])
    roles: list[PointRole] = ["categories", "values"]
    labels = ["Series", "Category", "Value"]
    if xy:
        roles += ["x", "y"]
        labels += ["X", "Y"]
    if bubble:
        roles.append("bubble")
        labels.append("Bubble size")
    row_elements = 1 + 4 * len(labels)
    if 1 + row_elements > max_elements:
        raise NotSupportedError("Chart expansion element limit")
    yield labels
    row_count = 1
    for number, item in enumerate(data["series"], 1):
        if checkpoint is not None:
            checkpoint()
        indexes = set().union(*(item[role].keys() for role in roles))
        for index in sorted(indexes, key=int):
            if checkpoint is not None:
                checkpoint()
            if 1 + (row_count + 1) * row_elements > max_elements:
                raise NotSupportedError("Chart expansion element limit")
            if row_count >= MAX_CHART_POINTS:
                raise NotSupportedError("Chart data row limit (50000)")
            yield [
                item["name"] or f"Series {number}",
                *(item[role].get(index, "") for role in roles),
            ]
            row_count += 1


def chart_to_table(
    chart: Chart,
    *,
    max_elements: int = 1_000_000,
    checkpoint: Callable[[], None] | None = None,
) -> Table | None:
    if not chart.data.get("supported"):
        return None
    data = cast(ChartData, chart.data)
    rows: list[Row] = []
    for values in _cache_rows(data, max_elements, checkpoint):
        cells = [
            Cell(blocks=[Paragraph(text=text, runs=[Run(text)])], is_header=not rows)
            for text in values
        ]
        rows.append(Row(cells=cells))
    title = data["title"]
    return Table(
        rows=rows,
        index=chart.index,
        source_ref=chart.source_ref,
        caption=chart.caption or (f"Chart data: {title}" if title else "Chart data"),
        caption_blocks=chart.caption_blocks,
        header_rows=(0,),
        repeat_header=True,
        semantic=deepcopy(chart.data),
    )


def project_charts(doc: Document) -> Document:
    has_charts = False
    for visit in doc.walk():
        if isinstance(visit.node, Chart):
            has_charts = True
    if not has_charts:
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
                    if run.children and kind in {"footnote", "endnote"}:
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
