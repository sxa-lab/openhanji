"""Explicit readable projections of source chart caches."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from copy import deepcopy
from typing import cast

from openhanji.document import (
    Cell,
    Chart,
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
