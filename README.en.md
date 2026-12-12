[한국어](README.md) | [English](README.en.md) | [中文](README.zh.md) | [License](LICENSE) | [Notice](NOTICE)

[![PyPI version](https://badge.fury.io/py/openhanji.svg)](https://badge.fury.io/py/openhanji)
[![Python Version](https://img.shields.io/pypi/pyversions/openhanji.svg)](https://pypi.org/project/openhanji/)
[![Tests](https://github.com/sxa-lab/openhanji/actions/workflows/ci.yml/badge.svg)](https://github.com/sxa-lab/openhanji/actions/workflows/ci.yml)
[![Downloads](https://static.pepy.tech/badge/openhanji)](https://pepy.tech/project/openhanji)
[![ReadTheDocs](https://img.shields.io/readthedocs/openhanji?label=ReadTheDocs)](https://openhanji.readthedocs.io/)

# OpenHanji

Python HWP and HWPX document parsing.

Read documents into a typed model and export JSON, Markdown or plain text.
No Hancom Office installation or external converter is required.

[*Hanji*](https://simple.wikipedia.org/wiki/Korean_paper) (한지) literally means “paper of Korea.” *Han* (한) stands for “Korea,” and *ji* (지) means “paper.” Welcome to OpenHanji!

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

## Python

```python
import openhanji

doc = openhanji.open("report.hwp")  # also accepts .hwpx
print(doc.to_text())
print(doc.to_markdown())
print(doc.to_json(schema_version=2))
print(doc.report.status)

for table in doc.iter_tables():
    for row in table.rows:
        print([cell.text for cell in row.cells])
```

`doc.blocks` is a flattened body view. `Section.blocks` retains source wrappers;
`doc.walk()` and recursive iterators include cells, notes and captions.
Schema 2 preserves owned nodes, source metadata, resource references and reports.
`to_json()` defaults to schema 1 for existing consumers.

## CLI

```bash
openhanji extract report.hwpx --stdout
openhanji extract report.hwp --format json --schema-version 2 --out report.json
openhanji extract ./inputs --types hwp,hwpx --out ./output
openhanji info report.hwp
openhanji inspect report.hwp
```

Headings use structural metadata by default. `--heading-detection none` suppresses
headings but retains lists. `--with-images` loads supported image payloads.

## Scope

HWP 5.x and HWPX parsing covers supported text, tables, notes, drawings, charts
and stored metadata. Unsupported content produces diagnostics; malformed,
protected or over-budget inputs raise errors. No OCR, page rendering or document
creation/editing is provided. See [format support](docs/formats.md).

[Quickstart](docs/usage.md) · [CLI](docs/cli.md) · [API](docs/api/index.md) ·
[Contributing](docs/contributing.md)

## License

Apache 2.0 © [SxA Lab](https://github.com/sxa-lab). See [NOTICE](NOTICE).
