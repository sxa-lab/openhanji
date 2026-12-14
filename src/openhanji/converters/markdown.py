"""Converts a Document to GitHub-flavoured Markdown."""

from __future__ import annotations

import base64
import html
import re
from collections.abc import Sequence
from dataclasses import replace

from openhanji.converters.projection import project_readable
from openhanji.document import (
    Chart,
    Document,
    Drawing,
    ImageRef,
    Paragraph,
    ParagraphStyle,
    Run,
    Table,
)

_HEADING_PREFIX = {
    ParagraphStyle.HEADING1: "#",
    ParagraphStyle.HEADING2: "##",
    ParagraphStyle.HEADING3: "###",
    ParagraphStyle.HEADING4: "####",
    ParagraphStyle.HEADING5: "#####",
    ParagraphStyle.HEADING6: "######",
}


def to_markdown(doc: Document) -> str:
    doc = project_readable(doc)
    parts: list[str] = []

    def render(
        items: Sequence[Paragraph | Table | ImageRef | Drawing | Chart],
    ) -> list[str]:
        result: list[str] = []
        for item in items:
            if isinstance(item, Drawing):
                result.extend(render(item.children))
                result.extend(render(item.caption_blocks))
            elif isinstance(item, Paragraph):
                result.append(_paragraph_to_md(item))
            elif isinstance(item, Table):
                result.append(_table_to_md(item))
            elif isinstance(item, ImageRef):
                result.append(_image_to_md(item))
                result.extend(render(item.caption_blocks))
        return result

    def region(
        name: str, items: Sequence[Paragraph | Table | ImageRef | Drawing | Chart]
    ) -> None:
        if not items:
            return
        if all(isinstance(item, Paragraph) for item in items):
            text = " | ".join(
                item.text for item in items if isinstance(item, Paragraph) and item.text
            )
            if text:
                parts.append(f"<!-- {name}: {text} -->")
        else:
            parts.append(f"<!-- {name} -->")
            parts.extend(render(items))
            parts.append(f"<!-- /{name} -->")

    region("header", doc.headers)
    parts.extend(render(doc.blocks))
    region("footer", doc.footers)
    return "\n\n".join(p for p in parts if p)


def _paragraph_to_md(para: Paragraph) -> str:
    prefix = _HEADING_PREFIX.get(para.style)

    if para.runs and any(
        r.bold
        or r.italic
        or r.underline
        or r.href
        or (r.children and not _is_memo_field(r))
        for r in para.runs
    ):
        text = _runs_to_md(para.runs).strip()
    else:
        text = _escape_md(para.text)

    if not text:
        return ""
    if prefix:
        return f"{prefix} {text}"
    if para.style == ParagraphStyle.LIST_UNORDERED:
        return f"{'  ' * para.level}- {text}"
    if para.style == ParagraphStyle.LIST_ORDERED:
        return f"{'  ' * para.level}1. {text}"
    return text


def _is_memo_field(run: Run) -> bool:
    semantic = run.semantic or {}
    return (
        semantic.get("type") == "field_start" and semantic.get("field_type") == "MEMO"
    )


def _runs_to_md(runs: Sequence[Run]) -> str:
    parts: list[str] = []
    chunks: list[str] = []
    previous: Run | None = None
    previous_format: tuple[object, ...] | None = None
    for run in runs:
        source_format = (
            (
                run.bold,
                run.italic,
                run.underline,
                run.font_size,
                run.color,
                run.font_face,
                run.href,
                run.formatting,
            )
            if run.semantic is None and not run.children
            else None
        )
        if source_format is not None and source_format == previous_format:
            chunks.append(run.text)
        else:
            if previous is not None:
                parts.append(
                    _run_to_md(
                        previous
                        if len(chunks) == 1
                        else replace(previous, text="".join(chunks))
                    )
                )
            previous = run
            previous_format = source_format
            chunks = [run.text]
    if previous is not None:
        parts.append(
            _run_to_md(
                previous
                if len(chunks) == 1
                else replace(previous, text="".join(chunks))
            )
        )
    return "".join(parts)


def _run_to_md(run: Run) -> str:
    if _is_memo_field(run):
        return _escape_md(run.text)
    if run.children:
        return _owned_content_html(run)
    text = _escape_md(run.text)
    core = text.strip()
    # Emphasis markers must touch the text: CommonMark does not open "** 굵게" or
    # close "굵게 **", so spaces at the run edges go outside the markers and a
    # whitespace-only run gets none.
    if core and (run.bold or run.italic):
        lead = text[: len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()) :]
        if run.bold and run.italic:
            core = f"***{core}***"
        elif run.bold:
            core = f"**{core}**"
        else:
            core = f"_{core}_"
        text = f"{lead}{core}{trail}"
    if run.href:
        destination = (
            run.href.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        )
        destination = (
            destination.replace(" ", "%20").replace("\n", "%0A").replace("\r", "%0D")
        )
        return f"[{text}]({destination})"
    return text


def _table_to_md(table: Table) -> str:
    if _is_simple_table(table):
        return _simple_table_to_md(table)
    return _complex_table_to_html(table)


def _is_simple_table(table: Table) -> bool:
    if not table.rows or not table.rows[0].cells:
        return False
    if table.header_rows is not None and table.header_rows != (0,):
        return False
    if any(not isinstance(block, Paragraph) for block in table.caption_blocks):
        return False
    for row in table.rows:
        for cell in row.cells:
            if cell.col_span != 1 or cell.row_span != 1:
                return False
            if len(cell.blocks) != 1:
                return False
            only = cell.blocks[0]
            if not isinstance(only, Paragraph):
                return False
            if "\n" in only.text:
                return False
    return True


def _simple_table_to_md(table: Table) -> str:
    lines: list[str] = []
    if table.caption:
        lines.append(f"*{_escape_md(table.caption)}*\n")

    header_cells = [_plain_cell_md(cell.text) for cell in table.rows[0].cells]
    lines.append("| " + " | ".join(header_cells) + " |")
    lines.append("| " + " | ".join(["---"] * len(header_cells)) + " |")

    for row in table.rows[1:]:
        cells = [_plain_cell_md(cell.text) for cell in row.cells]
        while len(cells) < len(header_cells):
            cells.append("")
        lines.append("| " + " | ".join(cells) + " |")

    return "\n".join(lines)


def _plain_cell_md(text: str) -> str:
    return _escape_md(text.replace("\n", " ")).replace("|", "\\|")


def _escape_md(text: str) -> str:
    return re.sub(r"([\\`*_\[\]~#])", r"\\\1", html.escape(text, quote=False))


def _complex_table_to_html(table: Table) -> str:
    lines = ["<table>"]
    if table.caption_blocks:
        lines.append(f"<caption>{_blocks_to_html(table.caption_blocks)}</caption>")
    elif table.caption:
        lines.append(f"<caption>{html.escape(table.caption)}</caption>")
    for row_index, row in enumerate(table.rows):
        lines.append("<tr>")
        headers = (0,) if table.header_rows is None else table.header_rows
        for cell in row.cells:
            header = (
                cell.is_header if cell.is_header is not None else row_index in headers
            )
            cell_tag = "th" if header else "td"
            attrs: list[str] = []
            if cell.col_span > 1:
                attrs.append(f' colspan="{cell.col_span}"')
            if cell.row_span > 1:
                attrs.append(f' rowspan="{cell.row_span}"')
            inner = _blocks_to_html(cell.blocks) or html.escape(cell.text)
            lines.append(f"<{cell_tag}{''.join(attrs)}>{inner}</{cell_tag}>")
        lines.append("</tr>")
    lines.append("</table>")
    return "\n".join(lines)


def _blocks_to_html(
    blocks: Sequence[Paragraph | Table | ImageRef | Drawing | Chart],
) -> str:
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, Drawing):
            parts.append(_blocks_to_html(block.children))
            parts.append(_blocks_to_html(block.caption_blocks))
        elif isinstance(block, Paragraph):
            parts.append(_paragraph_to_html(block))
        elif isinstance(block, Table):
            parts.append(_complex_table_to_html(block))
        elif isinstance(block, ImageRef):
            parts.append(_image_to_html(block))
            parts.append(_blocks_to_html(block.caption_blocks))
    return "".join(parts)


def _paragraph_to_html(para: Paragraph) -> str:
    if para.runs:
        content = "".join(_run_to_html(run) for run in para.runs)
    else:
        content = html.escape(para.text)
    content = content.replace("\n", "<br />")
    return f"<p>{content}</p>"


def _owned_content_html(run: Run) -> str:
    kind = str((run.semantic or {}).get("type", "content"))
    return (
        f'<aside data-type="{html.escape(kind, quote=True)}">'
        + _blocks_to_html(run.children)
        + "</aside>"
    )


def _run_to_html(run: Run) -> str:
    if _is_memo_field(run):
        return html.escape(run.text)
    if run.children:
        return _owned_content_html(run)
    text = html.escape(run.text).replace("\n", "<br />")
    if run.underline:
        text = f"<u>{text}</u>"
    if run.bold:
        text = f"<strong>{text}</strong>"
    if run.italic:
        text = f"<em>{text}</em>"
    if run.href:
        text = f'<a href="{html.escape(run.href)}">{text}</a>'
    return text


def _image_to_md(image: ImageRef) -> str:
    caption = (
        _escape_md(image.caption)
        if image.caption and not image.caption_blocks
        else f"image_{image.image_seq}"
    )
    if image.data and image.format:
        mime = f"image/{image.format}"
        b64 = base64.b64encode(image.data).decode()
        return f"![{caption}](data:{mime};base64,{b64})"
    return f"![{caption}](image_{image.image_seq})"


def _image_to_html(image: ImageRef) -> str:
    caption = image.caption if not image.caption_blocks else None
    caption = caption or f"image_{image.image_seq}"
    alt = html.escape(caption)
    if image.data and image.format:
        mime = f"image/{image.format}"
        b64 = base64.b64encode(image.data).decode()
        return f'<img alt="{alt}" src="data:{mime};base64,{b64}" />'
    return f'<img alt="{alt}" src="image_{image.image_seq}" />'
