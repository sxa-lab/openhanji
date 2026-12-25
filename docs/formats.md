# Format support

OpenHanji extracts logical content from HWP 5.x OLE and HWPX ZIP/XML documents
using Python parsers. **Supported** covers the behavior listed below.
**Partial** means only the listed variants are handled. **Unsupported** means
the parser does not implement the feature.

For API usage, see the [API reference](api/openhanji.md).

## Capabilities

| Capability | Status | Contract and limits |
| --- | --- | --- |
| Rich document model | Supported | Schema 2 represents owned nodes, sections, semantic runs, captions, resources, and reports; it is an extraction model, not the complete source format. |
| HWP/HWPX parity | Partial | Shared document/API contracts; parser-specific field, drawing, chart, and typography coverage differs. |
| Older HWP versions | Partial | HWP 5.x is handled, including bounded older layouts and documented hwplib length-only compressed-stream footers. Nonzero CRCs and footer sizes are validated. HWP 3.x is rejected. |
| Distribution documents | Partial | Recognized HWP distribution ViewText decoding is supported; this does not imply support for all security modes. |
| Protection detection | Supported | Recognized password, DRM, certificate/private-security, and encrypted-package modes reject explicitly; no password-unlocking API. |
| Empty-success prevention | Partial | Required-container checks and recognized protection flags reject misleading empty results; a genuinely empty document can still parse, and arbitrary unsupported content is not exhaustively detectable. |
| Extraction diagnostics | Supported | Structured diagnostics and complete/partial/cancelled/failed reports; complete means no recorded diagnostic, not proven fidelity. |
| Source identity | Partial | Ownership IDs, source parts, and available record/element locations are preserved; IDs are not physical offsets or stable across tree edits. |
| Manifest and resources | Partial | HWPX manifest/part references and HWP BinData references resolve supported images; not every package member becomes a resource. |
| Recursive source order | Supported | Headers/body/footers, nested cells, note children, and captions have deterministic ownership traversal; visual page reading order is not inferred. |
| Table grids and ownership | Supported | Logical coordinates, spans, nested blocks, bounded grid construction, and collision validation; no layout reconstruction. |
| Table header semantics | Partial | Available header-row information can be represented; visual header inference and comprehensive repeated-header extraction are not provided. |
| Captions and drawing content | Partial | Structured captions, text boxes, HWP ellipse/arc/polygon text lists with matching header and paragraph counts, supported drawing groups, tables, and pictures are retained. HWP line definitions expose stored endpoints and direction flags; type-zero 25-byte arc definitions expose their three stored coordinate pairs; HWP/HWPX rectangles expose their four stored corners, and polygons expose their ordered local points. HWP polygon definitions require a matching 32-bit point count and four-byte zero suffix. HWP ellipse definitions with the documented 60-byte layout expose their stored points, dimensions and anchors; other arc layouts, extended ellipse definitions and arbitrary vector geometry remain partial. |
| Notes, headers, and footers | Partial | HWPX headers and footers in drawing text belong to the section, including drawings nested in body tables. Semantic note children are retained. Pagination-dependent placement and every numbering variant are not reconstructed. |
| Equations | Partial | Stored HWP/HWPX equation expressions and semantic language are retained; no evaluation, LaTeX/MathML conversion, or rendering. |
| HWP controls | Partial | Composed characters and checkbox captions appear in readable text. Schema 2 retains title marks, stored checkbox values, supported control parameters and paragraph ranges. Master pages support an empty paragraph or one line drawing. Other form types and master-page layouts remain unsupported. See [HWP records](api/parsers.md#hwp-records). |
| Fields | Partial | Supported source field boundaries/metadata and displayed text are retained; hyperlink runs retain explicit Path targets and decode documented Command web/mail targets and same-document bookmarks, including stored escapes. HWP fields also retain scheme-less web hosts and resolve outline links by unique paragraph instance ID. Other Command variants remain uninterpreted; no targets are fetched or executed. Formula evaluation and uniform coverage of all HWP/HWPX field variants are not provided. |
| Glyphs and symbols | Partial | Source Unicode is retained. Explicit `decode_hanyang_pua(text)` uses the documented KTUG table; automatic encoding selection, arbitrary symbol fonts and other private-use mappings remain unsupported. |
| Styles, headings, and lists | Partial | Named styles, bold, italic, underline, font size, font face, color, alignment, structural headings and generic lists. HWPX heading levels are zero-based; list nesting is retained. Heading classification uses explicit structural metadata; font and style-name inference is not applied. Source-numbering formats retain documented Roman/spoken rollover, single-code caret references, decimal `^n`/`^N` level paths independent of ancestor display formats, empty templates and literal templates. Explicit numbered-list definitions confined to one footnote, endnote, rectangle, ellipse, arc or polygon text owner are supported. Definitions shared between those owners or with the body, drawing outline counters, implicit zero references and unknown templates remain unresolved. Revision views support one whole-item deletion in a continuous single-level decimal list with one definition, or one added first-level list item in an otherwise plain section. Fully resolved character history and paragraph alignment history with unchanged numbering definitions retain stored source labels in every revision view. Other revision-dependent counters remain unresolved; see [source-numbering limits](api/document.md#source-numbering-in-readable-exports). Inline automatic numbers in both formats decode the 17 general number shapes, the four-symbol sequence and repeated user characters with stored prefix/suffix characters. Label expansion respects text-unit limits; this does not reconstruct layout-dependent counters. |
| Image geometry | Partial | Available HWP/HWPX local size, offset, crop, rotation, flip, anchor and matrix fields are retained. Group-to-page composition and rendered placement are not reconstructed. |
| Embedded attachments | Partial | `load_resources()` extracts deduplicated embedded bytes. Optional references link HWP picture/OLE records, HWPX binary objects and explicit chart-workbook chains to source occurrences. Embedded objects are not interpreted; external targets are not fetched. |
| Charts | Partial | Recognized HWPX chart/OLE compatibility pairs with matching object IDs expose one chart; alternate XML and original source paths are retained. HWPX charts and embedded `OOXMLChartContents` caches retain source chart identity, including category, scatter, bubble and multilevel caches. Text/Markdown and JSON schema 1 may project supported caches as tables; rich JSON and chart APIs retain chart nodes. Recognized legacy `Contents` VtDataGrid archives retain series, categories and cached values; their chart presentation and title are not inferred. Observed version-6 archives with nonzero collection headers retain typed raw grid slots, object IDs and exact byte spans without assigning series orientation; those caches stay partial and do not produce guessed table exports. Sparse identities, formulas and available incomplete-cache data are retained. Unsupported caches still export their stored captions. HWPX explicit workbook links are recorded. Other legacy archives, HWP workbook associations and recalculation remain unsupported. |
| Revisions, comments, and controls | Partial | Matched HWPX insertion/deletion ranges across text elements, formatted runs, whole tables, pictures and recognized charts within one paragraph retain spans and support final/original/all readable views. Overlapping insertion/deletion history is supported within that scope, except crossings that delete a paragraph boundary or cross another range of the same kind. Object ownership is retained in JSON v2 section revision annotations; cells remain separate text scopes. Malformed or unsupported ranges disable revision filtering for the whole source paragraph. Terminal paragraph-break revisions support owner-local joins in readable views; consistent repeated closed endpoints are accepted. Begin/end pairs spanning paragraphs, ranges spanning other structural objects, orphan endpoints, author history and unverified structural variants remain unsupported. Validated HWP ViewText ranges support text, whole-object and owner-local paragraph-break projections, including joins without a successor merged flag in table cells, into empty body paragraphs, or when the successor records one complete paragraph-format change; joins never cross cell boundaries. Validated ellipse/arc/polygon text owners also support stored text-revision ranges; inconsistent text-list boundaries disable section history. Unknown ranges or owners keep BodyText with diagnostics. A following HWPX merged flag confirms a deleted break only after a validated deletion scope. HWP change kinds, calendar components, authors and formatting references are partially decoded with exact raw payloads retained. HWP/HWPX memo bodies with unique field/body associations, HWP table-cell, rectangle-text and validated ellipse/arc/polygon-text ownership, stored command authors and explicit region-local reply links are decoded; unknown variants and unresolved relationships retain diagnostics. HWPX character changes with resolved prior shapes, including shared IDs with consistent decoded properties across nonempty runs, project their supported prior run properties in the original view. HWP character changes support body, table-cell, footnote, endnote, header, footer, rectangle-text, ellipse-text, arc-text, polygon-text and drawing-caption paragraph snapshots with resolved prior shapes. Resolved paragraph-shape changes restore their prior shape references and decoded alignment when numbering properties agree. Level changes within one resolved numbered-list definition also restore the prior nesting level; source counters remain unresolved. Shared paragraph-change IDs require complete snapshot coverage, one current shape and alignment-only prior properties. Conflicting decoded properties or unsupported controls under a shared HWPX formatting ID, multiple HWP content-formatting ranges in one paragraph, paragraph-formatting changes mixed with text edits and other historical properties remain unsupported. Shared HWP character-change IDs require complete supported snapshot coverage; incomplete groups remain uninterpreted. Empty HWPX text runs and HWP character ranges confined to a paragraph terminator do not invalidate content snapshots. Zero-ID HWP character ranges on the terminator remain unassigned. Whole-text zero-ID ranges in formatting-only histories retain their offsets with a diagnostic and no inferred snapshot. Change-to-author and formatting-definition source links are retained; source annotations and opaque records are retained with diagnostics. |
| Signature-based identification | Supported | Container signatures and required document markers determine the format; filename mismatch is diagnosed. This does not verify digital signatures. |
| Bytes and streams | Supported | Bounded bytes/binary-stream adaptation; seekable position restoration and borrowed-stream ownership; non-path inputs are spooled. |
| Streaming and section selection | Partial | Lazy section events and selected sections in source order; individual sections and indexes still materialize. |
| Progress and cancellation | Partial | Section-completion callbacks and cooperative cancellation within parser loops; individual I/O and native-library calls remain atomic. |
| Limits and large documents | Supported | Validated finite budgets and an explicit larger profile; large exports can still require substantial memory. |
| Asset loading and deduplication | Partial | Optional image loading, digest-deduplicated JSON resources, reference/inline policies, and asset export; resources are not demand-loaded after parsing. |
| Recursive queries | Supported | `walk()`, `iter_tables()`, `iter_images()`, and preserved-field queries include nested ownership regions. |
| Inspection | Partial | Stream or archive member names and sizes, with optional HWP record headers. Inspection does not validate the full document. |
| Exceptions and recovery | Supported | Distinct corruption/protection/unsupported exceptions, default diagnostics, and strict rejection; no repair of arbitrary damaged files. |
| Export parity | Partial | Text, Markdown, and JSON share the parsed model; text/Markdown and schema 1 JSON flatten or omit rich semantics. |
| Performance and parallelism | Partial | Section iteration, bounded batch processes, and reproducible measurements; no universal speedup or fixed-memory guarantee. |

## Output projections

Schema 2 JSON preserves the extraction model's semantic ownership and report.
It references resources by default; inline base64 is opt-in. This does not make
it a lossless representation of the original file. Schema 1 flat/structured JSON
omits rich semantic fields; see [JSON API reference](api/document.md#to_json).

Markdown targets GitHub Flavoured Markdown. Tables satisfying the [pipe-table conditions](api/converters.md#table-rendering) use GFM syntax; headerless tables,
merged cells, nested content, or multi-paragraph cells use HTML tables. Underline
is preserved in JSON and HTML table output but has no GFM syntax.
Images use data URIs when bytes were loaded, otherwise reference placeholders.

Text removes formatting, flattens tables to tab-separated rows, and includes
readable equation/note/caption projections. Uncaptioned images contribute no
plain text. Headers and footers are labelled regions. Neither text nor Markdown
should be used to recover the rich schema's node ownership.
HWPX tab controls export as spaces; HWP tab controls retain `\t`.

Unknown HWPX wrappers may be traversed for supported descendants; this is not
complete XML-schema validation. Scripts do not execute and external linked
resources are not fetched. Unsupported visual or semantic features must not be
inferred from a successful parse or an empty diagnostic list.

### Stored formatting and owned notes

HWPX character definitions decode child `bold`/`italic` flags and preserve
font heights in hundredths of a point. Legacy flag attributes remain accepted.
Invalid font heights outside the nonnegative stored signed-integer range raise
`CorruptedFileError`; no rendering-size ceiling is imposed.

HWP/HWPX footnote and endnote bodies remain in their semantic run's `children`.
The owning source run has empty text; its paragraph contains body text only.
Text, Markdown and schema 1 JSON provide readable note projections separately;
exports do not mutate source nodes. Memo relationships are covered separately
above; page layout is not reconstructed.

HWPX empty and whitespace-only source paragraphs are retained, including their
formatting and source order. Numbered object-only paragraphs retain an empty source paragraph before their
object blocks so the stored counter has a source owner. Other object-only
paragraphs expose their object blocks without an extra text fragment. Readable text skips empty text nodes; whitespace is source text.
