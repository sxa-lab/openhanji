# Exceptions

All user-facing exceptions raised by `openhanji` inherit from
`OpenHanjiError`, so a single catch handles every parser-level
failure:

```python
import openhanji

try:
    doc = openhanji.open("document.hwpx", strict=True)
except openhanji.OpenHanjiError as e:
    log.error("openhanji failed: %s", e)
```

Note that `FileNotFoundError` (raised by `openhanji.open()` when the
path doesn't exist) is a **standard library** exception and is **not**
an `OpenHanjiError` subclass. Catch it separately if you need to
distinguish "file missing" from "file present but unparseable".

## Hierarchy

```
Exception
└── OpenHanjiError
    ├── NotSupportedError
    ├── CorruptedFileError
    └── UnknownRecordError
```

---

## `OpenHanjiError`

::: openhanji.exceptions.OpenHanjiError

The base class. Catch this to handle every parser-level failure with
one `except` clause. Direct instances are not raised by the library —
only the subclasses below are.

---

## `NotSupportedError`

::: openhanji.exceptions.NotSupportedError

Raised for unsupported extensions such as `.cell`, `.show`, `.doc`, `.docx`,
and `.pdf`. The HWP parser also uses this error for recognized unsupported
versions, protection modes, and documented resource limits. A malformed `.hwp`
is a `CorruptedFileError`, rather than an unsupported-extension error.

---

## `CorruptedFileError`

::: openhanji.exceptions.CorruptedFileError

Raised when required file structure cannot be interpreted safely. HWP cases
include invalid OLE/FileHeader, missing required streams, corrupt DEFLATE,
truncated records, and contradictory cell spans. Existing HWPX cases include:

- The HWPX file is not a valid zip.
- Required XML parts (`content.hpf`, `header.xml`, at least one
  `section*.xml`) are missing.
- An XML part is not well-formed.

For HWP required data, raised in **both** strict and non-strict modes — corruption is never
recoverable by skipping content, since the corruption affects the
overall document structure rather than a specific element.

---

## `UnknownRecordError`

::: openhanji.exceptions.UnknownRecordError

The HWP parser raises this in **strict mode only** for unsupported records,
controls, unresolved content references, or optional metadata loss. Default
mode logs contextual warnings and skips unsupported subtrees.

The intended HWPX contract describes this error when an XML element appears
that the parser doesn't have a handler for and isn't in the
`_SKIP_TAGS` skip list.

In default (non-strict) mode, the same condition produces a `WARNING`
log entry instead and the element is skipped. This is what makes the
default mode robust against HWPX files, which routinely
contain undocumented or version-specific elements.

The exception message identifies the unrecognised element and its
parent context, so strict-mode callers can diagnose what triggered
the failure:

```python
try:
    doc = openhanji.open("weird.hwpx", strict=True)
except openhanji.UnknownRecordError as e:
    log.error("strict-mode parse failed: %s", e)
    # fall back to lossy parse
    doc = openhanji.open("weird.hwpx", strict=False)
```

The "fall back to non-strict" pattern is common in pipelines that
want to know about unknown content but don't want it to fail the
batch.
