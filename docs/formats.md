# Format support

## File formats

| Format  | Status      | Notes                                                       |
| ------- | ----------- | ----------------------------------------------------------- |
| `.hwpx` | Supported | ZIP container with OWPML XML parts. |
| `.hwp` | Development support | Native HWP 5.0/5.1 OLE extraction; limitations below. |

`openhanji.open()` dispatches by extension and raises
[`NotSupportedError`](api/exceptions.md#notsupportederror) for every
unsupported format, including `.doc` and `.pdf`.

## Binary HWP coverage (development branch)

The source tree now reads ordinary HWP 5.x files directly with `olefile`,
Python's `zlib`, and `struct`. No Hancom installation or converter is used.
The package version remains 0.1.0; these changes have not been published.

- Validates OLE and `FileHeader` signatures, versions, protection flags, and
  required streams before interpreting body records.
- Reads compressed/uncompressed sections in numeric order. Handles standard
  and extended record lengths with truncation checks. Accepts raw DEFLATE;
  a trailing CRC32/length pair is accepted only when both values match.
- Decodes UTF-16LE paragraph text, tabs, line breaks, fixed-width controls,
  and surrogate pairs. Character formatting uses source UTF-16 positions.
- Preserves logical source order, paragraphs, table cells, row/column spans,
  nested tables, and images in cells. Recursively walks drawing groups and
  rectangle text boxes, keeping their tables and images in the owning body,
  cell, or header/footer block list. Group members are not image captions.
  Floating page coordinates and geometric grouping are not stored.
- Resolves picture references through DocInfo BinData entries and their
  per-asset compression settings. `with_images=False` never opens BinData
  payloads. `True` reads referenced embedded bytes; unreferenced assets are
  omitted. Images may repeat even when sharing one stored asset.
- Extracts available summary metadata using the source codepage. File timestamps
  are UTC-aware; page count is source-reported, not computed by rendering.
- Resolves represented font/character formatting, paragraph alignment, named
  styles, outline headings, and generic ordered/unordered lists, with indexed
  numbering/bullet definitions and validated references. Numbering
  glyphs/start values and complex typography are not represented by the model.
- `heading_detection="structural"` uses outline/style signals; `"none"`
  disables headings but retains lists. `"auto"` additionally infers short
  headings from display fonts or bold text at 16/18 points, matching the
  existing HWPX heuristic's intent. It is approximate.
- Extracts section headers/footers, text notes as `[footnote: ...]` or
  `[endnote: ...]`, and equations as `[수식]`. HTTP(S)/mailto hyperlinks are
  attached to runs. Other hyperlink targets are diagnosed.

Image dimensions use **HWPUNIT (1/7200 inch)**, consistent with the source
sizes retained by the HWPX parser; they are not pixel dimensions. Captions
are plain text. Raster payloads are retained rather than re-encoded; display
of a particular encoded image format depends on the consumer.

### Unsupported content and reliability limits

HWP 3.x and other unsupported versions, password-protected, distribution,
DRM, certificate-encrypted, and private-security documents are rejected with
`NotSupportedError`. Revision interpretation, charts, drawing members other
than groups/pictures/rectangle text boxes, embedded OLE objects, and
non-hyperlink fields are not supported. Scripts never execute and linked assets are never fetched.
Equations remain placeholders; complex caption/note content cannot retain
all of its original structure. Exact page layout/rendering is out of scope.

Default mode logs warnings for unsupported content with stream/offset/tag
context and skips its subtree. Capture the `openhanji.parsers.hwp` logger
when partial extraction matters. Warnings are not added to the existing
JSON schema. `strict=True` raises `UnknownRecordError` on unsupported content;
corrupt required data raises `CorruptedFileError` in either mode. Optional
malformed metadata warns by default. These errors are not interchangeable.

Internal limits currently cap each stored/inflated stream at 64 MiB, decoded
streams per document at 256 MiB, records per document at 1,000,000, record
nesting at 128, and paragraph text at 1,000,000 UTF-16 units. Exceeding a limit
raises `NotSupportedError`; truncated/invalid compressed data is corruption.
The limits accommodate the available local sample; wider corpus validation
remains necessary. `olefile` materializes streams, so parsing is not streaming.

Synthetic tests exercise the container, decoding, structure, and export
contracts, including compressed/uncompressed groups and text boxes. A private
19-file compressed corpus exercises 1,322 table records and 626 picture
occurrences. Source-record counts now match the reconstructed tables/images;
all raster payloads were verified. Independent Hancom export comparison and
genuine uncompressed-file validation remain unavailable; this is development
support, not proof of exact visible document fidelity.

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
- Table captions when present.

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

Certain inline content types are extracted as labelled text rather than
separate structural nodes:

- **Footnotes and endnotes** — extracted at the point of reference,
  wrapped as `[footnote: text]` / `[endnote: text]`. No separate
  footnote list in the output.
- **Equations** — emit `[수식]` at the equation's position. HWPX stores
  formula content in Hancom's proprietary `<hp:script>` notation; it is
  not extracted.
- **Text boxes and drawing text** — extracted inline at the position
  the object appears in the paragraph flow.

## Body ordering

`Document.blocks` preserves the order items appear in the source XML.
In HWPX files a section heading `<hp:p>` sometimes appears in the XML
**after** the table it visually precedes. The parser reflects source
order exactly. Consumers that need heading-before-content order should
reorder by walking `blocks` and looking ahead for heading/table pairs.

## Known limitations (v0.1.0)

- **Revision tracking is not applied.** `trackChange` markers are
  skipped — the document body reflects the current accepted state of
  the text, not the revision history.
- **No pure geometry.** Non-text drawing elements (shapes, lines,
  arrows) carry no extractable text and are skipped without warning.
- **Non-hyperlink field markers are silent.** `FORMULA` and `MEMO`
  field types carry no extractable text and are ignored. `HYPERLINK`
  fields are extracted — see [Run-level formatting](#run-level-formatting).
- **Equations are placeholders only.** HWPX stores equation content in
  Hancom's proprietary `<hp:script>` notation — a format that is not
  documented publicly and is not MathML or LaTeX. There is no spec to
  parse it against, so extracting it would mean either shipping a
  reverse-engineered formula parser or outputting raw opaque bytes —
  neither is useful for a text/RAG pipeline. The parser emits `[수식]`
  at the equation's position to preserve the structural anchor.

Unknown XML elements outside these cases are skipped and logged at
`WARNING`. Use `strict=True` to escalate them to
[`UnknownRecordError`](api/exceptions.md#unknownrecorderror).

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
arrays when non-empty. Each entry follows the same paragraph schema as body
paragraphs. The keys are omitted entirely when the document has no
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
or footer paragraphs are joined with ` | `. The comments are omitted when
no header/footer content is present.

### Text

Plain-text extraction. One line per paragraph; formatting is stripped.
Tables are flattened to tab-separated rows. Nested tables are included
recursively via `cell.text`. Images contribute `[Image: caption]` when
a caption is present; uncaptioned images are omitted entirely.

Headers and footers render as labelled lines: `[header: text]` at the
start and `[footer: text]` at the end. Omitted when not present.

Use this format for search indexing and RAG chunking where Markdown
syntax would appear as noise.
