"""Document model: Section, Paragraph, Run, Table, Cell, ImageRef, Metadata."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Literal

from openhanji.diagnostics import ExtractionReport

JsonMode = Literal["flat", "structured"]


class ParagraphStyle(str, Enum):
    HEADING1 = "HEADING1"
    HEADING2 = "HEADING2"
    HEADING3 = "HEADING3"
    HEADING4 = "HEADING4"
    HEADING5 = "HEADING5"
    HEADING6 = "HEADING6"
    BODY = "BODY"
    LIST_UNORDERED = "LIST_UNORDERED"
    LIST_ORDERED = "LIST_ORDERED"


@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    font_size: float | None = None  # points
    color: str | None = None  # hex e.g. "#FF0000"
    font_face: str | None = None  # resolved Hangul font face
    href: str | None = None  # set when run is inside a HYPERLINK field
    semantic: dict[str, object] | None = None
    children: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )

    revision: dict[str, object] | None = None
    formatting: dict[str, str] | None = None

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {"text": self.text}
        if self.bold:
            d["bold"] = True
        if self.italic:
            d["italic"] = True
        if self.underline:
            d["underline"] = True
        if self.font_size is not None:
            d["font_size"] = self.font_size
        if self.color is not None:
            d["color"] = self.color
        if self.font_face is not None:
            d["font_face"] = self.font_face
        if self.href is not None:
            d["href"] = self.href
        return d


@dataclass
class Paragraph:
    text: str = ""
    style: ParagraphStyle = ParagraphStyle.BODY
    level: int = 0
    runs: list[Run] = field(default_factory=list)
    index: int = 0
    align: str | None = None
    style_name: str | None = None
    source_ref: str | None = None
    formatting: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if self.runs:
            joined = "".join(r.text for r in self.runs)
            if self.text != joined:
                raise ValueError(f"Paragraph.text {self.text!r} != run join {joined!r}")

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "type": "paragraph",
            "index": self.index,
            "style": self.style.value,
            "level": self.level,
            "text": self.text,
            "runs": [r.to_dict() for r in self.runs if r.text or r.semantic is None],
        }
        if self.align is not None:
            d["align"] = self.align
        if self.style_name is not None:
            d["style_name"] = self.style_name
        return d


@dataclass
class Cell:
    col_span: int = 1
    row_span: int = 1
    blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    row: int | None = None
    column: int | None = None
    is_header: bool | None = None

    @property
    def paragraphs(self) -> list[Paragraph]:
        return [
            b
            for b in flatten_drawings(self.blocks)
            if isinstance(b, Paragraph) and not _metadata_only(b)
        ]

    @property
    def tables(self) -> list[Table]:
        return [b for b in flatten_drawings(self.blocks) if isinstance(b, Table)]

    @property
    def charts(self) -> list[Chart]:
        return [b for b in flatten_drawings(self.blocks) if isinstance(b, Chart)]

    @property
    def images(self) -> list[ImageRef]:
        return [b for b in flatten_drawings(self.blocks) if isinstance(b, ImageRef)]

    @property
    def text(self) -> str:
        return _blocks_to_plain_text(self.blocks)

    def to_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "col_span": self.col_span,
            "row_span": self.row_span,
            "blocks": [
                b.to_dict()
                for b in flatten_drawings(self.blocks)
                if not _metadata_only(b)
            ],
        }


@dataclass
class Row:
    cells: list[Cell] = field(default_factory=list)


@dataclass
class Table:
    rows: list[Row] = field(default_factory=list)
    caption: str | None = None
    index: int = 0
    source_ref: str | None = None
    header_rows: tuple[int, ...] | None = None
    repeat_header: bool = False
    caption_blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    semantic: dict[str, object] | None = None

    def _readable_caption_blocks(
        self,
    ) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
        blocks = self.caption_blocks
        if blocks and self.caption and not _blocks_to_plain_text(blocks).strip():
            return [Paragraph(text=self.caption), *blocks]
        return blocks

    def grid(self, *, max_positions: int = 1_000_000) -> dict[tuple[int, int], Cell]:
        """Map occupied coordinates to owning cells, preserving merged ownership."""
        grid: dict[tuple[int, int], Cell] = {}
        for ri, row in enumerate(self.rows):
            column = 0
            for cell in row.cells:
                row_index = cell.row if cell.row is not None else ri
                if cell.column is None:
                    while (row_index, column) in grid:
                        column += 1
                else:
                    column = cell.column
                if min(row_index, column) < 0 or min(cell.row_span, cell.col_span) < 1:
                    raise ValueError("Invalid table coordinates or spans")
                if cell.row_span * cell.col_span > max_positions - len(grid):
                    raise ValueError("Table grid position limit")
                for r in range(row_index, row_index + cell.row_span):
                    for c in range(column, column + cell.col_span):
                        if (r, c) in grid:
                            raise ValueError("Overlapping table cells")
                        grid[r, c] = cell
                column += cell.col_span
        return grid

    def to_dict(self) -> dict[str, object]:
        return {
            "type": "table",
            "index": self.index,
            "caption": self.caption,
            "rows": [{"cells": [c.to_dict() for c in row.cells]} for row in self.rows],
        }


@dataclass
class ImageRef:
    index: int = 0
    image_seq: int = 0  # document-global counter for placeholder names
    caption: str | None = None
    width: int | None = None
    height: int | None = None
    data: bytes | None = None
    format: str | None = None  # e.g. "png", "jpg", "bmp"
    source_ref: str | None = None
    source_resource: str | None = None
    caption_blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )

    geometry: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "type": "image",
            "index": self.index,
            "caption": self.caption,
            "width": self.width,
            "height": self.height,
            "format": self.format,
            "data": base64.b64encode(self.data).decode() if self.data else None,
        }


@dataclass
class Drawing:
    """Owned drawing content; source properties do not imply rendered geometry."""

    kind: str = "shape"
    children: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    caption_blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    width: int | None = None
    height: int | None = None
    source_ref: str | None = None
    source_properties: dict[str, object] = field(default_factory=dict)
    index: int = 0

    geometry: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "type": "drawing",
            "kind": self.kind,
            "index": self.index,
            "width": self.width,
            "height": self.height,
            "source_properties": self.source_properties,
            "children": [item.to_dict() for item in self.children],
            "caption_blocks": [item.to_dict() for item in self.caption_blocks],
        }


@dataclass
class Chart:
    """A source chart and its stored cache, without generated table content."""

    data: dict[str, object] = field(default_factory=dict)
    index: int = 0
    source_ref: str | None = None
    caption: str | None = None
    caption_blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    geometry: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "type": "chart",
            "index": self.index,
            "caption": self.caption,
            "data": self.data,
        }


def flatten_drawings(
    blocks: Sequence[Paragraph | Table | ImageRef | Drawing | Chart],
) -> Iterator[Paragraph | Table | ImageRef | Chart]:
    """Project drawing wrappers transparently, without flattening table cells."""
    active: set[int] = set()

    def visit(
        items: Sequence[Paragraph | Table | ImageRef | Drawing | Chart],
    ) -> Iterator[Paragraph | Table | ImageRef | Chart]:
        for item in items:
            if isinstance(item, Drawing):
                if id(item) in active:
                    raise ValueError("Document drawing cycle")
                active.add(id(item))
                yield from visit(item.children)
                yield from visit(item.caption_blocks)
                active.remove(id(item))
            else:
                yield item

    yield from visit(blocks)


@dataclass
class Section:
    blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    headers: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    footers: list[Paragraph | Table | ImageRef | Drawing | Chart] = field(
        default_factory=list
    )
    index: int = 0
    source_path: str | None = None  # e.g. "Contents/section0.xml"
    annotations: list[dict[str, object]] = field(default_factory=list)

    @property
    def paragraphs(self) -> list[Paragraph]:
        return [
            b
            for b in flatten_drawings(self.blocks)
            if isinstance(b, Paragraph) and not _metadata_only(b)
        ]

    @property
    def tables(self) -> list[Table]:
        return [b for b in flatten_drawings(self.blocks) if isinstance(b, Table)]

    @property
    def charts(self) -> list[Chart]:
        return [b for b in flatten_drawings(self.blocks) if isinstance(b, Chart)]

    @property
    def images(self) -> list[ImageRef]:
        return [b for b in flatten_drawings(self.blocks) if isinstance(b, ImageRef)]

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "index": self.index,
            "source_path": self.source_path,
            "blocks": [
                b.to_dict()
                for b in flatten_drawings(self.blocks)
                if not _metadata_only(b)
            ],
        }
        if self.headers:
            d["headers"] = [
                b.to_dict()
                for b in flatten_drawings(self.headers)
                if not _metadata_only(b)
            ]
        if self.footers:
            d["footers"] = [
                b.to_dict()
                for b in flatten_drawings(self.footers)
                if not _metadata_only(b)
            ]
        return d


def _blocks_to_plain_text(
    blocks: list[Paragraph | Table | ImageRef | Drawing | Chart],
) -> str:
    parts: list[str] = []
    for block in flatten_drawings(blocks):
        if isinstance(block, Paragraph):
            if block.text:
                parts.append(block.text)
        elif isinstance(block, Table):
            if block.caption:
                parts.append(block.caption)
            row_lines = [
                "\t".join(cell.text for cell in row.cells) for row in block.rows
            ]
            table_text = "\n".join(line for line in row_lines if line)
            if table_text:
                parts.append(table_text)
        elif isinstance(block, ImageRef) and block.caption:
            parts.append(f"[Image: {block.caption}]")
    return "\n".join(parts)


@dataclass
class Metadata:
    title: str | None = None
    author: str | None = None
    created_at: datetime | None = None
    modified_at: datetime | None = None
    page_count: int | None = None
    subject: str | None = None
    keywords: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "author": self.author,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "modified_at": self.modified_at.isoformat() if self.modified_at else None,
            "page_count": self.page_count,
            "subject": self.subject,
            "keywords": self.keywords,
        }


class Document:
    def __init__(
        self,
        metadata: Metadata | None = None,
        sections: list[Section] | None = None,
        body: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        report: ExtractionReport | None = None,
    ) -> None:
        self.report = report if report is not None else ExtractionReport()
        self.metadata: Metadata = metadata or Metadata()
        if sections is not None:
            self.sections: list[Section] = sections
        elif body is not None:
            # Wrap a flat block list into a single anonymous section.
            self.sections = [Section(blocks=body)]
        else:
            self.sections = []

    @property
    def paragraphs(self) -> list[Paragraph]:
        return [
            b
            for s in self.sections
            for b in flatten_drawings(s.blocks)
            if isinstance(b, Paragraph) and not _metadata_only(b)
        ]

    @property
    def tables(self) -> list[Table]:
        return [
            b
            for s in self.sections
            for b in flatten_drawings(s.blocks)
            if isinstance(b, Table)
        ]

    @property
    def images(self) -> list[ImageRef]:
        return [
            b
            for s in self.sections
            for b in flatten_drawings(s.blocks)
            if isinstance(b, ImageRef)
        ]

    @property
    def headers(self) -> list[Paragraph | Table | ImageRef | Chart]:
        return [b for s in self.sections for b in flatten_drawings(s.headers)]

    @property
    def footers(self) -> list[Paragraph | Table | ImageRef | Chart]:
        return [b for s in self.sections for b in flatten_drawings(s.footers)]

    @property
    def blocks(self) -> list[Paragraph | Table | ImageRef | Chart]:
        """Flattened ordered list of all top-level blocks across all sections."""
        return [
            b
            for s in self.sections
            for b in flatten_drawings(s.blocks)
            if not _metadata_only(b)
        ]

    def walk(self) -> Iterator[NodeVisit]:
        """Visit content once in region order, including nested table cells.

        IDs describe semantic ownership paths, not physical source offsets.
        Source paths identify the owning section; finer offsets are optional.
        """
        seen: set[int] = set()

        def visit(
            blocks: list[Paragraph | Table | ImageRef | Drawing | Chart],
            path: str,
            source: str | None,
            parent: str | None,
        ) -> Iterator[NodeVisit]:
            for index, node in enumerate(blocks):
                identity = id(node)
                if identity in seen:
                    raise ValueError("Document node has multiple owners or a cycle")
                seen.add(identity)
                node_id = f"{path}/{index}"
                yield NodeVisit(node, node_id, parent, source)
                if isinstance(node, Drawing):
                    yield from visit(
                        node.children, f"{node_id}/children", source, node_id
                    )
                if isinstance(node, (Table, ImageRef, Drawing, Chart)):
                    yield from visit(
                        node.caption_blocks, f"{node_id}/caption", source, node_id
                    )
                if isinstance(node, Paragraph):
                    for run_index, run in enumerate(node.runs):
                        yield from visit(
                            run.children,
                            f"{node_id}/runs/{run_index}/children",
                            source,
                            node_id,
                        )
                if isinstance(node, Table):
                    for row_index, row in enumerate(node.rows):
                        for cell_index, cell in enumerate(row.cells):
                            cell_path = f"{node_id}/rows/{row_index}/cells/{cell_index}"
                            yield from visit(cell.blocks, cell_path, source, node_id)

        for index, section in enumerate(self.sections):
            for region in ("headers", "blocks", "footers"):
                yield from visit(
                    getattr(section, region),
                    f"sections/{index}/{region}",
                    section.source_path,
                    None,
                )

    def iter_tables(self) -> Iterator[Table]:
        for visit in self.walk():
            if isinstance(visit.node, Table):
                yield visit.node

    def iter_images(self) -> Iterator[ImageRef]:
        for visit in self.walk():
            if isinstance(visit.node, ImageRef):
                yield visit.node

    def export_assets(self, directory: str | Path) -> dict[str, str]:
        """Write loaded image payloads once by digest; never use source filenames."""
        destination = Path(directory)
        destination.mkdir(parents=True, exist_ok=True)
        result: dict[str, str] = {}
        for image in self.iter_images():
            if image.data is None:
                continue
            digest = hashlib.sha256(image.data).hexdigest()
            if digest in result:
                continue
            suffix = image.format or "bin"
            if not suffix.isascii() or not suffix.isalnum():
                suffix = "bin"
            target = destination / f"{digest}.{suffix}"
            try:
                with target.open("xb") as output:
                    output.write(image.data)
            except FileExistsError:
                if target.is_symlink() or target.read_bytes() != image.data:
                    raise ValueError(f"Asset destination conflict: {target}") from None
            result[digest] = str(target)
        return result

    def iter_fields(self, name: str | None = None) -> Iterator[dict[str, object]]:
        """Yield preserved field starts with owner and source context."""
        for visit in self.walk():
            if isinstance(visit.node, Paragraph):
                for index, run in enumerate(visit.node.runs):
                    if (run.semantic or {}).get("type") != "field_start":
                        continue
                    assert run.semantic is not None
                    if name is not None and run.semantic.get("name") != name:
                        continue
                    yield {
                        **run.semantic,
                        "owner_id": visit.node_id,
                        "run_index": index,
                        "source_part": visit.source_path,
                    }

    def iter_comments(self) -> Iterator[dict[str, object]]:
        """Yield stored comment metadata and readable text from its owned body."""
        for section in self.sections:
            fields: dict[str, list[Run]] = {}
            for visit in Document(sections=[section]).walk():
                if isinstance(visit.node, Paragraph):
                    for run in visit.node.runs:
                        semantic = run.semantic or {}
                        if (
                            semantic.get("type") == "field_start"
                            and semantic.get("field_type") == "MEMO"
                        ):
                            identifier = semantic.get("field_id")
                            if isinstance(identifier, str):
                                fields.setdefault(identifier, []).append(run)
            for annotation in section.annotations:
                identifier = annotation.get("comment_id")
                if annotation.get("type") != "comment" or not isinstance(
                    identifier, str
                ):
                    continue
                candidates = fields.get(identifier, [])
                value = dict(annotation)
                if len(candidates) == 1:
                    value["blocks"] = candidates[0].children
                    value["text"] = Document(body=candidates[0].children).to_text()
                yield value

    def _rich_dict(self, asset_policy: str = "reference") -> dict[str, object]:
        resources: dict[str, object] = {}
        nodes: list[dict[str, object]] = []
        for visit in self.walk():
            value: dict[str, object]
            if isinstance(visit.node, Drawing):
                drawing = visit.node
                value = {
                    "type": "drawing",
                    "kind": drawing.kind,
                    "index": drawing.index,
                    "width": drawing.width,
                    "height": drawing.height,
                    "source_properties": drawing.source_properties,
                    "children": [
                        f"{visit.node_id}/children/{i}"
                        for i in range(len(drawing.children))
                    ],
                }
            elif isinstance(visit.node, Table):
                value = {
                    "type": "table",
                    "index": visit.node.index,
                    "caption": visit.node.caption,
                    "header_rows": list(visit.node.header_rows or ()),
                    "repeat_header": visit.node.repeat_header,
                }
                # Children are owned by their paths, not duplicated in each node.
                value["rows"] = [
                    {
                        "cells": [
                            {
                                "row": cell.row,
                                "column": cell.column,
                                "is_header": cell.is_header,
                                "row_span": cell.row_span,
                                "col_span": cell.col_span,
                                "children": [
                                    f"{visit.node_id}/rows/{ri}/cells/{ci}/{bi}"
                                    for bi in range(len(cell.blocks))
                                ],
                            }
                            for ci, cell in enumerate(row.cells)
                        ]
                    }
                    for ri, row in enumerate(visit.node.rows)
                ]
            elif isinstance(visit.node, ImageRef):
                image = visit.node
                resource_id = None
                if image.data is not None:
                    resource_id = hashlib.sha256(image.data).hexdigest()
                    if resource_id not in resources:
                        resources[resource_id] = {
                            "sha256": resource_id,
                            "format": image.format,
                            "size": len(image.data),
                            "data": (
                                base64.b64encode(image.data).decode()
                                if asset_policy == "inline"
                                else None
                            ),
                        }
                value = {
                    "type": "image",
                    "index": image.index,
                    "caption": image.caption,
                    "width": image.width,
                    "height": image.height,
                    "format": image.format,
                    "data": None,
                    "resource_id": resource_id,
                    "source_resource": image.source_resource,
                }
            else:
                value = visit.node.to_dict()
                if isinstance(visit.node, Paragraph):
                    if visit.node.formatting:
                        value["formatting"] = visit.node.formatting
                    value["runs"] = [
                        {
                            **run.to_dict(),
                            **(
                                {"formatting": run.formatting} if run.formatting else {}
                            ),
                            **({"revision": run.revision} if run.revision else {}),
                            **(
                                {"semantic": run.semantic}
                                if run.semantic is not None
                                else {}
                            ),
                            **(
                                {
                                    "children": [
                                        f"{visit.node_id}/runs/{ri}/children/{ci}"
                                        for ci in range(len(run.children))
                                    ]
                                }
                                if run.children
                                else {}
                            ),
                        }
                        for ri, run in enumerate(visit.node.runs)
                    ]
            if (
                isinstance(visit.node, (ImageRef, Drawing, Chart))
                and visit.node.geometry
            ):
                value["geometry"] = visit.node.geometry
            if isinstance(visit.node, (Table, ImageRef, Drawing, Chart)):
                value["caption_children"] = [
                    f"{visit.node_id}/caption/{ci}"
                    for ci in range(len(visit.node.caption_blocks))
                ]
            if isinstance(visit.node, Table) and visit.node.semantic is not None:
                value["semantic"] = visit.node.semantic
            value.update(
                {
                    "id": visit.node_id,
                    "parent_id": visit.parent_id,
                    "source": {
                        "part": visit.source_path,
                        **(
                            {"location": visit.node.source_ref}
                            if visit.node.source_ref
                            else {}
                        ),
                    },
                }
            )
            nodes.append(value)
        return {
            "schema_version": 2,
            "metadata": self.metadata.to_dict(),
            "report": self.report.to_dict(),
            "nodes": nodes,
            "resources": resources,
            "sections": [
                {
                    "index": section.index,
                    "source_path": section.source_path,
                    "annotations": section.annotations,
                    **{
                        region: [
                            f"sections/{si}/{region}/{bi}"
                            for bi in range(len(getattr(section, region)))
                        ]
                        for region in ("headers", "blocks", "footers")
                    },
                }
                for si, section in enumerate(self.sections)
            ],
        }

    _JSON_MODES = frozenset({"flat", "structured"})

    def to_json(
        self,
        indent: int = 2,
        *,
        mode: JsonMode = "flat",
        schema_version: int = 1,
        asset_policy: Literal["reference", "inline"] = "reference",
    ) -> str:
        if asset_policy not in {"reference", "inline"}:
            raise ValueError("asset_policy must be reference or inline")
        if schema_version == 2:
            return json.dumps(
                self._rich_dict(asset_policy),
                ensure_ascii=False,
                indent=indent,
            )
        if schema_version != 1:
            raise ValueError(f"Unsupported JSON schema version: {schema_version}")
        if mode not in self._JSON_MODES:
            raise ValueError(f"mode must be 'flat' or 'structured'; got {mode!r}")
        from openhanji.converters.projection import project_readable

        projected = project_readable(self)
        if mode == "structured":
            data: dict[str, object] = {
                "metadata": projected.metadata.to_dict(),
                "sections": [s.to_dict() for s in projected.sections],
            }
        else:
            data = {
                "metadata": projected.metadata.to_dict(),
                "body": [
                    b.to_dict()
                    for b in flatten_drawings(projected.blocks)
                    if not _metadata_only(b)
                ],
            }
            if projected.headers:
                data["headers"] = [
                    b.to_dict()
                    for b in flatten_drawings(projected.headers)
                    if not _metadata_only(b)
                ]
            if projected.footers:
                data["footers"] = [
                    b.to_dict()
                    for b in flatten_drawings(projected.footers)
                    if not _metadata_only(b)
                ]
        return json.dumps(data, ensure_ascii=False, indent=indent)

    @property
    def charts(self) -> list[Chart]:
        return [
            b
            for section in self.sections
            for b in flatten_drawings(section.blocks)
            if isinstance(b, Chart)
        ]

    def iter_charts(self) -> Iterator[Chart]:
        for visit in self.walk():
            if isinstance(visit.node, Chart):
                yield visit.node

    def _revision_projection(self, view: str) -> Document:
        if view not in {"final", "original", "all"}:
            raise ValueError("revision_view must be final, original or all")
        has_object_ranges = any(
            a.get("element_type") == "object_range"
            for section in self.sections
            for a in section.annotations
        )
        has_revisions = False
        for visit in self.walk():
            if isinstance(visit.node, Paragraph) and any(
                run.revision
                or (
                    run.semantic is not None
                    and run.semantic.get("type") == "paragraph_end"
                    and run.semantic.get("next_merged") is True
                )
                for run in visit.node.runs
            ):
                has_revisions = True
        if any(
            isinstance(annotation.get("formatting_revision"), dict)
            for section in self.sections
            for annotation in section.annotations
        ):
            has_revisions = True
        if view == "all" or (not has_object_ranges and not has_revisions):
            return self

        def blocks(
            items: list[Paragraph | Table | ImageRef | Drawing | Chart],
            object_ranges: dict[str, list[object]],
            paragraph_formats: dict[str, dict[str, object]],
        ) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
            result: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
            join_reference: str | None = None
            joined_text: list[str] = []
            joined_runs: list[Run] = []

            def flush_join() -> None:
                if joined_text:
                    previous = result[-1]
                    assert isinstance(previous, Paragraph)
                    result[-1] = replace(
                        previous, text="".join(joined_text), runs=list(joined_runs)
                    )
                    joined_text.clear()
                    joined_runs.clear()

            excluded = "delete" if view == "final" else "insert"
            for item in items:
                if isinstance(item, (Table, Chart, Drawing, ImageRef)) and any(
                    isinstance(r, dict) and r.get("kind") == excluded
                    for r in object_ranges.get(item.source_ref or "", [])
                ):
                    continue
                join_previous = (
                    isinstance(item, Paragraph)
                    and join_reference is not None
                    and item.source_ref == join_reference
                    and bool(result)
                    and isinstance(result[-1], Paragraph)
                )
                if not join_previous:
                    flush_join()
                join_reference = None
                if isinstance(item, Paragraph):
                    runs = []
                    for run in item.runs:
                        ranges = (run.revision or {}).get("ranges", [])
                        if not isinstance(ranges, list):
                            raise ValueError("revision ranges must be a list")
                        hidden = any(
                            isinstance(r, dict) and r.get("kind") == excluded
                            for r in ranges
                        )
                        if (run.semantic or {}).get("type") == "paragraph_end":
                            reference = (run.semantic or {}).get("next_source_ref")
                            merged = (
                                view == "final"
                                and (run.semantic or {}).get("next_merged") is True
                            )
                            if (hidden or merged) and isinstance(reference, str):
                                join_reference = reference
                            continue
                        if hidden:
                            continue
                        snapshot = (run.revision or {}).get("formatting")
                        if view == "original" and isinstance(snapshot, dict):
                            original = snapshot.get("original")
                            if snapshot.get("kind") == "character" and isinstance(
                                original, dict
                            ):
                                run = replace(
                                    run,
                                    **original,
                                    formatting={
                                        **(run.formatting or {}),
                                        "character_shape_id": str(
                                            snapshot["original_character_shape_id"]
                                        ),
                                    },
                                )
                        children = blocks(
                            run.children, object_ranges, paragraph_formats
                        )
                        text = run.text
                        if run.children and not (
                            (run.semantic or {}).get("type") == "field_start"
                            and (run.semantic or {}).get("field_type") == "MEMO"
                        ):
                            label = str((run.semantic or {}).get("type", "content"))
                            content = Document(body=children).to_text(
                                revision_view="all"
                            )
                            text = f"[{label}: {content}]"
                        runs.append(
                            replace(run, text=text, children=children, revision=None)
                        )
                    projected = (
                        replace(item, text="".join(r.text for r in runs), runs=runs)
                        if item.runs
                        else item
                    )
                    snapshot = paragraph_formats.get(item.source_ref or "")
                    if view == "original" and snapshot is not None:
                        original = snapshot.get("original")
                        if isinstance(original, dict):
                            properties = dict(original)
                            if "style" in properties:
                                properties["style"] = ParagraphStyle(
                                    properties["style"]
                                )
                            projected = replace(
                                projected,
                                **properties,
                                formatting={
                                    **(projected.formatting or {}),
                                    "paragraph_shape_id": str(
                                        snapshot["original_paragraph_shape_id"]
                                    ),
                                },
                            )
                    if join_previous:
                        previous = result[-1]
                        assert isinstance(previous, Paragraph)
                        if not joined_text:
                            joined_text.append(previous.text)
                            joined_runs.extend(previous.runs or [Run(previous.text)])
                        joined_text.append(projected.text)
                        joined_runs.extend(projected.runs or [Run(projected.text)])
                    else:
                        result.append(projected)
                elif isinstance(item, Drawing):
                    result.append(
                        replace(
                            item,
                            children=blocks(
                                item.children, object_ranges, paragraph_formats
                            ),
                            caption_blocks=blocks(
                                item.caption_blocks, object_ranges, paragraph_formats
                            ),
                        )
                    )
                else:
                    source_caption = (
                        item._readable_caption_blocks()
                        if isinstance(item, Table)
                        else item.caption_blocks
                    )
                    captions = blocks(source_caption, object_ranges, paragraph_formats)
                    caption = item.caption
                    if item.caption_blocks:
                        caption = Document(body=captions).to_text(revision_view="all")
                    if isinstance(item, Table):
                        result.append(
                            replace(
                                item,
                                caption=caption,
                                caption_blocks=captions,
                                rows=[
                                    replace(
                                        row,
                                        cells=[
                                            replace(
                                                cell,
                                                blocks=blocks(
                                                    cell.blocks,
                                                    object_ranges,
                                                    paragraph_formats,
                                                ),
                                            )
                                            for cell in row.cells
                                        ],
                                    )
                                    for row in item.rows
                                ],
                            )
                        )
                    else:
                        result.append(
                            replace(item, caption=caption, caption_blocks=captions)
                        )
            flush_join()
            return result

        def project_section(section: Section) -> Section:
            ranges: dict[str, list[object]] = {}
            paragraph_formats: dict[str, dict[str, object]] = {}
            for annotation in section.annotations:
                snapshot = annotation.get("formatting_revision")
                reference = annotation.get("source_ref")
                if (
                    isinstance(reference, str)
                    and isinstance(snapshot, dict)
                    and snapshot.get("kind") == "paragraph"
                ):
                    paragraph_formats[reference] = snapshot
            for annotation in section.annotations:
                if annotation.get("element_type") != "object_range":
                    continue
                reference = annotation.get("source_ref")
                values = annotation.get("ranges")
                if isinstance(reference, str) and isinstance(values, list):
                    ranges.setdefault(reference, []).extend(values)
            return replace(
                section,
                blocks=blocks(section.blocks, ranges, paragraph_formats),
                headers=blocks(section.headers, ranges, paragraph_formats),
                footers=blocks(section.footers, ranges, paragraph_formats),
            )

        return Document(
            metadata=self.metadata,
            report=self.report,
            sections=[project_section(section) for section in self.sections],
        )

    def to_markdown(
        self,
        *,
        revision_view: str = "final",
        numbering: Literal["generic", "source"] = "generic",
    ) -> str:
        from openhanji.converters.markdown import to_markdown
        from openhanji.converters.numbering import project_numbering

        return to_markdown(
            project_numbering(
                self, numbering, revision_view=revision_view
            )._revision_projection(revision_view)
        )

    def to_text(
        self,
        *,
        revision_view: str = "final",
        numbering: Literal["generic", "source"] = "generic",
    ) -> str:
        from openhanji.converters.numbering import project_numbering
        from openhanji.converters.text import to_text

        return to_text(
            project_numbering(
                self, numbering, revision_view=revision_view
            )._revision_projection(revision_view)
        )

    def __repr__(self) -> str:
        return (
            f"Document(title={self.metadata.title!r}, "
            f"sections={len(self.sections)}, "
            f"paragraphs={len(self.paragraphs)}, "
            f"tables={len(self.tables)})"
        )


def _metadata_only(node: Paragraph | Table | ImageRef | Drawing | Chart) -> bool:
    return (
        isinstance(node, Paragraph)
        and not node.text
        and bool(node.runs)
        and all(
            (run.semantic or {}).get("type")
            in {
                "layout_control",
                "page_number_restart",
                "bookmark",
                "header_declaration",
                "title_mark",
                "paragraph_end",
                "unknown_control",
                "unsupported_control",
            }
            and not run.children
            for run in node.runs
        )
    )


@dataclass(frozen=True)
class NodeVisit:
    node: Paragraph | Table | ImageRef | Drawing | Chart
    node_id: str
    parent_id: str | None
    source_path: str | None
