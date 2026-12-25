from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from openhanji.characters import decode_hanyang_pua
from openhanji.document import (
    Cell,
    Chart,
    Document,
    Drawing,
    ImageRef,
    Metadata,
    Paragraph,
    ParagraphStyle,
    Row,
    Run,
    Section,
    Table,
)
from openhanji.exceptions import (
    CorruptedFileError,
    ExtractionCancelledError,
    NotSupportedError,
    OpenHanjiError,
    ProtectedDocumentError,
    UnknownRecordError,
)
from openhanji.inputs import Input
from openhanji.inspection import inspect_document
from openhanji.options import ParseOptions, ResourceLimits, SectionProgress
from openhanji.parsers.base import (
    DocumentProtocol,
    MetadataProtocol,
    _deprecated_protocol,
)
from openhanji.resources import Resource, ResourceReference, load_resources
from openhanji.streaming import SectionEvent, SectionStream, iter_sections

__version__ = "0.1.1"
__all__ = [
    "DocumentProtocol",
    "MetadataProtocol",
    "HancomDocument",
    "decode_hanyang_pua",
    "open",
    "ExtractionCancelledError",
    "Resource",
    "ResourceReference",
    "load_resources",
    "iter_sections",
    "inspect_document",
    "ParseOptions",
    "ResourceLimits",
    "SectionProgress",
    "SectionEvent",
    "SectionStream",
    "Document",
    "Chart",
    "Drawing",
    "Section",
    "Paragraph",
    "Run",
    "Table",
    "Row",
    "Cell",
    "ImageRef",
    "Metadata",
    "ParagraphStyle",
    "OpenHanjiError",
    "ProtectedDocumentError",
    "NotSupportedError",
    "CorruptedFileError",
    "UnknownRecordError",
]


def open(
    path: Input,
    *,
    max_input_bytes: int | None = None,
    strict: bool | None = None,
    with_images: bool | None = None,
    heading_detection: Literal["auto", "structural", "none"] | None = None,
    options: ParseOptions | None = None,
) -> Document:
    """Extract eagerly using the same bounded section pipeline as iter_sections.

    Explicit legacy keyword arguments override their ParseOptions equivalents.
    """
    selected = options or ParseOptions()
    if strict is not None:
        selected = replace(selected, strict=strict)
    if with_images is not None:
        selected = replace(selected, with_images=with_images)
    if heading_detection is not None:
        selected = replace(selected, heading_detection=heading_detection)
    if max_input_bytes is not None:
        selected = replace(
            selected, limits=replace(selected.limits, input_bytes=max_input_bytes)
        )
    with iter_sections(path, options=selected) as stream:
        sections = [event.section for event in stream]
        return Document(
            metadata=stream.metadata, sections=sections, report=stream.report
        )


if TYPE_CHECKING:
    HancomDocument = DocumentProtocol


def __getattr__(name: str) -> object:
    if name == "HancomDocument":
        return _deprecated_protocol(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
