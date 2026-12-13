# CLI internals

End-user commands and options are documented on the [CLI page](../cli.md).
The console entry point is `openhanji.cli:main`.

## `main`

::: openhanji.cli.main

A Click group exposing `extract`, `info` and `inspect`. It can be registered as a
subcommand of another Click application.

## `extract`

::: openhanji.cli.extract

Single-file extraction writes to a resolved output path or, with `--stdout`,
prints converted content. Directory extraction discovers matching files in
sorted order, excludes a nested output directory and continues after per-file
parser errors.

Unsupported `.cell`/`.show` inputs are skipped in directory mode. HWP/HWPX parse,
protection and resource-limit errors count as failures. The completion summary
reports succeeded, failed and skipped inputs; any failure produces exit code 1.

`--preserve-paths` retains relative directories and rejects colliding destinations
before extraction. Automatic output names use numeric suffixes to avoid overwrites.

## `info`

::: openhanji.cli.info

Prints available metadata and body counts for paragraphs, tables, charts and
images. These counts use the filtered body views and do not descend into cells.

## `inspect`

::: openhanji.cli.inspect_command

Prints a container inventory as JSON. `--records` includes bounded HWP
record framing. This command does not extract document text or validate every
format feature.

## `_render`

::: openhanji.cli._render
    options:
      show_root_heading: false

Dispatches to JSON, Markdown or text with the selected schema, revision view and
numbering options. JSON retains source revision data.

## `_resolve_single_out`

| Output argument | Behavior |
| --- | --- |
| Omitted | Automatic `stem_ext.fmt` name in the current directory. |
| Existing directory | Automatic name inside that directory. |
| New file path | Write that path. |
| Existing file path | Reject without overwriting. |

## `_safe_path`

Adds ` (N)` before the extension until an unused automatic output path is found.

## `_EXT_MAP`

Maps `markdown`, `json` and `text` to `.md`, `.json` and `.txt`. Keep it aligned
with the format choice and `_render` when adding an output format.
