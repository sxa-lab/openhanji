# Converters

`Document.to_markdown()` and `Document.to_text()` apply supported revision and
numbering options before calling the converters. Prefer these methods when those
options are needed. Converter functions accept an already constructed document.

JSON serialization is implemented on the model. The
`openhanji.converters.json.to_json()` wrapper exposes schema 1;
use [`Document.to_json()`](document.md#to_json) for schema 2 and asset policies.

## `to_markdown()`

::: openhanji.converters.markdown.to_markdown

Markdown output escapes characters that could otherwise be interpreted as formatting.
Hyperlink destinations are escaped separately.
Nonempty body blocks are separated by blank lines. Headers and footers use HTML
comments. Stored captions remain separate from image placeholders.

### Paragraph rendering rules

| Style | Generic numbering output |
| --- | --- |
| `HEADING1`–`HEADING6` | `# text` … `###### text` |
| `LIST_UNORDERED` | `- text`, indented by nesting level |
| `LIST_ORDERED` | `1. text`, indented by nesting level |
| `BODY` | Escaped text |

`numbering="source"` on the document method uses resolved source labels instead
of generic list markers, including [supported revision cases](document.md#source-numbering-in-readable-exports).
Unresolved labels are omitted.

### Run-level formatting

| Run state | Output |
| --- | --- |
| Bold and italic | `***text***` |
| Bold | `**text**` |
| Italic | `_text_` |
| Hyperlink | `[text](target)`, combined with emphasis where present |
| Underline | Plain text in GFM; `<u>` in HTML table output |

Adjacent text chunks with identical formatting share emphasis/link decoration.
Semantic and owned-content boundaries remain separate. Readable projections do
not mutate source runs.

### Table rendering

Pipe tables require a nonempty first row, compatible header selection
(`header_rows` is `None` or `(0,)`), paragraph-only captions and cells that each
contain one single-line paragraph with no spans. An unspecified header selection
uses the first row; an explicitly headerless table uses HTML.

Other tables use HTML to preserve spans, nested tables, multiple blocks, images
and supported inline formatting. Neither representation reconstructs page layout.

### Image rendering

Images with loaded bytes and an identified image format use base64 data URIs. Other images
use `image_N` placeholders. Stored caption blocks are exported separately.

## `to_text()`

::: openhanji.converters.text.to_text

Plain-text output omits character formatting and generic list markers. Tables
become tab-separated rows; nested cells flatten recursively. Captioned images
contribute caption text; uncaptioned images contribute no text. Headers and
footers use `[header: text]` and `[footer: text]` labels.

Readable exports keep a source paragraph's text together around explicitly
floating objects, then emit the anchored content. Inline objects, different
paragraphs and unknown anchors retain source order. This does not establish
visual reading order or alter schema 2 ownership.

Use schema 2 JSON when ownership, formatting or resource references are needed.

## Explicit Hanyang PUA decoding

`openhanji.decode_hanyang_pua(text)` converts explicitly identified Hanyang PUA
characters to Unicode Hangul Jamo using the KTUG mapping table. Unmapped and
undefined characters are preserved. Font names and glyph appearance do not
select the conversion automatically; parsing and default exports retain source
Unicode.

```python
from openhanji import decode_hanyang_pua

unicode_text = decode_hanyang_pua(run.text)
```

The packaged mapping is the Public Domain table identified in `NOTICE`.
Arbitrary symbol fonts and other private-use encodings remain unsupported.
