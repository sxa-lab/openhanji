"""Preserve cached category-chart data as ordinary document tables."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwpx_support import _strip_ns


def _points(elem: ET.Element) -> dict[int, str]:
    points: dict[int, str] = {}
    for point in elem.iter():
        if _strip_ns(point.tag) != "pt":
            continue
        try:
            index = int(point.get("idx", ""))
        except ValueError as exc:
            raise CorruptedFileError("Chart cache point has an invalid index") from exc
        if index < 0 or index in points:
            raise CorruptedFileError(
                "Chart cache point index is negative or duplicated"
            )
        values = [v.text or "" for v in point if _strip_ns(v.tag) == "v"]
        points[index] = "".join(values)
    return points


def chart_table(root: ET.Element) -> ET.Element | None:
    """Extract cached series/category/value strings, without evaluating formulas.

    Missing cached values and multi-level/scatter charts are left unsupported.
    Sparse point indexes are joined by identity, never by list position.
    """
    series = [elem for elem in root.iter() if _strip_ns(elem.tag) == "ser"]
    if not series:
        return None
    rows = [["Series", "Category", "Value"]]
    for number, elem in enumerate(series, 1):
        children = {_strip_ns(child.tag): child for child in elem}
        if "cat" not in children or "val" not in children:
            return None
        if any(_strip_ns(e.tag) == "multiLvlStrRef" for e in children["cat"].iter()):
            return None
        categories = _points(children["cat"])
        values = _points(children["val"])
        if not values:
            return None
        series_title = children.get("tx")
        name = "".join(
            e.text or "" for e in series_title.iter() if _strip_ns(e.tag) in {"v", "t"}
        ) if series_title is not None else ""
        for index in sorted(categories.keys() | values.keys()):
            if len(rows) >= 50_000:
                raise NotSupportedError("Chart data row limit (50000)")
            rows.append([
                name or f"Series {number}", categories.get(index, ""),
                values.get(index, ""),
            ])
    titles = [e for e in root.iter() if _strip_ns(e.tag) == "title"]
    title = " ".join(
        e.text or "" for node in titles for e in node.iter()
        if _strip_ns(e.tag) == "t"
    ).strip()
    table = ET.Element("tbl", caption=f"Chart data: {title}" if title else "Chart data")
    for row in rows:
        tr = ET.SubElement(table, "tr")
        for value in row:
            tc = ET.SubElement(tr, "tc")
            p = ET.SubElement(tc, "p")
            run = ET.SubElement(p, "run")
            ET.SubElement(run, "t").text = value
    return table
