"""Command-line extraction, document information, and container inspection."""

from __future__ import annotations

import json
import pathlib
import sys
import time
import warnings
from typing import Literal, cast

import click
import tqdm as tqdm_mod

import openhanji
from openhanji.compatibility import LEGACY_JSON_POLICY
from openhanji.parsers.base import HeadingDetection


@click.group()
@click.version_option(openhanji.__version__, "--version", "-v")
def main() -> None:
    """OpenHanji, a Hancom Office HWP and HWPX document parser."""


_SUPPORTED_EXTENSIONS = {".hwpx", ".hwp", ".cell", ".show"}
_EXT_MAP = {"markdown": ".md", "json": ".json", "text": ".txt"}


def _safe_path(candidate: pathlib.Path) -> pathlib.Path:
    """Return candidate, or candidate with (N) suffix if it already exists."""
    if not candidate.exists():
        return candidate
    stem, ext = candidate.name.rsplit(".", 1)
    counter = 1
    while True:
        new = candidate.parent / f"{stem} ({counter}).{ext}"
        if not new.exists():
            return new
        counter += 1


def _resolve_single_out(
    src: pathlib.Path, out: pathlib.Path | None, fmt: str
) -> pathlib.Path:
    """Return the output path for a single-file extraction."""
    fmt_ext = _EXT_MAP[fmt]
    base = src.stem + "_" + src.suffix.lstrip(".") + fmt_ext
    if out is None:
        return _safe_path(pathlib.Path.cwd() / base)
    if out.is_dir():
        return _safe_path(out / base)
    # Explicit destinations must not overwrite existing files.
    if out.exists():
        raise click.ClickException(
            f"output file already exists: {out}\n"
            f"Hint: remove it first, or omit --out to use "
            f"collision-safe naming ({base})."
        )
    return out


@click.command()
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
    help=(
        "Output file or directory. "
        "Single-file default: write to CWD. "
        "Directory-mode default: ./extracted/ in CWD."
    ),
)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Reject recognized unsupported content. Malformed required data fails "
    "in either mode.",
)
@click.option(
    "--with-images",
    is_flag=True,
    default=False,
    help="Load image payloads. Without this flag, retain image references "
    "without embedding image bytes.",
)
@click.option(
    "--heading-detection",
    type=click.Choice(["auto", "structural", "none"], case_sensitive=False),
    default="structural",
    show_default=True,
    help="Heading metadata: auto (deprecated alias of structural), "
    "structural (explicit heading metadata), "
    "none (headings suppressed, lists retained).",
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
    help="Ordered labels for text/Markdown: source uses resolved source labels, "
    "including supported revision cases; unresolved labels are omitted.",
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
@click.option(
    "--types",
    default=None,
    help=(
        "Comma-separated extensions to process in directory mode, e.g. hwpx,hwp. "
        "Default: all recognised document extensions; unsupported formats are skipped."
    ),
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Print per-file progress in directory mode.",
)
@click.option(
    "--stdout", is_flag=True, help="Write single-file output to standard output."
)
@click.option(
    "--preserve-paths",
    is_flag=True,
    help="Preserve relative input paths and replace their suffix in directory mode.",
)
def extract(
    path: pathlib.Path,
    format: str,
    out: pathlib.Path | None,
    strict: bool,
    with_images: bool,
    heading_detection: str,
    types: str | None,
    verbose: bool,
    schema_version: str,
    revision_view: str,
    numbering: Literal["generic", "source"],
    large_document: bool,
    sections: tuple[int, ...],
    stdout: bool,
    preserve_paths: bool,
) -> None:
    """Extract document content as markdown, json, or text.

    PATH may be a single file or a directory. Without --out, single-file
    mode writes to CWD; directory mode writes to ./extracted/.
    """
    options = openhanji.ParseOptions(
        sections=sections if sections else None,
        limits=(
            openhanji.ResourceLimits.large_document()
            if large_document
            else openhanji.ResourceLimits()
        ),
    )
    if stdout and (path.is_dir() or out is not None):
        raise click.UsageError("--stdout requires a single input file without --out")
    fmt = format.lower()
    if fmt == "json" and numbering != "generic":
        raise click.UsageError("--numbering source applies only to text and Markdown")
    if fmt == "json" and schema_version == "1":
        click.echo(
            LEGACY_JSON_POLICY.notice("flat")
            + " For CLI JSON output, use --schema-version 2.",
            err=True,
        )
    hd = cast(HeadingDetection, heading_detection)

    if path.is_file():
        if not stdout:
            click.echo(f"Parsing {path.name}...", nl=False)
        t0 = time.monotonic()
        try:
            doc = openhanji.open(
                path,
                strict=strict,
                with_images=with_images,
                heading_detection=hd,
                options=options,
            )
        except (openhanji.OpenHanjiError, FileNotFoundError) as exc:
            if not stdout:
                click.echo("")
            click.echo(f"Error: {exc}", err=True)
            sys.exit(1)
        output = _render(doc, fmt, int(schema_version), revision_view, numbering)
        if stdout:
            click.echo(output)
            return
        out_path = _resolve_single_out(path, out, fmt)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output, encoding="utf-8")
        elapsed = time.monotonic() - t0
        click.echo(f" Written to {out_path} ({elapsed:.1f}s)")
        return

    out_root = out if out is not None else pathlib.Path.cwd() / "extracted"

    if types:
        exts = {"." + t.strip().lstrip(".").lower() for t in types.split(",")}
        unknown = exts - _SUPPORTED_EXTENSIONS
        if unknown:
            click.echo(
                f"Error: unknown type(s): {', '.join(sorted(unknown))}. "
                f"Supported: {', '.join(sorted(_SUPPORTED_EXTENSIONS))}",
                err=True,
            )
            sys.exit(1)
    else:
        exts = _SUPPORTED_EXTENSIONS

    output_root = out_root.resolve()
    input_root = path.resolve()
    nested_output = output_root != input_root and output_root.is_relative_to(input_root)
    files = sorted(
        f
        for f in path.rglob("*")
        if f.is_file()
        and f.suffix.lower() in exts
        and not (nested_output and f.resolve().is_relative_to(output_root))
    )
    if not files:
        click.echo(f"No supported files found in {path}", err=True)
        sys.exit(1)

    if preserve_paths:
        destinations: dict[str, pathlib.Path] = {}
        for source in files:
            dest = out_root / source.relative_to(path).with_suffix(_EXT_MAP[fmt])
            key = str(dest.resolve()).casefold()
            if key in destinations:
                raise click.ClickException(
                    f"output collision: {destinations[key]} and {source}"
                )
            destinations[key] = source
    out_root.mkdir(parents=True, exist_ok=True)

    present_exts = {f.suffix.lower() for f in files}
    use_subfolders = len(present_exts) > 1

    succeeded = failed = skipped = 0
    fmt_ext = _EXT_MAP[fmt]

    disable_bar = verbose or not sys.stdout.isatty()
    with tqdm_mod.tqdm(
        files, unit="file", desc="Extracting", disable=disable_bar
    ) as bar:
        for file in bar:
            if verbose:
                click.echo(f"  {file.name}")
            if file.suffix.lower() in {".cell", ".show"}:
                skipped += 1
                if verbose:
                    click.echo(f"  [skip] {file.name} [unsupported format]", err=True)
                continue
            try:
                doc = openhanji.open(
                    file,
                    strict=strict,
                    with_images=with_images,
                    heading_detection=hd,
                    options=options,
                )
                output = _render(
                    doc, fmt, int(schema_version), revision_view, numbering
                )
                base = file.stem + "_" + file.suffix.lstrip(".") + fmt_ext
                if preserve_paths:
                    out_path = _safe_path(
                        out_root / file.relative_to(path).with_suffix(fmt_ext)
                    )
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                elif use_subfolders:
                    sub = out_root / file.suffix.lstrip(".")
                    sub.mkdir(exist_ok=True)
                    out_path = _safe_path(sub / base)
                else:
                    out_path = _safe_path(out_root / base)
                out_path.write_text(output, encoding="utf-8")
                succeeded += 1
                if verbose:
                    click.echo(f"  [ok] → {out_path.name}")
            except (openhanji.OpenHanjiError, FileNotFoundError) as exc:
                failed += 1
                click.echo(f"  [error] {file.name} [{exc}]", err=True)

    click.echo(f"Done: {succeeded} succeeded, {failed} failed, {skipped} skipped")
    if failed:
        sys.exit(1)


main.add_command(extract)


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
@click.argument(
    "path",
    type=click.Path(
        exists=True, file_okay=True, dir_okay=False, path_type=pathlib.Path
    ),
)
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
