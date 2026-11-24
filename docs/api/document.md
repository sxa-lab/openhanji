# Document model

Plain dataclasses, no ORM, no magic. Everything in
`openhanji.document` is a simple value object you can pickle, copy,
or serialise. All composite nodes have a `to_dict()` method used by
[`Document.to_json()`](#to_json).

## `Document`

::: openhanji.document.Document

`Document` is constructed in one of two ways:

```python
# Structured — one Section per source section part:
doc = Document(sections=[Section(blocks=[...], index=0, source_path="Contents/section0.xml")])

# Flat convenience — wraps a block list into a single anonymous Section:
doc = Document(body=[Paragraph(text="hello"), Table()])
```

Both produce the same flattened views. Use `body=` for one-section
documents and tests; use `sections=` when you need per-section
metadata (page headers/footers, source paths).

### Sections

`doc.sections` is the canonical store — a list of [`Section`](#section)
objects, one per source section part (HWPX XML or HWP section stream).
HWPX follows package-spine order when available, with numeric filename order
as a fallback. Sections represent source structure, not rendered pages.

The flattened properties (`doc.paragraphs`, `doc.tables`, `doc.charts`, `doc.images`,
`doc.headers`, `doc.footers`) iterate across **all** sections. They are
the right tool for document-wide queries.

### Rich ownership

`Section.blocks`, table cells, drawing children, captions and run-owned content
retain their source ownership. These lists may include `Drawing` nodes in
addition to paragraphs, tables, charts and images. Use `doc.walk()` for recursive visits
across all regions and `doc.to_json(schema_version=2)` to export the rich model,
including revision/source annotations. Flattened properties and schema 1 JSON do not expose every owned node.
See [`to_json()`](#to_json) for schema selection.

Readable exports validate source ownership before applying revision or chart
projections. Cycles and multiple owners raise `ValueError`. Unsupported chart
caches do not suppress stored captions; caption content remains in source order.

### Revision source annotations

HWPX section annotations link changes to uniquely identified authors. Formatting
changes also expose `formatting_status`, `formatting_ref` and `formatting_source`
for their stored character/paragraph shape definitions. Referenced definitions
are retained once as `revision_formatting` annotations, including their source
XML. Missing, invalid or duplicate references remain unresolved and produce
partial results; strict mode rejects them. Header context accompanies the first
selected section. These links do not reconstruct or apply historical formatting.
The stored shape identifiers follow [Hancom's change model](https://github.com/hancom-io/hwpx-owpml-model/blob/1453388472c703a4b299a0834f425cdac16644b9/OWPML/Class/Head/trackchange.cpp).

### Source geometry

`Drawing.geometry` and `ImageRef.geometry` expose available local sizes, offsets,
crop bounds, rotation in degrees, flip flags, anchor references and affine matrix
coefficients. Lengths use HWPUNIT (100 units per point). Group offsets are local;
these fields do not establish page coordinates or reproduce rendered placement.
Matrices retain source order and six row-major coefficients; they are not composed.

Schema 2 includes geometry; schema 1 remains unchanged. HWPX unsigned coordinate
spellings are retained and identified by `unsigned_coordinates`, without guessing
negative placement. Invalid fields remain under `unparsed` with partial/strict
diagnostics. Missing fields do not inherit guessed values from a parent group.

### Body ordering

Charts retain source identity in `Chart.data`, including sparse cache points,
category levels, formulas, source properties and explicit workbook relationships.
Incomplete caches remain on chart nodes with partial diagnostics. External
workbook targets are recorded without fetching or evaluating them. Malformed
relationship XML preserves available caches by default and fails in strict mode.
Native charts support recognized embedded `OOXMLChartContents` and legacy
`Contents`/VtDataGrid archives; other layouts remain opaque. Original OLE bytes
and source references remain available through resource extraction.

`doc.blocks` is a flat, **ordered** list of `Paragraph`, `Table`,
`Chart` and `ImageRef` nodes across all sections, in document order. This is
the public property converters use to iterate the document.

`blocks` only holds **top-level** items. Tables and images nested
inside table cells are stored on `Cell.blocks` and do **not** appear
in `doc.blocks`, `doc.tables`, or `doc.images`. Use `cell.blocks` (or
`cell.tables` / `cell.images`) for nested traversal.

### Headers and footers

`doc.headers` and `doc.footers` are `list[Paragraph | Table | ImageRef | Drawing | Chart]`
flattened across all sections. Most page headers/footers contain only
paragraphs, but HWP/HWPX documents can include tables and images in
header/footer regions — those are preserved here too.

```python
for block in doc.headers:
    if isinstance(block, Paragraph):
        print(block.text)

for block in doc.footers:
    if isinstance(block, Paragraph):
        print(block.text)
```

In flat JSON output (`mode="flat"`, the default), `"headers"` and
`"footers"` keys are present only when non-empty. In structured JSON
(`mode="structured"`), headers/footers appear per section inside each
section dict. In Markdown output, paragraph text from headers/footers
renders as HTML comments (`<!-- header: text -->`). In plain text,
they render as `[header: text]` / `[footer: text]` lines.

### `to_json()`

Serialises the document to a JSON string. Default formatting fields
on runs are **omitted** from the output — this keeps payloads compact
and signals "default formatting" by absence rather than by explicit
`false` / `null`.

```python
import openhanji
doc = openhanji.open("document.hwpx")
print(doc.to_json(indent=2))
```

`schema_version=1` is the default and supports the two `mode` values below.
Use schema 2 for owned nodes, source annotations and extraction reports:

```python
rich = doc.to_json(schema_version=2)
inline = doc.to_json(schema_version=2, asset_policy="inline")
```

Schema 2 contains `schema_version`, `metadata`, `report`, `sections`, `nodes`
and `resources`. Resolve child IDs through `nodes` and resource IDs through
`resources`. `asset_policy="inline"` includes loaded resource payloads.
Validate output against `openhanji/schemas/document-v2.schema.json`.
Ownership IDs are not persistent document identifiers; neither schema
reconstructs page layout.

Schema 1 remains available and emits `DeprecationWarning`. Its six-calendar-month
compatibility window starts with the first replacement release; that release
date has not been set, so there is no retirement date.

Schema 1 output shapes are controlled by `mode`:

The `mode` parameter is typed as `JsonMode = Literal["flat", "structured"]`
(importable from `openhanji.document`). Any other value raises `ValueError`
before serialisation begins.

**`mode="flat"` (default)** — single flat `"body"` list, best for RAG/NLP:

```json
{
  "metadata": { "title": null, "author": null, ... },
  "body": [
    {"type": "paragraph", "index": 0, "style": "HEADING1", "level": 0, "text": "...", "runs": [...]},
    {"type": "table", "index": 0, "rows": [...], "caption": null},
    {"type": "image", "index": 0, "format": null, "data": null}
  ]
}
```

**`mode="structured"`** — one object per source section, preserves section
boundaries and per-section headers/footers:

```json
{
  "metadata": { ... },
  "sections": [
    {
      "index": 0,
      "source_path": "Contents/section0.xml",
      "blocks": [...],
      "headers": [...],
      "footers": [...]
    }
  ]
}
```

By default `"data"` on image nodes is `null` — binaries are not read
from the zip. Pass `with_images=True` to `openhanji.open()` to get
base64-inlined binaries instead.

### `to_markdown()` / `to_text()`

Thin shims over [`openhanji.converters.markdown.to_markdown`](converters.md#to_markdown)
and [`openhanji.converters.text.to_text`](converters.md#to_text).
See the [converters page](converters.md) for the full rendering rules.

---

## `Section`

::: openhanji.document.Section

A `Section` maps 1:1 to one `section*.xml` file in the HWPX zip.
It holds all blocks from that file, plus the page-level headers and
footers extracted from its `ctrl > header` / `ctrl > footer` elements.

```python
for section in doc.sections:
    print(f"section {section.index} ({section.source_path})")
    for block in section.blocks:
        ...
```

The filtered views on `Section` (`section.paragraphs`, `section.tables`,
`section.images`) work the same as on `Document` but are scoped to that
single section. `section.headers` / `section.footers` are
`list[Paragraph | Table | ImageRef | Drawing | Chart]` holding all blocks extracted from
the header/footer regions of **this** section's pages.

`source_path` is a string like `"Contents/section0.xml"`. It is `None`
when the `Section` was constructed directly (e.g. in tests via
`Document(body=[...])`).

---

## `Paragraph`

::: openhanji.document.Paragraph

### Field semantics

- **`text`** — the exact concatenation of all run texts, including any
  leading or trailing whitespace the source encodes as indentation.
  `para.text == "".join(r.text for r in para.runs)` always holds.
  For RAG chunking use `para.text.strip()`; for character-level
  formatting use `runs`.
- **`style`** — a [`ParagraphStyle`](#paragraphstyle) enum value.
  Defaults to `BODY`. Heading levels 1–6 set both `style` and `level`.
- **`level`** — depth for headings and lists. `0` for body text.
  Lists use `level` for nesting depth (Markdown converter renders
  `'  ' * level` indentation).
- **`runs`** — list of [`Run`](#run) objects in source order. May be
  empty for purely structural paragraphs (e.g. an empty paragraph
  used as vertical spacing).
- **`index`** — zero-based position in `Document.blocks` filtered to
  paragraphs. Stable across runs of the parser.
- **`align`** — alignment string from `paraPr` when resolvable
  (`"left"`, `"center"`, `"right"`, `"justify"`). `None` when the
  paragraph inherits or no `paraPr` reference resolves.
- **`style_name`** — named style from the styles table in
  `header.xml` (e.g. `"본문"`, `"개요1"`). `None` when not resolved.

### JSON serialisation

`align` and `style_name` are **omitted** when `None`. `runs` is always
emitted (possibly as `[]`). The `type: "paragraph"` discriminator
identifies the node when reading back from JSON.

---

## `Run`

::: openhanji.document.Run

### Field semantics

A `Run` is a contiguous span of text within a paragraph that shares
character formatting. The HWPX parser groups consecutive `<hp:t>`
text nodes pointing to the same `charPrIDRef` into one `Run`.

- **`text`** — the literal characters. Contains newlines where the
  source has `<hp:lineBreak>` and spaces for `<hp:tab>` /
  `<hp:nbSpace>` / `<hp:fwSpace>`.
- **`bold`**, **`italic`**, **`underline`** — character flags. Defaults
  to `False`. Underline is preserved in the model and JSON but only
  rendered in HTML output (Markdown has no native underline syntax).
- **`font_size`** — points, as a float. `None` means "inherit
  paragraph default."
- **`color`** — hex string, e.g. `"#FF0000"`. `None` means the run
  inherits the default color. The parser does not normalise to
  lowercase or validate the hex.
- **`font_face`** — Hangul font face resolved from the `header.xml`
  `refList` font face table via the run's `charPrIDRef`. `None` when
  the reference is absent or doesn't resolve.
- **`href`** — URL string when the run is inside a `HYPERLINK` field
  span (`fieldBegin[type=HYPERLINK]`). `None` for all other runs.
  Populated from the `Path` parameter of the field. Present in JSON
  output only when set; renders as `[text](url)` in Markdown and
  `<a href="...">` in HTML table cells.

### JSON serialisation is sparse

Default-valued fields are dropped from `to_dict()` output. A run with
no formatting serialises as just `{"text": "..."}`. This is
intentional — most runs in a typical document have no formatting, so
omitting defaults keeps the JSON 3–5× smaller without losing
information.

```python
>>> Run(text="hello").to_dict()
{'text': 'hello'}
>>> Run(text="hello", bold=True, font_size=14.0).to_dict()
{'text': 'hello', 'bold': True, 'font_size': 14.0}
```

### Markdown rendering

The Markdown converter handles four cases per run:

| State                | Output                    |
| -------------------- | ------------------------- |
| `bold and italic`    | `***text***`              |
| `bold` only          | `**text**`                |
| `italic` only        | `_text_`                  |
| `href` set           | `[text](url)` (composable with bold/italic) |
| no formatting        | `text` (unchanged)        |

Underline is **never** rendered in Markdown output (no GFM syntax for
it). The HTML fallback path used for complex tables does emit `<u>`.

A paragraph's runs are only rendered with this formatting if at
**least one** run has `bold`, `italic`, or `underline`. Otherwise the
converter falls back to the flat `paragraph.text`. This avoids
emitting the same characters twice when run boundaries don't carry
useful information.

### Special run content

HWPX `MEMO` field starts retain comment blocks in `Run.children`. Recursive
traversal and schema 2 JSON expose them; text and Markdown omit comment bodies.
Comment annotations link unique numeric endpoints within the same source region
through `anchor_status`, `anchor_end_source` and `anchor_end_ref`. Missing,
duplicate or reversed endpoints are unresolved. These are source references;
comment-thread interpretation and visual anchor ranges remain unsupported.

Some paragraph content is not authored text but is inlined by the
parser as synthetic runs:

| Source                   | Inlined as                          |
| ------------------------ | ----------------------------------- |
| HWPX equation            | `[수식]` placeholder — equation content is not extractable |
| Footnote                 | `[footnote: text]` at the reference point |
| Endnote                  | `[endnote: text]` at the reference point |
| Text box (`gso`)         | raw text, inlined at the anchor position |

These appear as `Run` instances in `paragraph.runs` with no special
formatting flags. They are also reflected in `paragraph.text`.

Equation content is stored in Hancom's proprietary `<hp:script>` notation,
not MathML — the parser emits `[수식]` and does not attempt to parse the
formula.

---

## `Table`, `Row`, `Cell`

::: openhanji.document.Table

::: openhanji.document.Row

::: openhanji.document.Cell

### `Cell.blocks` is the canonical storage

`Cell.text` contains source text from paragraphs and actual tables; chart caches
remain separate. Use document text/Markdown exports for generated chart tables.

`Cell.blocks` is a `list[Paragraph | Table | ImageRef | Drawing | Chart]` preserving
**every** child block in document order, including nested tables and
images. The convenience properties — `cell.paragraphs`, `cell.tables`,
`cell.images` — are filtered views over `blocks`.

`cell.text` recursively flattens `blocks` to plain text:

- Paragraphs contribute their `text`.
- Tables become tab-joined rows separated by newlines.
- Images contribute `[Image: caption]` only when a caption is set.
- Empty pieces are dropped.

Use `cell.text` for RAG ingestion when you want the cell as a single
string; use `cell.blocks` (or its filtered views) for structure-aware
rendering that needs to see the nested tables.

### Spans

`col_span` and `row_span` default to `1`. Cells with span > 1 trigger
HTML `<table>` output in the Markdown converter instead of GFM pipe syntax, because GFM
has no syntax for cell spans.

A table is "simple" (eligible for GFM rendering) only when **every**
cell satisfies all of:

- `col_span == 1` and `row_span == 1`
- exactly one block in `cell.blocks`
- that block is a `Paragraph` (no nested tables or inline images)
- the paragraph's `text` contains no newlines

Any cell failing any of these conditions forces the whole table to
HTML.

### Captions

`Table.caption` is `None` when the source has no caption. The
Markdown converter emits the caption as `*caption text*` italic
above GFM pipe tables, and as `<caption>` inside HTML tables.

---

## `Chart`

::: openhanji.document.Chart

`Chart.data` retains stored series, sparse category/value caches, formulas,
source-part references and explicit workbook relationships. Unknown names,
titles and chart types are not replaced with generated labels. Legacy
`VtDataGrid` is a `storage_format`, not an inferred visual chart type.
`source_ref`, `geometry` and `caption_blocks` retain the owning source occurrence.

Charts appear in `doc.charts`, `doc.iter_charts()` and rich JSON as `type="chart"`.
`doc.tables` / `iter_tables()` contain document tables only. This changes previous
API counts and JSON v2 node kinds, which exposed chart caches as tables.
Text/Markdown exports and legacy JSON deliberately project supported chart caches
through `converters/charts.py`; their labels and generated rows are export
content, never source-model nodes. Exporting does not mutate the source model.
Incomplete caches remain available on `Chart.data` with partial diagnostics;
no missing values or formula results are invented.

## `ImageRef`

::: openhanji.document.ImageRef

### Binary extraction

By default, `openhanji.open()` **skips all binary reads** from `BinData/`.
Every `ImageRef` in the document has `data=None` and `format=None` in
the default path — the structural position, caption, and dimensions are
preserved, but no zip decompression happens.

Pass `with_images=True` to read and attach the binaries:

```python
doc = openhanji.open("document.hwpx", with_images=True)
for img in doc.images:
    print(img.format, len(img.data))   # e.g. "png", 42318
```

When `with_images=True`:

- `data` holds the raw bytes.
- `format` is the lower-cased extension of the binary part filename
  (`"png"`, `"jpg"`, `"bmp"`, etc.).

When the `binaryItemIDRef` can't be resolved (missing binary part),
`ImageRef` still appears at the correct position with `data=None` and
`format=None` even in `with_images=True` mode.

### JSON serialisation

`data` is base64-encoded inline when present, or `null` in the default
(placeholder) path. The default JSON output is compact; passing
`with_images=True` and then serialising an image-heavy document can
produce very large output.

### Markdown rendering

When `data` and `format` are both present, the Markdown converter
emits a base64 data URI:

```markdown
![caption](data:image/png;base64,iVBORw0KGgoAAA…)
```

Otherwise (the default) it emits a placeholder:

```markdown
![caption](image_0)
```

The placeholder name is `image_{image_seq}`, unique across the
document. Downstream tooling can substitute real paths at these
anchors.

---

## `Metadata`

::: openhanji.document.Metadata

### Field provenance

Metadata is sourced from two places inside the HWPX zip, with
different reliability:

- **`title`** — `<opf:title>` in `content.hpf`; falls back to
  `<dc:title>` in `header.xml`.
- **`author`** — `<opf:meta name="creator">` in `content.hpf`; falls
  back to `<dc:creator>` in `header.xml`. Often the OS username rather
  than a display name when the user never configured one.
- **`subject`** — `<opf:meta name="subject">` in `content.hpf`; falls
  back to `<dc:subject>` in `header.xml`.
- **`created_at`, `modified_at`** — `<opf:meta name="CreatedDate/ModifiedDate">`
  in `content.hpf`. Reliably present in HWPX files.
- **`keywords`** — `<opf:meta name="keyword">` in `content.hpf`, split
  on commas and newlines. Both separators appear in HWPX files.
- **`page_count`** — populated from `content.hpf` when present; `None` otherwise.

---

## `ParagraphStyle`

::: openhanji.document.ParagraphStyle

A string enum. The `.value` is the canonical wire format used in JSON
output:

| Member            | `.value`           | Markdown            | Notes                          |
| ----------------- | ------------------ | ------------------- | ------------------------------ |
| `HEADING1`–`HEADING6` | `"HEADING1"` … | `#` … `######`      | `level` mirrors the depth.     |
| `BODY`            | `"BODY"`           | (paragraph as-is)   | The default.                   |
| `LIST_UNORDERED`  | `"LIST_UNORDERED"` | `- text`            | `level` controls indentation.  |
| `LIST_ORDERED`    | `"LIST_ORDERED"`   | `1. text`           | All ordered items emit `1.`.   |

The "all ordered items emit `1.`" behaviour is deliberate — Markdown
auto-numbers regardless of the literal digit, and using `1.` for
every line keeps source diffs stable when items are reordered.

### Heading detection

The default `structural` mode uses explicit outline/heading metadata. Font face,
size, boldness, style names and style-ID substrings do not classify content.
Stored formatting and `style_name` remain available independently.

`auto` remains accepted as a deprecated alias of `structural` and emits a
`DeprecationWarning`; it no longer applies heuristics. `none` suppresses heading
classification while preserving explicit list metadata. This changes previously
inferred headings and their Markdown prefixes; source text and formatting remain.

### Source formatting references

Paragraphs and runs expose optional `formatting` dictionaries in the Python API
and schema 2 JSON. `source` identifies the header part or `DocInfo`;
`character_shape_id`, `paragraph_shape_id` and `style_id` retain source IDs.
The first selected section carries `formatting_definition` annotations: HWPX
definitions retain XML, attributes and a source location; HWP definitions retain
record tags, table indexes, source locations and exact payload hex. HWP font-face
record indexes are document-wide; the retained ID-mapping record determines
language-specific ranges. These definitions preserve fields outside the decoded
formatting subset. They do not reconstruct historical formatting or rendered
appearance. Missing/conflicting HWPX references are diagnosed; strict parsing
rejects them. Schema 1 exports retain their existing formatting subset.

Other native HWP `DocInfo` records retain their source tag, nesting level,
location and payload hex in `native_record` section annotations. Unknown
subtrees retain each record in source order. This is opaque record retention,
including any unimplemented history records, without assigning undocumented
author or revision semantics. The retained representations consume the same
finite metadata budget as formatting definitions.

### Source numbering in readable exports

`doc.to_text(numbering="source")` and `doc.to_markdown(numbering="source")`
use resolved source numbering annotations. The default `"generic"` keeps plain
text unnumbered and uses generic Markdown list syntax. Source mode emits each
resolved label once per source paragraph, including empty numbered table
parents. It omits unresolved labels and suppresses generic ordered-list
substitutes. Revision-bearing documents retain their source counters as
annotations but do not apply them to readable projections: counter behavior
under revision filtering is not established. Source nodes and JSON remain
unchanged. Generic Markdown omits markers for empty text paragraphs.
