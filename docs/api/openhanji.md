# `openhanji`

The top-level package. Import everything you need directly from `openhanji`:

```python
import openhanji

doc = openhanji.open("document.hwpx")

# All model types are re-exported at the top level
para: openhanji.Paragraph
run: openhanji.Run
cell: openhanji.Cell
style: openhanji.ParagraphStyle
```

Re-exported names: `open`, `Document`, `Section`, `Paragraph`, `Run`, `Table`, `Row`,
`Cell`, `ImageRef`, `Drawing`, `Chart`, `Metadata`, `ParagraphStyle`, `DocumentProtocol`, `MetadataProtocol`,
`decode_hanyang_pua`, `ParseOptions`,
`ResourceLimits`, `SectionProgress`, `SectionEvent`, `SectionStream`,
`iter_sections`, `inspect_document`, `Resource`, `ResourceReference`, `load_resources`,
`OpenHanjiError`, `NotSupportedError`, `CorruptedFileError`, `UnknownRecordError`,
`ProtectedDocumentError`, `ExtractionCancelledError`.

## `open()`

::: openhanji.open
    options:
      show_root_heading: false

### What it does

`openhanji.open()` consumes the bounded section pipeline used by
`iter_sections()`.
It accepts paths, bytes and binary streams. Input adaptation, ownership and
spooling are handled by `inputs.py`; `streaming.py` detects container signatures
and constructs the native HWP or HWPX parser. A mismatched filename extension
produces a diagnostic rather than determining the parser.

`ParseOptions` configures limits, section selection, progress and cancellation.
Explicit keyword arguments override their corresponding options. The
returned document retains sections, metadata and the extraction report.

### `with_images=True` — opt in to image binaries

By default, `openhanji.open()` does not load image payloads. `ImageRef` nodes are still present in the document at their
correct positions, but `img.data` is `None` and `img.format` is `None`.
Markdown output renders `![caption](image_N)` placeholders; JSON
emits `"data": null`.

Pass `with_images=True` to read and attach the binaries:

```python
doc = openhanji.open("document.hwpx", with_images=True)
# img.data is bytes, img.format is "png" / "jpg" / etc.
```

Chart and metadata extraction may still read binary parts.

### `heading_detection` — source heading metadata

| Value | Behaviour |
|---|---|
| `"structural"` | Default. Classify headings using explicit outline/heading metadata. |
| `"auto"` | Deprecated alias of `structural`; emits `DeprecationWarning`. No font or style-name inference. |
| `"none"` | Suppress heading classification; explicit lists remain lists. |

Formatting and stored style names are preserved in every mode.

An invalid value raises `ValueError` immediately, before the file is opened.

### When to use `strict=True`

Default mode retains supported content and diagnoses recognized unsupported objects
or fields. Strict mode raises `UnknownRecordError` for those cases. Unknown
wrappers can still be traversed; strict mode is not a lossless-layout guarantee.

Malformed section XML raises `CorruptedFileError` in both modes. Invalid ZIP containers, invalid cell spans,
and duplicate ZIP part names raise `CorruptedFileError` in both modes. Archive
and XML resource limits raise `NotSupportedError` in both modes. These errors
inherit from `OpenHanjiError`.


### Exception hierarchy

```
FileNotFoundError                # path doesn't exist (stdlib)
OpenHanjiError                   # base for everything below
├── NotSupportedError            # unsupported format/feature or resource limit
│   └── ProtectedDocumentError   # unsupported document protection
├── CorruptedFileError           # malformed zip / missing required parts
├── UnknownRecordError           # strict mode: unsupported record or semantics
└── ExtractionCancelledError     # parser-level cancellation
```

### Examples

```python
import logging
import openhanji

log = logging.getLogger(__name__)

# default: retain supported content and inspect doc.report
doc = openhanji.open("document.hwpx")

# strict: reject recognized unsupported content
try:
    doc = openhanji.open("document.hwpx", strict=True)
except openhanji.UnknownRecordError as e:
    log.error("unrecognised HWPX content: %s", e)
except openhanji.OpenHanjiError as e:
    log.error("parse failed: %s", e)
```

## Options and section iteration

::: openhanji.options.ParseOptions

::: openhanji.options.ResourceLimits

::: openhanji.streaming.iter_sections

Use the stream as a context manager so parser resources close after early exit.
Events contain one selected source section at a time; sections still materialize.

```python
with openhanji.iter_sections("document.hwp") as stream:
    for event in stream:
        print(event.section.index, len(event.section.blocks))
```

## `__version__`

The installed package version, as a string. Mirrors the
`pyproject.toml` `[project] version` field. Use it for diagnostics or
to gate version-specific behaviour in downstream code.

```python
import openhanji
print(openhanji.__version__)
```

## Embedded resources

`load_resources(source, with_references=True)` returns deduplicated payloads with
`Resource.references`. Each `ResourceReference` identifies the source part,
object location, native object type, original reference ID and source order.
HWP picture/OLE records, HWPX binary-item references and explicit chart-to-workbook
relationships are supported. Chart workbook references use `chart_workbook` as
the object type and retain intermediary package parts in `via_parts`. References
do not establish rendered placement. External targets are never fetched.

```python
for resource in openhanji.load_resources("document.hwpx", with_references=True):
    for reference in resource.references:
        print(resource.resource_id, reference.source_path, reference.source_ref)
```

The default `with_references=False` reads payloads without scanning body content.
Reference scanning rejects missing or ambiguous embedded targets and applies the
same resource limits. Use `source_ref` to match parsed nodes where available.

## Diagnostic limits

`ResourceLimits.diagnostics` bounds distinct parser diagnostics: 10,000 by
default and 40,000 in the large-document profile. Duplicate diagnostics do not
consume additional entries. Exceeding the budget raises `NotSupportedError`;
diagnostics are not silently truncated. Set this field explicitly through
`ParseOptions(limits=ResourceLimits(diagnostics=...))` when needed.

## Deprecated protocol names

Use `DocumentProtocol` and `MetadataProtocol` for structural typing; `Document`
is the concrete document model. The published `HancomDocument` import paths and
`openhanji.parsers.base.HancomMetadata` remain aliases of the same protocols and
emit `DeprecationWarning`. Their support period ends one calendar month after
`0.1.1` is published. No release or retirement date is set.
