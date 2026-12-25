# Quickstart

## Install

See [versions and supported formats](index.md#install).

```bash
pip install .
```

For tests, lint and type checking:

```bash
pip install -e ".[dev]"
```

## Open a document

```python
import openhanji

doc = openhanji.open("document.hwp")  # also accepts .hwpx
print(doc.report.status)
for diagnostic in doc.report.diagnostics:
    print(diagnostic.code, diagnostic.message)
```

Paths, bytes and binary streams are accepted. Container signatures select the
parser. A `complete` report means no diagnostics were recorded; it does not
establish complete format coverage.

```python
doc = openhanji.open("document.hwpx", strict=True)
doc = openhanji.open("document.hwpx", with_images=True)
doc = openhanji.open("document.hwpx", heading_detection="none")
```

Strict mode rejects recognized unsupported content. Image loading is optional.
Heading mode `structural` is the default; `none` suppresses headings while retaining
lists. See [options and limits](api/openhanji.md).

## Walk content

```python
for block in doc.blocks:
    print(type(block).__name__)

for visit in doc.walk():
    print(visit.node_id, type(visit.node).__name__)

for table in doc.iter_tables():
    for row in table.rows:
        for cell in row.cells:
            print(cell.text)
```

`doc.blocks` traverses body drawing wrappers but not cells or notes. `doc.walk()`
and recursive iterators include owned content. Use `Section.blocks` and
`Cell.blocks` for source structure.

## Export

```python
print(doc.to_json(schema_version=2))
print(doc.to_markdown())
print(doc.to_text())
print(doc.to_text(revision_view="original", numbering="source"))
```

Schema 2 retains ownership, source annotations, resource references and the report.
`to_json()` defaults to schema 1 for existing consumers; see
[JSON options](api/document.md#to_json).

Text and Markdown apply supported revision views. Source numbering uses resolved
labels, including [supported revision cases](api/document.md#source-numbering-in-readable-exports).
Unresolved labels are omitted.

## Notes, drawings and equations

Footnote/endnote bodies are stored in the owning run's `children`. Readable exports
include `[footnote: text]` and `[endnote: text]` at the reference point. Comment
bodies remain separate; use `doc.iter_comments()`.

Drawings retain supported text boxes, captions, geometry and owned blocks.
Charts retain stored caches in `doc.charts`; readable exports can project those
caches as tables. Equations retain available HWP/HWPX equation expressions as
`[수식: expression]`. When an HWPX equation has no script, readable exports use
its display text or `[수식]` if empty. Display text does not populate the stored
script in `Run.semantic["expression"]`.

See [format support](formats.md) for limits.

## Images and resources

```python
doc = openhanji.open("document.hwpx", with_images=True)
for image in doc.iter_images():
    print(image.format, len(image.data) if image.data is not None else None)

for resource in openhanji.load_resources("document.hwp", with_references=True):
    print(resource.resource_id, len(resource.payload))
```

Image payloads are not loaded by default. Chart and metadata parsing may still
read binary parts. Resource extraction does not fetch external targets or execute
embedded objects.

## Metadata

```python
print(doc.metadata.title, doc.metadata.author)
print(doc.metadata.created_at, doc.metadata.modified_at)
```

Metadata fields are optional. HWPX header values take precedence over OPF
fallbacks; HWP reads its summary-information stream.

Continue with the [CLI](cli.md), [document model](api/document.md) or
[format support](formats.md).
