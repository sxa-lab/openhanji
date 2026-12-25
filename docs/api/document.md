# Document model

The document model uses dataclasses. Composite nodes expose `to_dict()` for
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
selected section. Source links alone do not apply historical formatting.
The stored shape identifiers follow [Hancom's change model](https://github.com/hancom-io/hwpx-owpml-model/blob/1453388472c703a4b299a0834f425cdac16644b9/OWPML/Class/Head/trackchange.cpp).

HWP `native_record` annotations keep exact `DocInfo` payloads. Decoded
change/author record prefixes additionally expose `revision_id` and `revision_metadata`:
change kind, calendar components, stored author ID and available author/formatting
source references. The supported marked-author layout exposes `mark`.
Text insertions and deletions require resolved author records and validated
ranges for complete extraction. Unrecognized record layouts, missing history
streams and changes without verified ranges produce diagnostics.
Supported 30-byte character and paragraph changes link to zero-based shape
references in the same document. `shape_reference_raw` preserves the stored ID.
Missing prior shapes and incomplete snapshot coverage produce diagnostics. Unknown fields
remain raw. Calendar components have no inferred time zone, and these links do
not establish author history. Supported prior formatting is projected separately.

For HWP sections whose revision ranges and owners pass validation, the adapter reads `ViewText`
and retains source text, tables, pictures, comment bodies and formatting ranges.
Schema 2 preserves source ownership and annotations. Schema 1 omits rich metadata
and projects notes and supported chart caches into readable content.
`to_text(revision_view="final" |
"original" | "all")` and `to_markdown()` project insertion/deletion ranges without
changing source nodes. The default is `"final"`.

Within an open HWPX revision, an immediately repeated end marker for the
same closed range leaves the outer range active. This requires matching
identifiers and no intervening text, object or paragraph break.

For a resolved character-formatting change, `Run.revision.formatting` retains the prior
supported run properties, character-shape ID and change source reference.
The original view applies that snapshot; final/all retain current formatting.
HWPX runs sharing a change ID require consistent decoded character properties in
nonempty text runs and resolved prior shapes for every reference. Empty text runs do not
conflict with visible text. Conflicting properties or unsupported controls keep the
shared change uninterpreted.
HWP character snapshots support body, table-cell, footnote, endnote, header, footer and
rectangle-, ellipse-, arc- and polygon-text paragraphs. A character range may
include its final paragraph terminator. In both formats, text revisions determine which
text survives before the original view applies its character formatting.
A matched memo field within a formatting range keeps its own comment body
separate from the surrounding text. A zero-ID character range
on the terminator is retained as unassigned metadata. In formatting-only
histories, a zero-ID range covering all paragraph text, with or without its
terminator, retains its offsets and reports a diagnostic. It supplies no
prior formatting. Independently verified changes in other paragraphs still
apply. Other covered controls remain uninterpreted.
A resolved paragraph-shape change retains a `formatting_revision` section
annotation with its prior alignment and paragraph-shape ID; original views apply
it when numbering properties agree. All six stored alignment modes are accepted.
HWP represents both distribution modes as `distribute`; the original shape
definition preserves their distinct flags. A plain-to-first-level-numbered
change with a resolved prior paragraph shape also retains the prior `BODY` kind and level zero, so its original view
removes the added list formatting. HWP paragraph-shape snapshots use the validated
body, cell, note, header, footer and drawing-text owner paths. Shared HWP
character-change IDs require supported snapshots for every content range; their
current shapes may differ. Shared paragraph-change IDs in both formats additionally require
alignment-only prior properties. Incomplete coverage or conflicting shapes leave
the whole group uninterpreted. Multiple HWP content-formatting ranges in one
paragraph and other unverified historical properties remain uninterpreted.
Spacing and other properties remain in the referenced stored definitions.

HWP run ranges carry `kind`, `change_id`, `source_ref` and half-open UTF-16
`start`/`end` positions. Whole-object annotations refer to their owned source nodes;
paragraph terminators support joins only within the same source owner. Empty HWP
paragraphs may store an implicit terminator through their declared character count.
Exact `PARA_RANGE_TAG` payloads and decoded coordinates remain in
`native_range_record` annotations, including formatting-only ranges. HWPX marker
IDs and time zones are never invented. The HWP `hide` flag is retained separately;
readable final/original projections follow insertion/deletion kind.

An HWP history section is selected after its ranges and paragraph owners validate.
Ordinary paragraph markers retain their UTF-16 offsets separately from tracked edits.
Unknown kinds/owners, conflicting merged flags, unresolved references, control coverage beyond recognized
whole-object slots and invalid endpoints keep `BodyText` with a specific diagnostic.
Range metadata is charged incrementally before hexadecimal payloads and decoded
range lists grow. Discarded unsupported-history metadata does not consume the
`BodyText` fallback budget; already-read source bytes remain charged.
Resource-limit and cancellation failures propagate. HWP tracking remains partial;
strict parsing rejects its unimplemented fields. Revision-dependent numbering follows
the [source-numbering limits](#source-numbering-in-readable-exports).

Matched HWPX ranges also cover whole pictures. A following paragraph's stored
`merged` flag confirms deletion of the preceding break when that preceding paragraph
has a validated deletion scope. The boundary retains `next_merged` and its source
reference without assigning an invented change ID. Standalone flags, invalid scopes,
other owners and structural barriers do not enable joins. Historical paragraph-boundary
encodings remain format-specific; no historical layout is reconstructed.

### Source geometry

`Drawing.geometry` and `ImageRef.geometry` expose available local sizes, offsets,
crop bounds, rotation in degrees, flip flags, anchor references and affine matrix
coefficients. Lengths use HWPUNIT (100 units per point). Group offsets are local;
these fields do not establish page coordinates or reproduce rendered placement.
Matrices retain source order and six row-major coefficients; they are not composed.

Schema 2 includes geometry; schema 1 omits these geometry fields. HWPX unsigned coordinate
spellings are retained and identified by `unsigned_coordinates`, without guessing
negative placement. Invalid fields remain under `unparsed` with partial/strict
diagnostics. Missing fields do not inherit guessed values from a parent group.

HWP line definitions retain signed `start` and `end` coordinate pairs and the
stored `line_flags` value. The documented 18-byte record and the observed
20-byte layout with a zero suffix are supported; other extensions retain raw
records with diagnostics. HWPX `startPt` and `endPt` use the same coordinate keys.
These points are local source values; direction flags and transforms are not
applied to them.

HWP arcs with a type-zero 25-byte definition expose `center`, `axis1` and
`axis2`. The first byte is the stored arc type; the following signed coordinate
pairs agree with the corresponding HWPX `center`, `ax1` and `ax2` elements in
project-authored originals. Other types, lengths and inconsistent text-list boundaries retain raw
records with diagnostics and are rejected in strict mode. No arc angles or
rendered paths are calculated.

Rectangle corners use `point0` through `point3` in stored order. HWP decodes the
33-byte rectangle definition and retains its raw record, including the corner
curvature byte. Extended or duplicate definitions keep their raw records and
produce diagnostics; strict mode rejects them. HWPX uses the corresponding
`pt0` through `pt3` elements.

HWP ellipse definitions with the documented 60-byte layout expose
`center`, `axis1`, `axis2`, `start1`, `end1`, `start2` and `end2` as stored signed
coordinate pairs in `Drawing.geometry`. HWPX exposes the corresponding direct
point elements using the same keys. These local points remain separate from
stored display dimensions and anchor offsets; no ellipse rendering or matrix
composition is performed. HWP source records remain available.

HWP ellipse and arc text lists require one header, a matching signed 32-bit
paragraph count and paragraphs before the corresponding shape definition. Their paragraphs belong to
`Drawing.children` and participate in paragraph APIs and readable exports.
An ellipse or arc with a supported definition and text has kind `textbox`; one
without text has kind `shape`.
Ellipse arc flags, extended definitions and unknown children retain an unsupported member
with diagnostics. A text list that satisfies the header, paragraph-count and ordering checks can still expose
text from such a member. Missing, duplicate, truncated or inconsistent list
boundaries keep the text raw. Memo-number checks use the same ownership rule.
Ellipse, arc and polygon comments resolve their separate bodies by memo number
and retain the corresponding shape as their anchor owner.

Stored HWP text-revision ranges inside validated ellipse, arc and polygon text lists
support the final/original/all views. Invalid list counts or ordering disable
history interpretation for the section; the stored `BodyText` and diagnostics
remain available. Revision boundaries do not join different drawing owners.

Validated HWP polygon text lists retain their paragraphs in `Drawing.children`,
with one list header, a matching paragraph count and paragraphs before the
polygon definition. `geometry.points` retains the ordered local coordinate pairs.
HWP requires a signed 32-bit count, exactly that many interleaved x/y pairs and
a four-byte zero suffix. Other lengths, nonzero suffixes and inconsistent text
lists retain raw records with diagnostics and are rejected in strict mode.
HWPX uses the direct `pt` elements; a missing or invalid coordinate leaves the
whole point sequence unparsed. Closing points are retained as stored; no path
closure or rendered shape is inferred. Caption blocks remain separate from the owned text.
Polygon point metadata consumes `ResourceLimits.document_bytes` as it is decoded;
the budget is cumulative across selected sections.

### Body ordering

Charts retain source identity in `Chart.data`, including sparse cache points,
category levels, formulas, source properties and explicit workbook relationships.
Incomplete caches remain on chart nodes with partial diagnostics. External
workbook targets are recorded without fetching or evaluating them. Malformed
relationship XML preserves available caches by default and fails in strict mode.
HWP charts support recognized embedded `OOXMLChartContents` and legacy
`Contents`/VtDataGrid archives; other layouts remain opaque. Original OLE bytes
and source references remain available through resource extraction.

`doc.blocks` is a flat, **ordered** list of `Paragraph`, `Table`,
`Chart` and `ImageRef` nodes across all sections, in document order. This is
the public property converters use to iterate the document.

The view traverses drawing wrappers but does not descend into table cells.
`blocks` holds document-level items. Tables and images nested
inside table cells are stored on `Cell.blocks` and do **not** appear
in `doc.blocks`, `doc.tables`, or `doc.images`. Use `cell.blocks` (or
`cell.tables` / `cell.images`) for nested traversal.

### Headers and footers

`doc.headers` and `doc.footers` are `list[Paragraph | Table | ImageRef | Chart]`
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

Schema 1 output shapes are controlled by `mode`:

The `mode` parameter is typed as `JsonMode = Literal["flat", "structured"]`
(importable from `openhanji.document`). Any other value raises `ValueError`
before serialisation begins.

**`mode="flat"` (default)** — single flat `"body"` list, best for RAG/NLP:

```json
{
  "metadata": {
    "title": null,
    "author": null,
    "created_at": null,
    "modified_at": null,
    "page_count": null,
    "subject": null,
    "keywords": []
  },
  "body": [
    {
      "type": "paragraph",
      "index": 0,
      "style": "BODY",
      "level": 0,
      "text": "Example",
      "runs": []
    }
  ]
}
```

**`mode="structured"`** — one object per source section, preserves section
boundaries and per-section headers/footers:

```json
{
  "metadata": {
    "title": null,
    "author": null,
    "created_at": null,
    "modified_at": null,
    "page_count": null,
    "subject": null,
    "keywords": []
  },
  "sections": [
    {
      "index": 0,
      "source_path": null,
      "blocks": [
        {
          "type": "paragraph",
          "index": 0,
          "style": "BODY",
          "level": 0,
          "text": "Example",
          "runs": []
        }
      ]
    }
  ]
}
```

In schema 1, unloaded image payloads are represented as `"data": null`. Pass `with_images=True` to `openhanji.open()` to get
base64-inlined binaries instead.

### `to_markdown()` / `to_text()`

Revision-aware document methods using [`openhanji.converters.markdown.to_markdown`](converters.md#to_markdown)
and [`openhanji.converters.text.to_text`](converters.md#to_text).
See the [converters page](converters.md) for the full rendering rules.

---

## `Section`

::: openhanji.document.Section

A `Section` represents one HWPX section part or HWP section stream.
It stores body blocks and the source header/footer regions, not rendered pages.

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

`source_path` identifies the source part, such as `"Contents/section0.xml"`
or `"BodyText/Section0"`. It is `None`
when the `Section` was constructed directly (e.g. in tests via
`Document(body=[...])`).

---

## `Paragraph`

::: openhanji.document.Paragraph

### Field semantics

- **`text`** — the exact concatenation of all run texts, including any
  leading or trailing whitespace the source encodes as indentation.
  When runs are present, `para.text == "".join(r.text for r in para.runs)`.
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
- **`index`** — source block occurrence index. Values can have gaps and are
  not persistent identifiers.
- **`align`** — resolved stored alignment, such as HWPX `"CENTER"` or
  HWP `"center"`. HWPX retains the source spelling. `None` when unavailable.
- **`style_name`** — name resolved from HWPX `header.xml` or HWP
  `DocInfo` style records (e.g. `"본문"`, `"개요1"`). `None` when unresolved.

### JSON serialisation

`align` and `style_name` are **omitted** when `None`. `runs` is always
emitted (possibly as `[]`). The `type: "paragraph"` discriminator
identifies the node when reading back from JSON.

---

## `Run`

::: openhanji.document.Run

### Field semantics

A `Run` is a contiguous span of text within a paragraph that shares
character formatting. Adjacent runs can have identical formatting; source and
semantic boundaries can keep them separate.

- **`text`** — the literal characters. Contains newlines where the
  source has `<hp:lineBreak>` and spaces for `<hp:tab>` /
  `<hp:nbSpace>` / `<hp:fwSpace>`.
- **`bold`**, **`italic`**, **`underline`** — character flags. Defaults
  to `False`. Underline is preserved in the model and JSON but only
  rendered in HTML output (Markdown has no native underline syntax).
- **`font_size`** — points, as a float; `None` when unavailable or unresolved.
- **`color`** — source color string, e.g. `"#FF0000"`; `None` when unavailable
  or unresolved. The parser does not normalise to
  lowercase or validate the hex.
- **`font_face`** — font face resolved from stored character-shape and font
  references. `None` when unavailable or unresolved.
- **`href`** — URL string when the run is inside a `HYPERLINK` field
  span (`fieldBegin[type=HYPERLINK]`). `None` for all other runs.
  Populated from explicit `Path` targets or supported `Command` encodings,
  including same-document bookmarks. Present in JSON
  output only when set; renders as `[text](url)` in Markdown and
  `<a href="...">` in HTML table cells.

### JSON serialisation is sparse

Default-valued fields are dropped from `to_dict()` output. A run with
no formatting serialises as just `{"text": "..."}`.

```python
>>> Run(text="hello").to_dict()
{'text': 'hello'}
>>> Run(text="hello", bold=True, font_size=14.0).to_dict()
{'text': 'hello', 'bold': True, 'font_size': 14.0}
```

### Markdown rendering

See [run-level formatting](converters.md#run-level-formatting) for emphasis,
hyperlinks and underline handling.

Run rendering preserves formatting, hyperlinks, semantic markers and owned
content. Plain paragraphs use escaped `paragraph.text`.

Source numbering exports support decimal, Latin, circled, Hangul, Roman and
Chinese numeral forms from the documented HWP/HWPX number-shape enumeration.
Cyclic alphabets and symbols wrap according to independently recorded Hancom
labels. Roman forms repeat after 999; Korean/Chinese spoken forms repeat after
99, as specified in [Hancom's paragraph-numbering help](https://help.hancom.com/hoffice130/ko-KR/Hwp/format/numberbullet/numberbullet(format).htm).
The stored counter remains unchanged by display rollover. A nonempty format
without a caret repeats its literal text. [Caret references](https://help.hancom.com/hoffice130_assistant/ko-KR/Hwp/format/numberbullet/numberbullet(form).htm) consume one code:
`^10` means level one followed by literal `0`; `^:` references level ten.
`^n` expands the decimal counters from level one through the current level,
joined by dots; `^N` adds a trailing dot, as defined in
[HWP 5.0 revision 1.3](https://cdn.hancom.com/link/docs/한글문서파일형식_5.0_revision1.3.pdf).
Path counters remain decimal when ancestor levels use other supported number
shapes or empty templates. Unknown number shapes and caret codes remain unresolved.
Stored levels 8–10 are recognized in the HWP 5.1 extended paragraph properties
and HWPX HWPML 2016 heading cases, including the HWP `^:` level-ten placeholder.
An empty source format resolves to an empty label while retaining its counter.
Fully resolved character and paragraph alignment history preserves stored source
labels in every revision view when the prior and current numbering properties
agree. HWP requires validated formatting-only ranges and matching DocInfo
definitions; HWPX requires matching formatting-change references. Incomplete
snapshot coverage, text revisions and numbering-changing paragraph revisions follow the
[source-numbering limits](#source-numbering-in-readable-exports).

### Special run content

HWP/HWPX memo field starts retain comment blocks in `Run.children`. Recursive
traversal and schema 2 JSON expose them; body text and Markdown omit comment bodies.
`Document.iter_comments()` yields source annotations with `comment_id`, available
`author`, optional `parent_id`, `thread_status`, owned `blocks` and a readable
`text` projection. Raw field parameters/instructions remain available through
`iter_fields()` and semantic runs.
HWP field starts expose `name` from a flat field-name parameter
set with IDs `0x021B` and `0x4000`, one string value and no trailing bytes; other child-record variants retain their raw records and diagnostics. HWP non-memo field headers accept the four zero extension bytes emitted by hwplib and retained in the source payload; other trailing bytes remain unsupported.

Unique endpoints within one source region link through `anchor_status`,
`anchor_end_source` and `anchor_end_ref`. Explicit HWP `MemoExtended` records and
HWPX `memoExtended.xml` entries establish region-local parent links. Root comments
have `thread_status="root"`; resolved replies include `parent_source` and
`parent_ref`. Missing, duplicate, cyclic, excessively deep or cross-owner links
remain unresolved and produce partial/strict diagnostics. An unsupported extended
part makes thread status `unavailable`; no roots are inferred from incomplete data.
Duplicate IDs are checked across parsed sections when section iteration is exhausted.
Relationships whose reply is outside the selected sections are validated only when
all sections are parsed. Reply depth counts parent links to a root, using the configured depth budget in both formats. Resolution is independent of stored comment order; over-budget replies retain their explicit parent IDs without claiming resolved parent references.

The HWP parser recognizes the `MEMO` command layout, matching
memo body numbers and explicit numbered endpoints in section paragraphs,
table cells and supported rectangle, ellipse, arc and polygon text lists.
Cell anchors retain distinct source owners even when bodies are
stored alongside section paragraphs. Author values stored in the command, including empty
names, are retained. Duplicate-number checks include parsed notes, captions,
text boxes, ellipse/arc/polygon text lists with matching header and paragraph counts, headers and footers. Headers/footers parsed without inline anchors
still compete for bodies; unparsed unanchored notes/drawings remain opaque.
Other nested HWP anchors have unresolved ownership and
cannot claim those bodies or establish cross-region replies. Unclaimed HWP memo bodies
retain their records with a diagnostic. Other HWP field variants remain
unsupported. These are stored source relationships, not visual anchor ranges or
historical author reconstruction. HWP comment metadata is charged when fields
are created, with a final adjustment for resolved anchors and reply metadata.
Metadata-limit failures propagate and do not preserve state across parser reuse.

Notes retain their bodies in semantic `Run.children`; the source run's text is
empty. Readable exports insert note labels at the reference point. Equations
retain stored HWP/HWPX equation expressions and their semantic language without evaluating
or converting them. Drawing text belongs to `Drawing.children`. Source paragraph
text does not acquire synthetic note labels or drawing text.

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

A table uses GFM pipe syntax only when its first row has cells,
`header_rows` is `None` or `(0,)`, and all caption blocks are paragraphs.
Every cell must also satisfy all of:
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

Recognized version-6 legacy archives with nonzero collection headers retain
`stored_grid`: `rows`, `columns`, opaque `collection_header`, a half-open byte
`offset`/`end_offset` in the `Contents` stream, and row-major `cells`. Each cell
retains zero-based `row`/`column`, `object_id` (`None` for a null slot),
`storage_type`, decoded `value`, its byte span and exact `payload_hex`.
The header's meaning and series orientation are unresolved: these charts keep
`series=[]`, `supported=False` and a partial diagnostic. Text/Markdown do not
turn raw cells into guessed series or tables. Strict mode rejects the incomplete
cache. Preferred `OOXMLChartContents` remains authoritative when present;
other archive versions, duplicate object references and unknown typed cells
remain unsupported. Raw formatting/presentation is not inferred from this grid.

Charts appear in `doc.charts`, `doc.iter_charts()` and rich JSON as `type="chart"`.
`doc.tables` / `iter_tables()` contain document tables only.
Text/Markdown exports and JSON schema 1 deliberately project supported chart caches
through `converters/charts.py`; their labels and generated rows are export
content, never source-model nodes. Exporting does not mutate the source model.
Incomplete caches remain available on `Chart.data` with partial diagnostics;
no missing values or formula results are invented.

## `ImageRef`

::: openhanji.document.ImageRef

### Binary extraction

By default, image payloads are not loaded (`data=None`). Image nodes retain
available captions, dimensions and source references. HWP can retain the
declared image format without loading bytes; HWPX resolves `format` when loading
the resource. Chart and metadata extraction may read binary parts.

Pass `with_images=True` to read and attach the binaries:

```python
doc = openhanji.open("document.hwpx", with_images=True)
for img in doc.images:
    print(img.format, len(img.data) if img.data is not None else None)
```

For a resolved image payload:

- `data` holds the raw bytes.
- `format` identifies the source image extension (`"png"`, `"jpg"`, `"bmp"`, etc.).

With `with_images=True`, an unresolved HWPX image reference retains a placeholder
with `data=None`, `format=None` and a diagnostic in default mode; strict mode
raises `CorruptedFileError`. A missing HWP image stream retains the
available declared format and a diagnostic in default mode; strict mode raises
`UnknownRecordError`.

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

HWPX metadata is read from `header.xml` first. OPF metadata in `content.hpf`
fills missing title, author and subject values and supplies available dates,
keywords and page count. Keywords are split on commas and newlines. Fields can
be absent; author values are stored source strings, not verified identities.
HWP metadata comes from supported summary-information properties.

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
| `LIST_ORDERED`    | `"LIST_ORDERED"`   | `1. text`           | Generic numbering mode.   |

Use `numbering="source"` to export resolved stored labels instead of generic list markers.

### Heading detection

The default `structural` mode uses explicit outline/heading metadata. Font face,
size, boldness, style names and style-ID substrings do not classify content.
Stored formatting and `style_name` remain available independently.

`auto` is an alias of `structural`.
`none` suppresses heading classification while preserving explicit list metadata.

### Source formatting references

Paragraphs and runs expose optional `formatting` dictionaries in the Python API
and schema 2 JSON. `source` identifies the header part or `DocInfo`;
`character_shape_id`, `paragraph_shape_id` and `style_id` retain source IDs.
HWP bulleted paragraphs retain `bullet_id` in their formatting. Numbering
annotations preserve a stored `definition_id` of `"0"` even when unresolved.
Shape IDs are local to a file; a vendor resave may renumber definitions.
The first selected section carries `formatting_definition` annotations: HWPX
definitions retain XML, attributes and a source location; HWP definitions retain
record tags, table indexes, source locations and exact payload hex. HWP font-face
record indexes are document-wide; the retained ID-mapping record determines
language-specific ranges. These definitions preserve fields outside the decoded
formatting subset. Historical projections use only the
[supported snapshots](#revision-source-annotations); rendered appearance is not
reconstructed. Missing/conflicting HWPX references are diagnosed; strict parsing
rejects them. Schema 1 exports retain their existing formatting subset.

Other HWP `DocInfo` records retain their source tag, nesting level,
location and payload hex in `native_record` section annotations. Unknown
subtrees retain each record in source order. Decoded revision-record prefixes and
source references are described under [revision source annotations](#revision-source-annotations);
remaining fields and unknown history records stay opaque. The retained representations consume the same
finite metadata budget as formatting definitions.

### Source numbering in readable exports

`doc.to_text(numbering="source")` and `doc.to_markdown(numbering="source")`
use resolved source numbering annotations. The default `"generic"` keeps plain
text unnumbered and uses generic Markdown list syntax. Source mode emits each
resolved label once per source paragraph, including empty numbered table
parents. It omits unresolved labels and suppresses generic ordered-list
substitutes. Explicit numbered-list definitions confined to one footnote, endnote,
rectangle, ellipse, arc or polygon text owner are supported. Drawing lists retain their own stored
starts and paragraph order. Definitions shared between these owners or with the
body, implicit zero references and drawing outline counters remain unresolved.
An HWP outline that refers to a missing nonzero numbering definition produces
a diagnostic in default mode and raises `UnknownRecordError` in strict mode.

For a continuous single-level decimal list with one definition and one validated
whole-item deletion, final/original views number the surviving items. A single
added first-level list item in an otherwise plain, flat section can also retain
its final source label and omit it in the original view: HWP requires a
resolved decimal start; HWPX uses its resolved current label. Additional list
items, other active revisions and nested owners disable this counter projection.
Other revision-dependent counters remain unresolved, including mixed text changes,
multiple definitions and nested owners. The all view does not reconstruct
revision-dependent labels. Source nodes and JSON remain unchanged. Generic
Markdown omits markers for empty text paragraphs.
