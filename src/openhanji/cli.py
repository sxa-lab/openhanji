"""Command-line extraction, document information, and container inspection."""

from __future__ import annotations

import json
import pathlib
import sys
import warnings
from typing import Literal, cast

import click

import openhanji
from openhanji.compatibility import LEGACY_JSON_POLICY
from openhanji.parsers.base import HeadingDetection


@click.group()
@click.version_option(openhanji.__version__, "--version", "-v")
def main() -> None:
    """OpenHanji, a Hancom Office HWP and HWPX document parser."""


_EXT_MAP = {"markdown": ".md", "json": ".json", "text": ".txt"}


@main.command()
@click.argument(
    "path",
    type=click.Path(exists=True, file_okay=True, dir_okay=True, path_type=pathlib.Path),
)
@click.option(
    "--format",
    "-f",
    type=click.Choice(["markdown", "json", "text"], case_sensitive=False),
    default="markdown",
    show_default=True,
    help="Output format.",
)
@click.option(
    "--out",
    "-o",
    type=click.Path(path_type=pathlib.Path),
    default=None,
    help="Output file (single-file mode) or output directory (directory mode).",
)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Raise errors on unknown content instead of skipping.",
)
@click.option(
    "--with-images",
    is_flag=True,
    default=False,
    help="Read and embed image binaries. Default skips binary reads; "
    "images render as placeholders.",
)
@click.option(
    "--heading-detection",
    type=click.Choice(["auto", "structural", "none"], case_sensitive=False),
    default="structural",
    show_default=True,
    help="Heading metadata: auto (deprecated alias of structural), "
    "structural (outline/style only), none (all paragraphs are BODY).",
)
@click.option(
    "--revision-view",
    type=click.Choice(["final", "original", "all"]),
    default="final",
    show_default=True,
    help="Revision view for text/Markdown. JSON retains source revisions.",
)
@click.option(
    "--numbering",
    type=click.Choice(["generic", "source"]),
    default="generic",
    show_default=True,
    help="Ordered labels for text/Markdown: source uses verified stored counters; "
    "unresolved or revision-dependent labels are omitted.",
)
@click.option(
    "--schema-version",
    type=click.Choice(["1", "2"]),
    default="1",
    show_default=True,
    help="JSON schema version: 1 (legacy) or 2 (owned nodes and source metadata).",
)
@click.option(
    "--large-document",
    is_flag=True,
    help="Use the large-document resource-limit profile.",
)
@click.option(
    "--section",
    "sections",
    multiple=True,
    type=click.IntRange(min=0),
    help="Extract a zero-based section index; repeat for multiple sections.",
)
def extract(
    path: pathlib.Path,
    format: str,
    out: pathlib.Path | None,
    strict: bool,
    with_images: bool,
    heading_detection: str,
    schema_version: str,
    revision_view: str,
    numbering: Literal["generic", "source"],
    large_document: bool,
    sections: tuple[int, ...],
) -> None:
    """Extract document content as markdown, json, or text.

    PATH may be a single .hwp or .hwpx file or a directory. In directory mode --out
    is required and must point to an (existing or new) directory.
    """
    options = openhanji.ParseOptions(
        sections=sections if sections else None,
        limits=(
            openhanji.ResourceLimits.large_document()
            if large_document
            else openhanji.ResourceLimits()
        ),
    )
    fmt = format.lower()
    if fmt == "json" and numbering != "generic":
        raise click.UsageError("--numbering source applies only to text and Markdown")
    if fmt == "json" and schema_version == "1":
        click.echo(
            LEGACY_JSON_POLICY.notice("flat")
            + " For CLI JSON output, use --schema-version 2.",
            err=True,
        )

    if path.is_dir():
        if out is None:
            click.echo("Error: --out is required when PATH is a directory.", err=True)
            sys.exit(1)
        output_root = out.resolve()
        input_root = path.resolve()
        nested_output = output_root != input_root and output_root.is_relative_to(
            input_root
        )
        files = sorted(
            source
            for source in path.rglob("*")
            if source.is_file()
            and source.suffix.lower() in {".hwp", ".hwpx"}
            and not (nested_output and source.resolve().is_relative_to(output_root))
        )
        if not files:
            click.echo(f"No .hwp or .hwpx files found in {path}", err=True)
            sys.exit(1)
        destinations: dict[str, pathlib.Path] = {}
        jobs: list[tuple[pathlib.Path, pathlib.Path]] = []
        for source in files:
            dest = out / source.relative_to(path).with_suffix(_EXT_MAP[fmt])
            key = str(dest.resolve()).casefold()
            if key in destinations:
                click.echo(
                    f"Error: output collision: {destinations[key]} and {source}",
                    err=True,
                )
                sys.exit(1)
            destinations[key] = source
            jobs.append((source, dest))
        hd = cast(HeadingDetection, heading_detection)
        errors = 0
        for source, dest in jobs:
            try:
                doc = openhanji.open(
                    source,
                    strict=strict,
                    with_images=with_images,
                    heading_detection=hd,
                    options=options,
                )
            except (openhanji.OpenHanjiError, FileNotFoundError) as exc:
                click.echo(f"Error [{source.name}]: {exc}", err=True)
                errors += 1
                continue
            output = _render(doc, fmt, int(schema_version), revision_view, numbering)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(output, encoding="utf-8")
            click.echo(f"Written to {dest}")
        if errors:
            sys.exit(1)
    else:
        hd = cast(HeadingDetection, heading_detection)
        try:
            doc = openhanji.open(
                path,
                strict=strict,
                with_images=with_images,
                heading_detection=hd,
                options=options,
            )
        except (openhanji.OpenHanjiError, FileNotFoundError) as exc:
            click.echo(f"Error: {exc}", err=True)
            sys.exit(1)
        output = _render(doc, fmt, int(schema_version), revision_view, numbering)
        if out:
            out.write_text(output, encoding="utf-8")
            click.echo(f"Written to {out}")
        else:
            click.echo(output)


def _render(
    doc: openhanji.Document,
    fmt: str,
    schema_version: int = 1,
    revision_view: str = "final",
    numbering: Literal["generic", "source"] = "generic",
) -> str:
    if fmt == "json":
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message="Legacy JSON mode=", category=DeprecationWarning
            )
            return doc.to_json(schema_version=schema_version)
    if fmt == "text":
        return doc.to_text(revision_view=revision_view, numbering=numbering)
    return doc.to_markdown(revision_view=revision_view, numbering=numbering)


@main.command()
@click.argument("path", type=click.Path(exists=True, path_type=pathlib.Path))
def info(path: pathlib.Path) -> None:
    """Print title, author, dates, and body counts."""
    try:
        doc = openhanji.open(path)
    except openhanji.OpenHanjiError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    m = doc.metadata
    rows: list[tuple[str, str]] = []
    if m.title:
        rows.append(("Title", m.title))
    if m.author:
        rows.append(("Author", m.author))
    if m.subject:
        rows.append(("Subject", m.subject))
    if m.keywords:
        rows.append(("Keywords", ", ".join(m.keywords)))
    if m.created_at:
        rows.append(("Created", str(m.created_at)))
    if m.modified_at:
        rows.append(("Modified", str(m.modified_at)))
    if m.page_count is not None:
        rows.append(("Pages", str(m.page_count)))
    rows.extend(
        [
            ("Paragraphs", str(len(doc.paragraphs))),
            ("Tables", str(len(doc.tables))),
            ("Charts", str(len(doc.charts))),
            ("Images", str(len(doc.images))),
        ]
    )
    width = max(len(k) for k, _ in rows)
    for key, val in rows:
        click.echo(f"  {key:<{width}}  {val}")


@main.command("inspect")
@click.argument("path", type=click.Path(exists=True, path_type=pathlib.Path))
@click.option(
    "--records", is_flag=True, help="Include bounded HWP record framing inventory."
)
def inspect_command(path: pathlib.Path, records: bool) -> None:
    """Print container structure as JSON without extracted document content."""
    from openhanji.inspection import inspect_document

    try:
        inventory = inspect_document(path, include_records=records)
    except openhanji.OpenHanjiError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(inventory, ensure_ascii=False, indent=2))
