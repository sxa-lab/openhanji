# OpenHanji

Python HWP and HWPX document parsing.

Read text, tables, notes, drawings and stored metadata into a typed document
model. Export JSON, Markdown or plain text. No Hancom Office installation or
external converter is required.

## Install

| Version | Availability | Formats |
| --- | --- | --- |
| `0.1.0` | Published | HWPX |
| `0.1.1` | In development | HWP 5.x, HWPX |

Published package:

```bash
pip install openhanji
```

From a cloned source checkout:

```bash
pip install .
```

## Extract

```python
import openhanji

doc = openhanji.open("document.hwp")  # also accepts .hwpx
print(doc.to_text())
print(doc.to_json(schema_version=2))
print(doc.report.status)
```

```bash
openhanji extract document.hwpx --stdout
openhanji info document.hwp
openhanji inspect document.hwp
```

Parsing preserves source structure. It does not render pages, perform OCR or
create/edit documents. Unsupported content and recoverable errors produce diagnostics.
Parsing fails if the document is too damaged to read, uses unsupported protection
or exceeds resource limits.

- [Quickstart](usage.md): installation and Python examples.
- [CLI](cli.md): file and directory extraction.
- [Format support](formats.md): supported structures and limits.
- [API reference](api/index.md): model, parser and export contracts.

## License

Apache 2.0. See [NOTICE](https://github.com/sxa-lab/openhanji/blob/main/NOTICE)
for attribution. OpenHanji is independent of Hancom Inc.
