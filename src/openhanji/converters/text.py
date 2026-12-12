"""Converts a Document to plain text."""

from __future__ import annotations

from collections.abc import Sequence

from openhanji.converters.projection import project_readable
from openhanji.document import Chart, Document, Drawing, ImageRef, Paragraph, Table


def to_text(doc: Document) -> str:
    doc = project_readable(doc)
    lines: list[str] = []
    if doc.headers:
        header_text = " | ".join(_blocks_to_lines(doc.headers))
        if header_text:
            lines.append(f"[header: {header_text}]")
    lines.extend(_blocks_to_lines(doc.blocks))
    if doc.footers:
        footer_text = " | ".join(_blocks_to_lines(doc.footers))
        if footer_text:
            lines.append(f"[footer: {footer_text}]")
    return "\n".join(lines)


def _blocks_to_lines(
    blocks: Sequence[Paragraph | Table | ImageRef | Drawing | Chart],
) -> list[str]:
    lines: list[str] = []
    for block in blocks:
        if isinstance(block, Drawing):
            lines.extend(_blocks_to_lines(block.children))
            lines.extend(_blocks_to_lines(block.caption_blocks))
        elif isinstance(block, Paragraph):
            if block.text:
                lines.append(block.text)
        elif isinstance(block, Table):
            lines.extend(_table_to_lines(block))
        elif isinstance(block, ImageRef):
            if block.caption_blocks:
                lines.extend(_blocks_to_lines(block.caption_blocks))
            elif block.caption:
                lines.append(f"[Image: {block.caption}]")
    return lines


def _table_to_lines(table: Table) -> list[str]:
    lines: list[str] = [table.caption] if table.caption else []
    for row in table.rows:
        row_text = "\t".join(cell.text for cell in row.cells)
        if row_text:
            lines.append(row_text)
    return lines
