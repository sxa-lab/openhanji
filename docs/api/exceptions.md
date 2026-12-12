# Exceptions

Catch `OpenHanjiError` for parser failures. Missing filesystem paths can raise
`FileNotFoundError`; invalid API options can raise `ValueError`. User progress
and cancellation callbacks propagate their own exceptions.

```python
import openhanji

try:
    doc = openhanji.open("document.hwp")
except FileNotFoundError:
    print("Input file not found")
except openhanji.OpenHanjiError as exc:
    print(f"Extraction failed: {exc}")
```

## Hierarchy

```text
OpenHanjiError
├── NotSupportedError
│   └── ProtectedDocumentError
├── CorruptedFileError
├── UnknownRecordError
└── ExtractionCancelledError
```

## `OpenHanjiError`

::: openhanji.exceptions.OpenHanjiError

Base class for parser errors.

## `NotSupportedError`

::: openhanji.exceptions.NotSupportedError

Unsupported formats/versions, resource-limit violations and unsupported security
modes. Container signatures select the parser; an unrecognized container cannot
be made readable by changing its extension.

## `ProtectedDocumentError`

::: openhanji.exceptions.ProtectedDocumentError

Recognized encrypted, DRM or other unsupported document protection.
Recognized distribution-document decoding is a separate supported path.

## `CorruptedFileError`

::: openhanji.exceptions.CorruptedFileError

Malformed required structures, including invalid containers, truncated records,
invalid compressed data, malformed section XML and contradictory table spans.
Required-data failures apply in default and strict mode. Malformed optional fields that can be skipped produce diagnostics in default
mode and errors in strict mode.

## `UnknownRecordError`

::: openhanji.exceptions.UnknownRecordError

Strict-mode rejection of recognized unsupported records, objects or semantics.
Default mode retains available supported content and records diagnostics.
Unknown HWPX wrappers can still be traversed; strict mode is not complete schema
validation.

## `ExtractionCancelledError`

::: openhanji.exceptions.ExtractionCancelledError

Cooperative cancellation requested through `ParseOptions.cancelled`.
