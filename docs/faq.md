# FAQ

## Does OpenHanji support HWP?

Yes, HWP 5.x. HWP 3.x is unsupported. Check [version availability](index.md#install)
and [format support](formats.md) for release and feature limits.

## Why is metadata missing?

The field may be absent from the file or use an unsupported metadata layout.
Filenames and visible headings are not used as substitutes for stored metadata.
See [metadata fields](api/document.md#field-provenance).

## Why are images placeholders?

Image payloads are not loaded by default. Use
`openhanji.open(path, with_images=True)` or the CLI's `--with-images` option.
If an image is still missing, check `doc.report.diagnostics`.

## Why are nested tables absent from doc.tables?

`doc.tables` excludes tables inside cells and notes.
Use `doc.iter_tables()` to include them.

## Which output should I use?

- `to_json(schema_version=2)` for document structure, metadata and diagnostics.
- `to_markdown()` for readable text with headings, formatting and tables.
- `to_text()` for plain text with tab-separated table rows.

## Why does source order differ from page order?

Floating objects can be stored separately from where they appear on a page.
OpenHanji follows the stored document structure and does not compute page layout.

## Can I use it in an ingestion pipeline?

Yes. `openhanji.open()` returns a document; `iter_sections()` yields section events.
Check the extraction report for unsupported content. See
[resource limits and section iteration](api/openhanji.md#options-and-section-iteration).

## Does it create or edit documents?

No. OpenHanji provides read-only parsing and extraction.

## Is OpenHanji affiliated with Hancom?

No. OpenHanji is an independent project by SxA Lab.
