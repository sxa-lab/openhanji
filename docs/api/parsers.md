# Parsers

The parser layer turns a file on disk into a [`Document`](document.md#document).

For most users, [`openhanji.open()`](openhanji.md#open) is all you need —
it dispatches to the correct parser and returns the document. The
classes here are documented for contributors and embedders who need
to drive format-specific parsing directly. Use the public input pipeline for
bytes and borrowed streams.

## `BaseParser`

::: openhanji.parsers.base.BaseParser

The ABC for all format-specific parsers. The contract is intentionally
narrow:

- `__init__(self, strict: bool = False, with_images: bool = False, heading_detection: str = "structural")` —
  accepts the strict, with_images, and heading_detection flags.
- `parse(self, path: pathlib.Path) -> Document` — parses the file at
  `path` and returns a `Document`. Must raise an
  [`OpenHanjiError`](exceptions.md#openhanjierror) subclass on
  parsing failure. See [exceptions](exceptions.md) for public error handling.

`strict`, `with_images`, and `heading_detection` are stored on `self`
and read by subclasses. `with_images=False` (the default) avoids loading
image payloads. `heading_detection` is typed as
`HeadingDetection = Literal["auto", "structural", "none"]`
(importable from `openhanji.parsers.base`). Validation happens in
`openhanji.open()` before the parser is instantiated.

### Adding a new parser

1. Subclass `BaseParser`.
2. Implement `iter_sections(path, *, section_indices=None)` for streaming and
   `parse(path)` for eager extraction. Expose `metadata` and `report` during iteration.
3. Add signature detection in `inputs.py` and parser construction in
   `streaming.py:_make_parser`, including resource limits and cancellation.

The `.hwp` parser implements the same interface.

---

## `HwpxParser`

::: openhanji.parsers.hwpx.HwpxParser

The HWPX implementation. Opens the HWPX as a zip, indexes
`header.xml`, then walks sections in package-spine order when available, falling back to
`section*.xml` numeric order
(`section0.xml`, `section1.xml`, …, **not** lexicographic, so
`section10.xml` comes after `section9.xml`).

### Pipeline

1. **Open the zip.** Raise [`CorruptedFileError`](exceptions.md#corruptedfileerror)
   if the file is not a valid zip or required parts are missing.
2. **Read `header.xml`** for initial title, author and subject values.
   It also supplies the [`HeaderIndex`](#headerindex): fonts, character and
   paragraph shapes, styles, numbering and revision/author source records.
3. **Read `content.hpf`** for OPF metadata. It fills missing title, author and
   subject values and supplies dates and keywords. Existing header values retain
   precedence in the current parser.
4. **Walk sections** in package-spine order, with numeric filename fallback. For each `<hp:p>`, build
   `Paragraph` and `Run` objects, attach character formatting from the
   `charPr` index, and resolve paragraph style/alignment from the
   `paraPr` and styles indices. Explicit `hh:heading` or `outlineLevel`
   metadata determines headings. Font properties, style names and style-ID
   substrings do not classify paragraphs.
5. **Inline tables and images.** OWPML allows `<hp:tbl>` and
   `<hp:pic>` to appear inline inside `<hp:p><hp:run>`. The walker
   emits `Table` / `ImageRef` blocks at their source positions within the
   current owner.
6. **Extract headers and footers.** `ctrl > header` / `ctrl > footer`
   elements are walked for their `subList > p` paragraphs. Header and
   footer paragraphs are stored per-section on `Section.headers` /
   `Section.footers`; `Document.headers` / `Document.footers` flatten
   across all sections.
7. **Resolve image binaries** via `binaryItemIDRef` and the resource index while
   parsing section content. Image nodes retain references and geometry without
   loading payload bytes when `with_images=False`.
8. **Yield one `Section` per selected section part**, storing blocks,
   headers, footers, section index, source path and annotations. Eager `parse()`
   collects these sections into a `Document`; streaming exposes section events.

### Skip lists

Two sets control text traversal:

- **`_SKIP_TAGS`** — elements excluded from generic text descent, including
  layout data, shape references and field markers. Dedicated handlers decode
  their source properties or semantics separately.
- **`_SPACE_TAGS`** — text controls that contribute a single space
  (`tab`, `nbSpace`, `fwSpace`).

`ctrl` elements handle headers, footers, hyperlink fields, notes and stored
automatic numbers. Drawing/text-box sublists use the same structured traversal
as table cells, with independent hyperlink scope.

HWPX `Run.semantic` retains the XML location in `source_ref` for these controls.

| Type | Stored values |
| --- | --- |
| `page_number_restart` | `number` from a positive `newNum` page restart. |
| `bookmark` | `name` at the bookmark’s position in its paragraph. |
| `header_declaration` | `header_id` and `apply_page_type` for empty odd/even headers in table cells. |

These controls add no visible text. Page restarts do not affect list counters.

### Source numbering annotations

HWP and HWPX section annotations with `type="numbering"` retain the owning source
paragraph (XML location or HWP record context), definition ID, zero-based source level and `label_basis="source"`.
For supported source-numbering patterns, `status="resolved"` includes
`counter`, `format`, `num_format` and `label`. Counters are per definition;
outline counters continue across sections unless the source requests a restart.
Empty numbered paragraphs count before their table cells.

These annotations describe source order, not renumbered final/original revision
views. Missing preceding sections, ambiguous definitions, revisions, unverified
owners and unsupported formats produce explicit unresolved statuses without a
label. Schema 2 includes these annotations; readable exports use resolved labels
when `numbering="source"`. Supported revision views can project labels separately
under the [source-numbering limits](document.md#source-numbering-in-readable-exports).
Label generation obeys text limits and cancellation.

### Strict mode behaviour

Recognized unsupported objects and field semantics warn in default mode and
raise `UnknownRecordError` in strict mode. Unknown wrappers are traversed.
Malformed section XML raises `CorruptedFileError` in both modes. Resource limits and DTD rejection apply in both
modes. See [format support](../formats.md) for exact coverage and limits.

---

## `HwpParser`

::: openhanji.parsers.hwp.HwpParser

Reads HWP 5.x OLE streams, including supported distribution-document streams.
`DocInfo` supplies formatting and source definitions; section streams supply
paragraphs, tables, controls and owned content. Validated tracked sections can
use `ViewText`; unsupported history retains `BodyText` with diagnostics.

Embedded images are optional. Revisions, comments, numbering, drawings and legacy
charts have format-specific limits; see [format support](../formats.md).
HWP 3.x and recognized unsupported protection modes are rejected.

HWP compressed streams use raw DEFLATE, optionally followed by an eight-byte
CRC32/uncompressed-size footer. A nonzero CRC32 must match the decoded data.
The [hwplib footer](https://github.com/neolord0/hwplib/blob/f59018d8e31acb285e180f00f5637ae36532df16/src/main/java/kr/dogfoot/hwplib/util/binary/Compressor.java)
stores zero instead of a checksum; the decoded size must still match.
Nonzero checksums, stream termination, byte limits and trailing-data checks remain
enforced for document records and extracted binary resources.

Distribution streams also accept separate block-aligned CRC32 and size fields
or a contiguous CRC32 and size followed by one zero byte. Both layouts require
matching checksums and sizes.

### HWP records

`Section.annotations` and schema 2 retain the following source data.

| Record | Stored values |
| --- | --- |
| Document settings | `track_change_flags` holds the flag word from a 1,032-byte tracking record. `memo_shape` holds the width, line settings and colors of a 22-byte memo definition. Its final four bytes are stored as an unsigned integer in `trailing_word_raw`. Both retain the complete payload. |
| `control_data` | Bookmark names or typed parameter sets, with references to the control and its data record. Embedded commands remain data. |
| `paragraph_range` | Stored UTF-16 offsets, kind and low 24 data bits for zero tags and kind 2. These markers do not select a revision view. |
| `image_description` | The picture control’s description and image reference. Only caption blocks supply readable captions. |
| `master_page` | Text dimensions and reference masks. A single line drawing also retains its source reference, endpoints and transforms in `line`. |

`Run.semantic` retains title marks, composed-character properties and checkbox
properties. Readable exports include the stored characters and checkbox captions.
A checkbox value does not generate a check mark.

HWP hyperlink fields expose stored targets through `Document.iter_fields()` and
schema 2. A web host without a scheme has `target.kind = "web"` and `target.host`.
An outline link has `target.kind = "outline"` and `target.instance_id`. After
all sections are read, a unique outline paragraph supplies `target.source_ref`.
When streaming, exhaust the iterator before reading resolved references.
Partial section selections retain the instance ID without resolving the target.
Both forms retain display text without generating a URL.

Missing or ambiguous targets, unresolved bullet references and mismatched memo
endpoints produce diagnostics.

## Internal helpers

These are not public API — their signatures may change without a
major version bump. Documented here for contributors.

### `HeaderIndex`

::: openhanji.parsers.hwpx.HeaderIndex

A bundle of lookup tables built once per document from `header.xml`:

- `font_faces` — language → `{font ID: face name}` lookup tables.
- `char_shapes` — `charPrID → CharShape` character formatting.
- `para_shapes` — `paraPrID → ParaShape` paragraph formatting (`outline_level`, `list_kind`, `align`).
- `styles` — `styleID → name` named-style table.
- `revision_metadata` — source change/author records and numeric reference indexes.

The walker holds a `HeaderIndex` and consults it for every `<hp:p>`
and `<hp:run>`. Building it once up-front avoids repeated XML scans.

### `CharShape`

::: openhanji.parsers.hwpx.CharShape

The denormalised character formatting record indexed by `charPrID`.
Supplies character properties for [`Run`](document.md#run) instances.
Carries both `font_face` (Hangul) and `font_face_latin` (Latin/ASCII),
resolved from the `refList` font face table in `header.xml`.

### `ParaShape`

::: openhanji.parsers.hwpx.ParaShape

The denormalised paragraph formatting record indexed by `paraPrID`.
Includes paragraph classification fields: `outline_level`
(maps to heading depth), `list_kind` (`"ordered"` / `"unordered"` /
`""`), and `align` (the stored horizontal alignment string, such as `"CENTER"`,
or `""` when absent).

`outline_level` is resolved with a preference order: a
`<hh:heading type="OUTLINE" level="N">` child element on `<hh:paraPr>`
takes precedence over the `outlineLevel` attribute. The child element
is the more explicit structural signal; the attribute is the fallback
for older documents that don't include it.
