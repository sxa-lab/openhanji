# Native extraction

OpenHanji reads HWP 5.x OLE documents and HWPX ZIP/XML documents without a
Hancom installation. It extracts logical document content, not rendered pages.
See [format coverage](formats.md) for supported features and known gaps.

## Inputs and options

`openhanji.open()` accepts a string or `PathLike` filesystem path, document
`bytes`, or a binary stream. Format detection checks container content rather
than trusting the filename. An extension mismatch becomes a report diagnostic.
An arbitrary ZIP or OLE file is not accepted as a document.

```python
import openhanji
from openhanji import ParseOptions, ResourceLimits

options = ParseOptions(
    with_images=True,
    heading_detection="structural",
    sections=(0, 2),
    limits=ResourceLimits(),
)
doc = openhanji.open("example.hwpx", options=options)
```

`sections` selects zero-based section indices in source order; it does not
reorder sections. `None` selects all sections. Heading detection accepts
`"auto"` (including font heuristics), `"structural"`, or `"none"`.
Explicit `strict`, `with_images`, `heading_detection`, and `max_input_bytes`
keywords on `open()` override the corresponding options.

Byte and stream inputs are bounded and spooled to temporary storage before
parsing. Borrowed streams remain open. Seekable streams are read from the
beginning and their original position is restored; non-seekable streams are
consumed from their current position. Temporary storage is removed on exit,
including failures. Passing bytes does not make parsing zero-copy.

Default budgets are 256 MiB input, 64 MiB per part/stream, 256 MiB expanded
content, 10,000 parts, 1,000,000 records, 1,000,000 XML elements, nesting depth
128, and 1,000,000 text units. All limits must be positive integers.
`ResourceLimits.large_document()` raises input/expanded budgets to 1 GiB,
parts to 40,000, and records/XML elements to 4,000,000; per-part, depth, and
text limits remain unchanged. These are safety budgets, not memory usage
estimates. Loaded images and materialized export strings can consume much
more memory than the input file.

## Section streaming and lifetime

```python
with openhanji.iter_sections("example.hwp", options=ParseOptions()) as stream:
    for event in stream:
        section = event.section
        print(event.progress.section_index, event.progress.sections_completed)
        # Consume section.blocks here without retaining prior sections.
    report = stream.report
    metadata = stream.metadata
```

Each `SectionEvent` contains a decoded `Section` and `SectionProgress` with
`section_index`, `source_path`, and `sections_completed`. The iterator does not
retain previously yielded sections. The caller may retain them, which increases
memory use. Format indexes, image resources, the current decoded section, and
input spooling still require storage; this is section-at-a-time extraction,
not record-at-a-time or constant-memory decoding.

Use the `with` block even when stopping early. Its exit closes parser resources
and temporary input storage. Metadata becomes available after requesting the
first section. `ParseOptions.progress` receives each completed section's
progress value. `ParseOptions.cancelled` is checked between sections and at
bounded parser checkpoints during XML, record, text and decompression work.
Cancellation discards the in-progress section and retains completed sections.
Individual I/O, OLE stream initialization and distribution AES operations remain
atomic. Early exit or cancellation marks the report cancelled;
exhausting the iterator normally does not. `open()` eagerly collects this same
section pipeline into a `Document`.

## Reports and failures

`doc.report.status` is `"complete"` when no diagnostics were recorded,
`"partial"` when diagnostics exist, and `"cancelled"` after cancellation or
early stream closure. Parser or callback failures set an active stream report
to `"failed"` and propagate the exception. A complete report means no recognized issue was reported;
it does not prove visual fidelity, support for every source feature, or a
lossless round trip. Even an extension mismatch makes a report partial.

Diagnostics contain `code`, `message`, `source`, `severity`, and `recovery`.
Rich JSON includes the report. Default parsing preserves available content and
reports recognized unsupported content. `strict=True` raises
`UnknownRecordError` for unsupported content encountered by the parser.
`CorruptedFileError` identifies malformed required data; `ProtectedDocumentError`
identifies unsupported protection; `NotSupportedError` covers unsupported formats
and parser resource limits. Input-byte overflow currently raises
`CorruptedFileError`. Check exception types rather than matching messages.

`inspect_document(source, include_records=False)` returns a container inventory
without document body text or asset payloads. With `include_records=True`, HWP
inspection includes bounded record information; offsets address decoded streams,
not physical OLE file positions. Inspection is not full extraction validation.

## Traversal, ownership, and semantic content

`doc.blocks`, `doc.tables`, `doc.images`, and section/cell convenience lists are
views of their immediate region. Use `doc.walk()`, `doc.iter_tables()`, and
`doc.iter_images()` for recursive queries across headers, bodies, footers,
nested cells, note children, and captions.

A walk yields `NodeVisit` values with `node`, `node_id`, `parent_id`, and
`source_path`. IDs describe ownership paths, not physical offsets. They are
repeatable for the same tree but can change when the tree or selected sections
change. A node cannot have multiple owners or form a cycle.

Equations retain a run's `semantic` expression and language while text output
uses `[수식: expression]` (or `[수식]` when unavailable). Expressions are not
evaluated or converted to LaTeX/MathML. Notes carry semantic footnote/endnote
runs with structured `children`; the run text keeps a readable note projection.
Tables and pictures carry structured `caption_blocks` alongside their plain
`caption`; nested caption tables/images participate in recursive queries.
Legacy/text output can flatten these structures; rich JSON preserves ownership.

HWP and HWPX field boundary runs preserve available field IDs, types,
instructions/parameters, and names where the source supplies them. `doc.iter_fields(name=None)` queries preserved field starts with
owner and source context. This is not a form editor or formula evaluator. Field metadata differs
between HWP and HWPX, and unsupported variants remain diagnosed.

Schema 2 also retains recognized unsupported source material without interpreting
it. HWPX section `annotations` contain revision/comment/unsupported-object types,
attributes, canonical source XML, and source locations. Binary HWP unsupported
control runs can carry validated record subtrees (tags, levels, decoded offsets,
and hex payloads). This preserves evidence for consumers; it does not reconstruct comment threads,
decode opaque objects, or associate every embedded attachment. Unsupported
content remains diagnosed and strict parsing can reject
it. Retained XML/payload metadata may include source document content.

`Table.grid()` maps logical `(row, column)` positions to owning cells, including
merged spans, with a default 1,000,000-position cap. It validates collisions;
it does not synthesize page geometry or infer visual header rows.

Source order is the order stored in the document, not necessarily the reading
order seen on a rendered page. Floating objects, columns, and a heading stored
after its associated table can differ from visual order. No page rendering,
pagination recalculation, or automatic geometric reordering is performed.

## Rich JSON and images

```python
rich_json = doc.to_json(schema_version=2)  # resource references by default
inline_json = doc.to_json(schema_version=2, asset_policy="inline")
asset_paths = doc.export_assets("assets")
```

Schema 2 contains `schema_version`, `metadata`, `report`, `sections`, `nodes`,
and `resources`. Section regions, table cells, captions, and note children
reference owned node IDs. Node source information identifies the section part and, when available, a
`location`: a decoded HWP record context or an HWPX element path. These are
not physical file offsets; some generated nodes lack a precise location.

With `with_images=True`, loaded image bytes are deduplicated in `resources` by
SHA-256. The default `asset_policy="reference"` records digest, format, and size
with `data: null`; it does not write files or include a downloadable URL.
`asset_policy="inline"` includes base64 once per unique loaded resource.
`export_assets()` writes loaded payloads under digest-based filenames and
returns a digest-to-path mapping. Existing conflicting files or symlinks are
rejected. Linked resources are never fetched.

Without image loading, image nodes still represent occurrences but generally
have no resource digest or payload. Image dimensions use source HWPUNIT
(1/7200 inch), not pixels. Raster payloads are retained without re-encoding;
consumer support determines which formats display.

The packaged schema is `openhanji/schemas/document-v2.schema.json`.
The default JSON call still selects deprecated legacy schema 1; select schema 2
explicitly. See [legacy migration](legacy-migration.md) for the compatibility
window and consumer changes.

## Batch extraction and benchmarking

`openhanji.batch.extract_many(paths, workers=1, strict=False, with_images=False)`
yields ordered `BatchResult` objects. Each contains either a document or a known
error type/message. It accepts filesystem paths, not streams or callbacks.
More than one worker uses processes with bounded pending submissions; a slow
earlier file delays later results. Close the iterator on early exit (for example
with `contextlib.closing`). Cleanup waits for running workers. Use the usual
`if __name__ == "__main__":` guard on process-spawn platforms. Parallel execution
does not guarantee a speedup.

Run the repository's local benchmark with representative documents:

```sh
PYTHONPATH=src python scripts/benchmark_native.py --timeout 60 sample.hwp sample.hwpx
```

The script isolates each file in a timed subprocess and emits JSON containing
revision/dirty-tree information, Python version, input hashes and sizes, parse
and export timings, recursive occurrence counts, export sizes, peak RSS, and
error types. It uses default limits and skips image payload loading. It does not
emit document text or input paths in its result JSON. This measures throughput
and failures, not visual correctness or completeness. Compare source hashes and
consumed fields separately; use explicit image-loading and large-document
options in separate measurements when those are part of the application.


### Embedded source resources

`load_resources()` extracts embedded payload bytes independently of body image
placements. It closes the source container before returning and deduplicates
identical payloads by SHA-256 while retaining all container source paths.

```python
from openhanji import ResourceLimits, load_resources

resources = load_resources("document.hwpx", limits=ResourceLimits())
for resource in resources:
    print(resource.resource_id, resource.kind, resource.format, resource.source_paths)
    payload = resource.payload
```

This supports HWP BinData streams with declared compression policies and HWPX
BinData or manifest-declared binary attachments. Payloads are not converted or
executed, and linked resources are never fetched. Signature-based classification
identifies common raster image formats and embedded OLE/PDF/ZIP containers;
unknown bytes remain `kind="embedded", format="bin"`. This does not establish
which document object owns an attachment or interpret its semantics.

The shared `ResourceLimits` bounds input size, container entries, expanded parts,
XML structure, and aggregate decoded bytes, including metadata. Missing or unsafe
resource paths, malformed payload compression, and HWP BinData without a declared
compression policy raise instead of silently omitting resources. This utility is
eager; it does not provide access to container streams after returning.

### Revision views

HWPX `insertBegin`/`insertEnd` and `deleteBegin`/`deleteEnd` ranges
balanced within one source paragraph preserve their identifiers and nested spans
on `Run.revision`. Ranges may cross text elements and formatted runs, including
marker-free text elements between their endpoints. Source paragraphs and JSON
retain all source text.
`doc.to_text(revision_view="final")` and `doc.to_markdown(revision_view="final")`
omit deleted spans by default; `"original"` omits inserted spans and `"all"`
retains both. Views recurse through tables, captions, notes, headers and footers
without mutating the source model. The CLI offers `--revision-view final|original|all`
for text/Markdown; JSON always retains source revisions.

Before applying a view, all text ranges in a paragraph are validated together.
A malformed or unsupported range disables revision filtering for that whole
paragraph; nested paragraphs in cells, notes, drawings, and captions validate
independently. Ranges enclosing structural objects or controls that emit text
outside text elements remain unsupported. Revision depth shares the configured
XML depth budget; exceeding it raises `NotSupportedError`.

A terminal `insertEnd` or `deleteEnd` with `paraend="true"`/`"1"` also
revises the paragraph break. Schema 2 retains that boundary as a zero-text run
with `semantic.type="paragraph_end"`, its revision ranges, and the next sibling
source paragraph reference. Empty paragraphs containing boundary metadata remain
available in the rich source model; legacy JSON omits metadata-only paragraphs.

The final view joins a deleted break; the original view joins an inserted break.
Joining preserves run formatting and hyperlinks and uses the first paragraph's
paragraph style. It requires adjacent paragraph blocks in the same owned list
and an exact next-source reference. It never crosses sections, cells, notes,
captions, unrelated sublists, or intervening table/drawing/image blocks. The
`merged` attribute alone does not trigger a join. The all view and JSON retain
source paragraphs, text, and annotations without applying paragraph joins.

A repeated end marker is accepted only when its numeric kind/Id/TcId key has
already closed in the same paragraph, no range remains active, and its paraend
meaning agrees with the first endpoint. It contributes no second boundary.
Orphan endpoints, crossing/unclosed ranges, conflicting endpoint flags, and
text after a paragraph-end marker remain unsupported: default parsing retains
unfiltered paragraph text with diagnostics; strict parsing rejects them.

Begin/end pairs spanning source paragraphs, structural-object-spanning ranges,
binary HWP revision decoding, formatting revisions and author-history resolution
remain unsupported. A final view of a partial document does not establish that
all revisions were applied.

### Drawing ownership

`Drawing` nodes retain groups, text boxes, child content and captions in source
order. `Document.walk()` and JSON schema 2 preserve their ownership paths, source
properties and available dimensions. Empty shapes remain inspectable. Unknown
HWP drawing members retain validated raw records and diagnostics.

Legacy JSON, shallow document queries and readable exports transparently expand
drawing children and captions. Raw `Section.blocks` and `Cell.blocks` retain
owned drawing nodes; use `flatten_drawings()` from `openhanji.document` for the
legacy projection. Full vector geometry and page rendering remain outside this
representation.
