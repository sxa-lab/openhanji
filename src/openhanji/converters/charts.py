"""Explicit readable projections of source chart caches."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Callable
from copy import deepcopy
from typing import cast

from openhanji.document import Cell, Chart, Paragraph, Row, Run, Table
from openhanji.exceptions import NotSupportedError
from openhanji.parsers.hwpx_charts import (
    MAX_CHART_POINTS,
    ChartData,
    PointRole,
    extract_chart,
)


def chart_table(
    root: ET.Element,
    *,
    data: ChartData | None = None,
    checkpoint: Callable[[], None] | None = None,
    max_elements: int | None = None,
) -> ET.Element | None:
    """Render cached category/scatter/bubble data without inventing missing values."""
    chart = extract_chart(root, checkpoint=checkpoint) if data is None else data
    if not chart["supported"]:
        return None
    xy = any(item["x"] or item["y"] for item in chart["series"])
    bubble = any(item["bubble"] for item in chart["series"])
    roles: list[PointRole] = ["categories", "values"]
    labels = ["Category", "Value"]
    if xy:
        roles += ["x", "y"]
        labels += ["X", "Y"]
    if bubble:
        roles.append("bubble")
        labels.append("Bubble size")
    rows = [["Series", *labels]]
    row_elements = 1 + 4 * len(rows[0])
    if max_elements is not None and 1 + row_elements > max_elements:
        raise NotSupportedError("Chart expansion element limit")
    for number, item in enumerate(chart["series"], 1):
        if checkpoint is not None:
            checkpoint()
        indexes = set().union(*(item[role].keys() for role in roles))
        for index in sorted(indexes, key=int):
            if checkpoint is not None:
                checkpoint()
            if (
                max_elements is not None
                and 1 + (len(rows) + 1) * row_elements > max_elements
            ):
                raise NotSupportedError("Chart expansion element limit")
            if len(rows) >= MAX_CHART_POINTS:
                raise NotSupportedError("Chart data row limit (50000)")
            rows.append(
                [
                    item["name"] or f"Series {number}",
                    *(item[role].get(index, "") for role in roles),
                ]
            )
    title = chart["title"]
    table = ET.Element(
        "tbl",
        caption=f"Chart data: {title}" if title else "Chart data",
        repeatHeader="1",
        chartData=json.dumps(chart, ensure_ascii=False),
    )
    for row_number, row in enumerate(rows):
        if checkpoint is not None:
            checkpoint()
        tr = ET.SubElement(table, "tr")
        for value in row:
            tc = ET.SubElement(tr, "tc", header="1" if row_number == 0 else "0")
            p = ET.SubElement(tc, "p")
            run = ET.SubElement(p, "run")
            ET.SubElement(run, "t").text = value
    return table


def chart_to_table(chart: Chart) -> Table | None:
    if not chart.data.get("supported"):
        return None
    template = chart_table(
        ET.Element("chartSpace"),
        data=cast(ChartData, chart.data),
        max_elements=1_000_000,
    )
    if template is None:
        return None
    rows: list[Row] = []
    for row in template:
        cells = []
        for cell in row:
            text = "".join(element.text or "" for element in cell.iter("t"))
            cells.append(
                Cell(
                    blocks=[Paragraph(text=text, runs=[Run(text)])], is_header=not rows
                )
            )
        rows.append(Row(cells=cells))
    return Table(
        rows=rows,
        index=chart.index,
        source_ref=chart.source_ref,
        caption=chart.caption or template.get("caption"),
        caption_blocks=chart.caption_blocks,
        header_rows=(0,),
        repeat_header=True,
        semantic=deepcopy(chart.data),
    )
