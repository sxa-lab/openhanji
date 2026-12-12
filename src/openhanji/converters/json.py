"""Compatibility entry point for the legacy JSON projections."""

from openhanji.document import Document, JsonMode

__all__ = ["JsonMode", "to_json"]


def to_json(doc: Document, indent: int = 2, *, mode: JsonMode = "flat") -> str:
    return doc.to_json(indent=indent, mode=mode)
