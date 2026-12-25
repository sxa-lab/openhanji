# CLI

The `openhanji` command provides `extract`, `info` and `inspect`.

```bash
openhanji --help
openhanji --version
```

## `extract`

```bash
openhanji extract document.hwp --stdout
openhanji extract document.hwpx --format json --schema-version 2 --out document.json
openhanji extract ./inputs --types hwp,hwpx --out ./output
```

A single input writes `stem_ext.fmt` in the current directory unless `--out` or
`--stdout` is supplied. Directory mode defaults to `./extracted/` and searches
recursively. Automatic names receive a numeric suffix on collision; explicit
existing files are rejected.

### Options

| Option | Default | Behavior |
| --- | --- | --- |
| `--format`, `-f` | `markdown` | `markdown`, `json` or `text`. |
| `--out`, `-o` | Automatic path | Output file or directory. |
| `--stdout` | Off | Single-file content on standard output; incompatible with `--out`. |
| `--strict` | Off | Reject recognized unsupported content. |
| `--with-images` | Off | Load supported image payloads. |
| `--heading-detection` | `structural` | Explicit headings; `none` suppresses headings but retains lists; `auto` is an alias of `structural`. |
| `--revision-view` | `final` | `final`, `original` or `all` for readable exports; JSON retains source history. |
| `--numbering` | `generic` | `source` uses [resolved source labels](api/document.md#source-numbering-in-readable-exports) in text/Markdown; unavailable with JSON. |
| `--schema-version` | `1` | JSON schema `1` or `2`. |
| `--section` | All | Repeat to select multiple zero-based indices. An out-of-range index fails extraction for that file. |
| `--large-document` | Off | Larger finite resource limits. |
| `--types` | Recognized extensions | Comma-separated directory filter, such as `hwp,hwpx`. |
| `--verbose`, `-v` | Off | Directory progress details. |
| `--preserve-paths` | Off | Keep relative directories and replace input suffixes. |

### Output formats

| Format | Content |
| --- | --- |
| Markdown | Headings, emphasis, pipe tables or HTML tables, readable notes and image references. |
| JSON 2 | Owned nodes, sections, source metadata, resource references and extraction report. |
| JSON 1 | Flat body or section projections for existing consumers. |
| Text | Plain paragraphs and tab-separated table rows. |

### Directory behavior

Same-type inputs write into one output directory; mixed types use extension
subdirectories. `--preserve-paths` keeps relative directories and checks for
collisions before extraction. A nested output directory is excluded from input
discovery.

Per-file parser errors are reported and processing continues. HWP/HWPX protection
and resource-limit errors count as failures. Recognized `.cell` and `.show` files
are skipped and do not reserve output paths.

### Exit codes

- `0`: extraction completed without failures; skipped inputs are allowed.
- `1`: parsing/output failure, invalid type filter or no matching directory inputs.
- `2`: invalid command arguments or incompatible options.

## `info`

```bash
openhanji info document.hwp
```

Prints available metadata and counts of body paragraphs, tables, charts and
images. Counts do not descend into cells or note bodies. Missing metadata is
omitted.

## `inspect`

```bash
openhanji inspect document.hwpx
openhanji inspect document.hwp --records
```

Prints a content-free container inventory as JSON. `--records` includes bounded
HWP record framing. Inspection is not full format validation.
