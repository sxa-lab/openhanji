# Legacy JSON migration

The `flat` and `structured` JSON modes are deprecated compatibility projections.
Use `Document.to_json(schema_version=2)` for the replacement document schema.
Existing consumers can keep selecting their legacy mode during the compatibility
window while they update their field handling.

## Retirement policy

The compatibility window is **six calendar months from the publication date of
the first version containing the replacement schema**. The replacement version
has not yet been published, so **the clock has not started and no retirement date
is set**. Development, installation, import, and today's date do not start or
restart that clock. This document does not announce a release.

Once that release is published, its actual publication date will be recorded in
`openhanji.compatibility.REPLACEMENT_RELEASE_DATE`. The deadline uses the same day
six months later, clamped to the last day of the target month when necessary.
For example, an August 31 publication would retire the modes on February 28 (or
February 29 in a leap year). This is calendar-month arithmetic, not 180 days.
The recorded publication date and deadline stay fixed for subsequent versions.

Legacy JSON calls emit `DeprecationWarning` with the migration action and current
policy. Python normally hides this warning category; use `python -Wd` or your
application's warning configuration to see it. The notice alone does not remove
the legacy serializer.

## Updating consumers

```python
# Before: deprecated compatibility projection
legacy = doc.to_json(mode="structured")

# After: explicit replacement schema, resource references by default
rich = doc.to_json(schema_version=2)
# Optional self-contained payloads for loaded images:
inline = doc.to_json(schema_version=2, asset_policy="inline")
```

Schema 2 contains `schema_version`, `metadata`, `report`, `sections`, `nodes`,
and `resources`. Validate against the packaged
`openhanji/schemas/document-v2.schema.json`.

| Legacy representation | Migration action |
| --- | --- |
| Flat top-level `body` or nested section blocks | Resolve section region IDs against `nodes`; child references identify one owning node rather than duplicate nested objects. |
| Table cells containing nested block objects | Follow cell `children` IDs; retain logical coordinates/spans and caption child references. |
| Images with repeated inline `data` | Resolve `resource_id` against `resources`. Reference policy records digest/format/size but no payload or file URL. Load images at parse time, then select inline policy or call `export_assets()` when bytes are needed. |
| Flattened note/caption/equation text | Consume run `semantic`, run child IDs, and `caption_children` when structure matters; readable projections remain available. |
| Unsupported source information absent | Inspect section `annotations` and semantic unsupported-control payloads where available; preservation does not imply interpretation. |
| No extraction status in JSON | Inspect `report.status` and diagnostics. A complete report is not a fidelity guarantee. |
| Keys used to guess the output format | Read `schema_version` explicitly. |

Ownership IDs describe the current extracted tree and source-part association;
optional source locations identify decoded records or XML elements. These are
not persistent document identifiers or physical file offsets. Legacy
`mode` selects schema 1 projections; schema 2 does not use that mode switch.
`asset_policy` controls schema 2 resources, not legacy image serialization.

Keep a representative HWP and HWPX corpus when migrating, including nested tables,
headers, footers, and non-text content used by your application. Compare the
content your application actually consumes before switching its default. Legacy
projections can omit richer information; do not use them as a lossless conversion
of the replacement schema.

**Older HWP input support is unaffected.** This retirement policy concerns JSON
output modes, not the ability to parse older HWP files or HWPX files.
