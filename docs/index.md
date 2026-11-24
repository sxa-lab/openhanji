# OpenHanji

The published `openhanji==0.1.0` supports HWPX only. This checkout adds HWP/HWPX parsing for the next release, `0.1.1`; install development code with `pip install .`.

**Native Python extraction for Hancom Office HWP and HWPX documents.**

Development source reads native `.hwp` and `.hwpx` files into a typed
`Document` object and emits JSON, Markdown, or plain text for AI / NLP / RAG
pipelines. Consult the coverage matrix for supported content and limits.

## Highlights

- **Native extraction.** Reads HWP binary records and HWPX OWPML XML without
  converting documents to PDF or DOCX.
- **Typed document model.** `Document`, `Paragraph`, `Run`, `Table`, `Cell`,
  `ImageRef`, `Metadata` — plain dataclasses, fully type-checked under
  `mypy --strict`.
- **Three output formats.** `to_json(schema_version=2)` (owned structure and source metadata), `to_markdown()`
  (GFM + HTML fallback for complex tables), `to_text()` (recursive
  plain-text extraction).
- **Explicit coverage.** Recognized unsupported content produces diagnostics
  and partial status; strict mode rejects it. Malformed inputs and resource
  limits raise errors.
- **Format-native.** Hangul font faces are resolved from `header.xml` and
  preserved in the run-level output. Heading detection handles both
  explicit structural (`outlineLevel` / native heading) metadata.
- **Fast by default.** Image binaries are skipped unless
  `with_images=True`, avoiding image-payload decompression on the HWPX path.

## Install

```bash
pip install .            # pip
uv pip install .         # uv
poetry add .             # poetry
```

## 30-second tour

```python
import openhanji

doc = openhanji.open("document.hwpx")

for paragraph in doc.paragraphs:
    print(paragraph.text)

print(doc.to_markdown())
```

Continue with the [Quickstart](usage.md), or jump straight to the
[API reference](api/index.md).

## Format support

| Format  | Status    | Notes                   |
| ------- | --------- | ----------------------- |
| `.hwpx` | Supported | v0.1.0, ZIP + OWPML XML |
| `.hwp` | Development support | Native HWP 5.x extraction; [limits](formats.md) |

See [Format support](formats.md) for the full coverage matrix.

## License

Apache 2.0 © [SxA Lab](https://github.com/sxa-lab).

See [NOTICE](https://github.com/sxa-lab/openhanji/blob/main/NOTICE) for
trademark attributions. "HWP" and "HWPX" are formats specified by
Hancom Inc. — this project is independent and unaffiliated.
