"""Preserve chart cache identities and source formulas without evaluation."""

from __future__ import annotations

import posixpath
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from typing import Literal, TypedDict
from urllib.parse import urlsplit

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwpx_support import _strip_ns

PointRole = Literal["categories", "values", "x", "y", "bubble"]


class ChartSeries(TypedDict):
    name: str
    categories: dict[int, str]
    category_levels: list[dict[int, str]]
    values: dict[int, str]
    x: dict[int, str]
    y: dict[int, str]
    bubble: dict[int, str]
    formulas: dict[str, list[str]]


class StoredGridCell(TypedDict):
    row: int
    column: int
    object_id: int | None
    storage_type: str
    value: str | float | None
    offset: int
    end_offset: int
    payload_hex: str


class StoredGrid(TypedDict):
    rows: int
    columns: int
    collection_header: int
    offset: int
    end_offset: int
    cells: list[StoredGridCell]


class ChartStorage(TypedDict, total=False):
    storage_format: str
    stored_grid: StoredGrid


class ChartData(ChartStorage):
    type: str
    chart_type: str
    chart_types: list[str]
    title: str
    series: list[ChartSeries]
    supported: bool
    unsupported_reasons: list[str]
    source_part: str
    source_object: dict[str, object]
    workbooks: list[dict[str, object]]


def validate_chart_cache(
    data: ChartData, text_units: int, checkpoint: Callable[[], None]
) -> None:
    strings = [data["title"]]
    for series in data["series"]:
        checkpoint()
        strings.append(series["name"])
        for role in ("categories", "values", "x", "y", "bubble"):
            strings.extend(series[role].values())
        for level in series["category_levels"]:
            strings.extend(level.values())
        for formulas in series["formulas"].values():
            strings.extend(formulas)
    for value in strings:
        checkpoint()
        if len(value.encode("utf-16le")) // 2 > text_units:
            raise NotSupportedError("Chart cache text unit limit")
    grid = data.get("stored_grid")
    if grid is not None:
        for cell in grid["cells"]:
            checkpoint()
            stored_value = cell["value"]
            if (
                isinstance(stored_value, str)
                and len(stored_value.encode("utf-16le")) // 2 > text_units
            ):
                raise NotSupportedError("Chart cache text unit limit")


MAX_CHART_POINTS = 50_000

_WORKBOOK_RELATIONSHIP_TYPES = frozenset(
    {
        prefix + suffix
        for prefix in (
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/",
            "http://purl.oclc.org/ooxml/officeDocument/relationships/",
        )
        for suffix in ("package", "oleObject")
    }
)


def _elements(
    root: ET.Element, checkpoint: Callable[[], None] | None
) -> Iterator[ET.Element]:
    for element in root.iter():
        if checkpoint is not None:
            checkpoint()
        yield element


def _points(
    elem: ET.Element, checkpoint: Callable[[], None] | None = None
) -> dict[int, str]:
    points: dict[int, str] = {}
    for point in _elements(elem, checkpoint):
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
        if len(points) >= MAX_CHART_POINTS:
            raise NotSupportedError("Chart data point limit (50000)")
        points[index] = "".join(v.text or "" for v in point if _strip_ns(v.tag) == "v")
    return points


def _text(elem: ET.Element | None, checkpoint: Callable[[], None] | None = None) -> str:
    return (
        " ".join(
            e.text or ""
            for e in _elements(elem, checkpoint)
            if _strip_ns(e.tag) in {"v", "t"}
        ).strip()
        if elem is not None
        else ""
    )


def extract_chart(
    root: ET.Element, *, checkpoint: Callable[[], None] | None = None
) -> ChartData:
    """Return raw sparse caches and formulas; missing caches are explicit.

    Category levels retain their XML order (OOXML leaf level first). Joined
    display labels use that same order. Formula text is never evaluated.
    """
    chart_types = list(
        dict.fromkeys(
            _strip_ns(e.tag)
            for e in _elements(root, checkpoint)
            if _strip_ns(e.tag).endswith("Chart")
        )
    )
    title = next(
        (e for e in _elements(root, checkpoint) if _strip_ns(e.tag) == "title"), None
    )
    result: ChartData = {
        "type": "chart",
        "chart_type": chart_types[0] if len(chart_types) == 1 else "mixed",
        "chart_types": chart_types,
        "title": _text(title, checkpoint),
        "series": [],
        "supported": True,
        "unsupported_reasons": [],
        "source_part": "",
        "source_object": {},
        "workbooks": [],
    }
    series_types = {
        id(series): _strip_ns(group.tag)
        for group in _elements(root, checkpoint)
        if _strip_ns(group.tag).endswith("Chart")
        for series in group
        if _strip_ns(series.tag) == "ser"
    }
    point_count = 0
    for elem in _elements(root, checkpoint):
        if _strip_ns(elem.tag) != "ser":
            continue
        children = {_strip_ns(child.tag): child for child in elem}
        item: ChartSeries = {
            "name": _text(children.get("tx"), checkpoint),
            "categories": {},
            "category_levels": [],
            "values": {},
            "x": {},
            "y": {},
            "bubble": {},
            "formulas": {},
        }
        series_title = children.get("tx")
        if series_title is not None:
            item["formulas"]["name"] = [
                e.text or ""
                for e in _elements(series_title, checkpoint)
                if _strip_ns(e.tag) == "f"
            ]
        roles: tuple[tuple[str, PointRole], ...] = (
            ("cat", "categories"),
            ("val", "values"),
            ("xVal", "x"),
            ("yVal", "y"),
            ("bubbleSize", "bubble"),
        )
        for source, role in roles:
            node = children.get(source)
            if node is None:
                continue
            item["formulas"][role] = [
                e.text or ""
                for e in _elements(node, checkpoint)
                if _strip_ns(e.tag) == "f"
            ]
            levels = [
                e for e in _elements(node, checkpoint) if _strip_ns(e.tag) == "lvl"
            ]
            if levels:
                caches = [_points(level, checkpoint) for level in levels]
                item["category_levels"] = caches
                indexes = set().union(*(cache.keys() for cache in caches))
                item[role] = {
                    index: " / ".join(
                        cache[index] for cache in caches if index in cache
                    )
                    for index in sorted(indexes)
                }
                point_count += sum(len(cache) for cache in caches)
            else:
                item[role] = _points(node, checkpoint)
                point_count += len(item[role])
            if point_count > MAX_CHART_POINTS:
                raise NotSupportedError("Chart data point limit (50000)")
        kind = series_types.get(id(elem), "")
        required: tuple[PointRole, ...] = (
            ("x", "y", "bubble")
            if kind == "bubbleChart" or "bubbleSize" in children
            else (
                ("x", "y")
                if kind == "scatterChart" or "xVal" in children or "yVal" in children
                else ("categories", "values")
            )
        )
        for role in required:
            if not item[role]:
                result["unsupported_reasons"].append(
                    f"Series {len(result['series']) + 1}: missing {role} cache"
                )
        result["series"].append(item)
    if not result["series"]:
        result["unsupported_reasons"].append("Chart has no cached series")
    result["supported"] = not result["unsupported_reasons"]
    return result


def workbook_sources(
    root: ET.Element,
    source_part: str,
    names: set[str],
    read_xml: Callable[[str], ET.Element],
    checkpoint: Callable[[], None] | None = None,
) -> list[dict[str, object]]:
    """Resolve explicit chart data relationships without opening their targets."""
    references: list[str] = []
    for element in _elements(root, checkpoint):
        if _strip_ns(element.tag) == "externalData":
            if len(references) >= MAX_CHART_POINTS:
                raise NotSupportedError("Chart workbook reference count limit")
            references.append(
                next(
                    (
                        value
                        for name, value in element.attrib.items()
                        if _strip_ns(name) == "id"
                    ),
                    "",
                )
            )
    if not references:
        return []
    relation_part = posixpath.join(
        posixpath.dirname(source_part),
        "_rels",
        posixpath.basename(source_part) + ".rels",
    )
    relations: dict[str, list[ET.Element]] = {}
    malformed = False
    if relation_part in names and any(references):
        try:
            relation_root = read_xml(relation_part)
        except (ET.ParseError, CorruptedFileError):
            malformed = True
        else:
            for index, relationship_element in enumerate(relation_root):
                if checkpoint is not None:
                    checkpoint()
                if index >= MAX_CHART_POINTS:
                    raise NotSupportedError("Chart relationship count limit")
                if _strip_ns(relationship_element.tag) == "Relationship":
                    relations.setdefault(relationship_element.get("Id", ""), []).append(
                        relationship_element
                    )
    result: list[dict[str, object]] = []
    for identifier in references:
        if checkpoint is not None:
            checkpoint()
        item: dict[str, object] = {
            "relationship_id": identifier,
            "relationship_source": relation_part,
            "source_part": source_part,
            "status": "missing",
        }
        candidates = relations.get(identifier, [])
        if not identifier:
            item["status"] = "invalid"
        elif malformed:
            item["status"] = "malformed"
        elif len(candidates) > 1:
            item.update(status="ambiguous", candidate_count=len(candidates))
        elif len(candidates) == 1:
            relation = candidates[0]
            target = relation.get("Target", "")
            mode = relation.get("TargetMode", "Internal")
            item.update(
                target=target,
                target_mode=mode,
                relationship_type=relation.get("Type", ""),
            )
            relationship_type = relation.get("Type", "")
            if relationship_type not in _WORKBOOK_RELATIONSHIP_TYPES:
                item["status"] = "invalid"
            elif mode == "External":
                item["status"] = "external" if target else "invalid"
            else:
                try:
                    parsed = urlsplit(target)
                except ValueError:
                    item["status"] = "invalid"
                    result.append(item)
                    continue
                resolved = (
                    target.lstrip("/")
                    if target.startswith("/")
                    else posixpath.normpath(
                        posixpath.join(posixpath.dirname(source_part), target)
                    )
                )
                if (
                    mode != "Internal"
                    or not target
                    or parsed.scheme
                    or parsed.netloc
                    or parsed.query
                    or parsed.fragment
                    or "\\" in target
                    or not resolved
                    or resolved in {".", ".."}
                    or resolved.startswith("../")
                ):
                    item["status"] = "invalid"
                elif resolved in names:
                    item.update(status="resolved", part=resolved)
        result.append(item)
    return result
