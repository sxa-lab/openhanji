# Format support

## File formats

| Format  | Status      | Notes                                                       |
| ------- | ----------- | ----------------------------------------------------------- |
| `.hwpx` | Supported | v0.1.0. ZIP container with OWPML XML parts. |

`openhanji.open()` dispatches by extension and raises
[`NotSupportedError`](api/exceptions.md#notsupportederror) for every
unsupported format, including `.hwp`.

## HWPX coverage

What the v0.1.0 HWPX parser extracts and preserves:

### Structure

- Section ordering across `section0.xml`, `section1.xml`, …
  (numeric, not lexicographic).
- Paragraphs, with style resolved from `header.xml`'s style table.
- Heading levels 1–6 mapped to `ParagraphStyle.HEADING1`…`HEADING6`.
  Two detection paths run in order: (1) structural — `outlineLevel`
  attribute or a style name matching a heading pattern in the styles
  table; (2) font heuristic — when the structural path yields no
  result, the parser falls back to font face and size. See
  [`ParagraphStyle` — Heading detection](api/document.md#heading-detection)
  for the thresholds.
- Ordered and unordered lists (`ParagraphStyle.LIST_ORDERED` /
  `LIST_UNORDERED`) with `level`.
- Paragraph alignment (`align`) and named style (`style_name`) when
  resolvable from `paraPr` / the styles table.
- Page headers and footers, extracted from `ctrl > header` / `ctrl > footer`
  elements and exposed as `doc.headers` / `doc.footers`
  (`list[Paragraph | Table | ImageRef]`). Blank header/footer regions
  produce empty lists.

### Run-level formatting

- Bold, italic, underline.
- Font size (points, float).
- Color (hex string, `None` when default/black).
- Hangul font face — resolved from `header.xml`'s `refList` font face
  table via the run's `charPrIDRef`.
- Hyperlink URL (`href`) — extracted from `HYPERLINK` field spans
  (`fieldBegin[type=HYPERLINK] > parameters > stringParam[name=Path]`).
  Runs inside the field span carry the URL; surrounding runs have
  `href=None`. Renders as `[text](url)` in Markdown and `<a href>` in
  HTML table output.

### Tables

- Rows and cells with `col_span` / `row_span`.
- Cell content as ordered `Cell.blocks` (preserves nested tables and
  images in their original position).
- `cell.text` recursively flattens the cell to plain text.
- Table captions when present, including text nested in caption sublists.
- Tables and images inside drawing/text-box sublists retain their block structure.
- Cached category-chart series become tables labelled `Chart data`. Numeric strings
  are preserved as stored; formulas are not evaluated or refreshed.

### Images

- Image binary extracted from the HWPX zip via `binaryItemIDRef`.
- Format detected from the binary part's filename (`png`, `jpg`,
  `bmp`, etc.).
- Width, height, caption.
- Images without a resolvable `binaryItemIDRef` are kept as
  `ImageRef` nodes with `data=None` — the structural position is
  preserved even when the binary is missing.

### Metadata

- `<dc:title>`, `<dc:creator>` from `header.xml` Dublin Core
  (canonical, but rarely populated in HWPX files).
- Created / modified dates and keywords from `content.hpf` OPF
  metadata.
- Subject when present.

## Inline content handling

- **Footnotes and endnotes** — extracted at the reference point. A simple
  note is labelled `[footnote: text]` / `[endnote: text]`; complex notes
  retain paragraphs, tables and images between labelled boundary paragraphs.
- **Equations** — preserve the available Hancom script as `[수식: expression]`.
  `[수식]` is used only when no expression text is available. Expressions are
  neither evaluated nor translated into LaTeX/MathML.
- **Text boxes and drawing text** — preserve ordered paragraphs, tables and
  images at their source anchor, including objects nested inside table cells.
- **Automatic numbers** — preserve stored decimal values and prefix/suffix
  characters. Pagination is not recalculated; unsupported number styles are
  reported and retain the decimal value in default mode.
- **Hyperlinks** — continue across paragraphs within a section, cell, header,
  footer or text box. Independent regions do not share open hyperlink state.

## Body ordering

`Document.blocks` preserves the order items appear in the source XML.
In HWPX files a section heading `<hp:p>` sometimes appears in the XML
**after** the table it visually precedes. The parser reflects source
order exactly. Consumers that need heading-before-content order should
reorder by walking `blocks` and looking ahead for heading/table pairs.

## Known limitations

- **Revision tracking is not applied.** `trackChange` markers are
  skipped — the document body reflects the current accepted state of
  the text, not the revision history.
- **No pure geometry.** Non-text drawing elements (shapes, lines,
  arrows) carry no extractable text and are skipped without warning.
- **Embedded objects and video are not interpreted.** Available child text
  and previews can be extracted, but embedded binary objects are not exported
  as attachments. Default mode emits a marker and warning; strict mode raises.
- **Chart coverage is limited to cached category/value series.** Scatter,
  multi-level categories, charts without caches, and external workbook
  recalculation remain unsupported and are reported.
- **Non-hyperlink computed fields are not evaluated.** Available displayed
  text is retained. Known unsupported field types are reported.
- **Complex captions** containing tables or images are flattened to caption
  text with a warning, or rejected in strict mode.
- **Symbol-font glyphs** are retained as source Unicode values; private-use
  characters are not mapped to guessed visual symbols.

Recognized unsupported content produces `WARNING` logs, or
[`UnknownRecordError`](api/exceptions.md#unknownrecorderror) with `strict=True`.
Unknown wrappers are traversed for supported descendants; this is not a
complete XML-schema validator or a guarantee of lossless layout extraction.

## Input limits

ZIP archives are limited to 10,000 parts, 64 MiB per uncompressed part and
256 MiB total uncompressed size. Each XML part is limited to 128 nesting
levels and 1,000,000 elements. Chart tables are limited to 50,000 rows
(including their header), and chart expansion to 1,000,000 elements per
section. DTDs and encrypted ZIP parts are rejected.
Limits apply in both modes and raise `NotSupportedError`. Duplicate ZIP part
names and invalid cell spans raise `CorruptedFileError`.

## Output format coverage

### JSON

Full-fidelity serialisation of the document tree. Every parsed field
is present: run-level `bold`, `italic`, `underline`, `font_size`,
`color`, `font_face`; paragraph `align` and `style_name`; table
`col_span` / `row_span`; image binary as base64. Fields at their
default values are omitted to keep output compact — a plain run
serialises as `{"text": "..."}` only.

Image binaries are base64-encoded inline when `with_images=True` is
passed to `openhanji.open()`. The default (`with_images=False`) skips
all binary reads from the zip — `ImageRef` nodes are still present at
their correct positions but emit `"data": null`.

Headers and footers are included as top-level `"headers"` and `"footers"`
arrays when non-empty. Each entry uses the same paragraph, table or image schema as body
blocks. The keys are omitted entirely when the document has no
header/footer content.

### Markdown

Targets GitHub Flavoured Markdown. Heading levels render as `#`–`######`.
Lists render with `-` / `1.` and indentation for nesting. Bold and
italic runs render as `**text**`, `_text_`, or `***text***` for combined.
Underline has no GFM equivalent — it is silently dropped from Markdown
output (preserved in JSON; rendered as `<u>` in the HTML table fallback).

Tables with no cell spans, single-paragraph cells, and no embedded
newlines render as GFM pipe tables. Any table with `colspan` / `rowspan`,
multi-paragraph cells, nested tables, or inline images falls back to an
HTML `<table>` block — which most Markdown renderers pass through.

Images render as base64 data URIs when `with_images=True`. The default
renders `![caption](image_N)` reference placeholders — no binary data
is read from the zip.

Headers and footers render as HTML comments at the top and bottom of the
output: `<!-- header: text -->` / `<!-- footer: text -->`. Multiple header
or footer paragraphs are joined with ` | `. Regions containing tables or
images render their blocks between `<!-- header -->` / `<!-- /header -->`
(or footer) markers, retaining links and image references. Empty regions
are omitted.

### Text

Plain-text extraction. One line per paragraph; formatting is stripped.
Tables are flattened to tab-separated rows. Nested tables are included
recursively via `cell.text`. Images contribute `[Image: caption]` when
a caption is present; uncaptioned images are omitted entirely.

Headers and footers render as labelled lines: `[header: text]` at the
start and `[footer: text]` at the end. Omitted when not present.

Use this format for search indexing and RAG chunking where Markdown
syntax would appear as noise.
