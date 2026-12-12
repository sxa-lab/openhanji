"""BaseParser ABC, all format parsers implement parse(path) -> Document."""

from __future__ import annotations

import abc
import pathlib
import warnings
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from openhanji.diagnostics import ExtractionReport
from openhanji.document import Document

HeadingDetection = Literal["auto", "structural", "none"]


@runtime_checkable
class MetadataProtocol(Protocol):
    """Metadata required by the document interface."""

    @property
    def title(self) -> str | None: ...

    @property
    def author(self) -> str | None: ...

    @property
    def created_at(self) -> datetime | None: ...

    @property
    def modified_at(self) -> datetime | None: ...

    @property
    def page_count(self) -> int | None: ...

    @property
    def subject(self) -> str | None: ...

    @property
    def keywords(self) -> Sequence[str]: ...


@runtime_checkable
class DocumentProtocol(Protocol):
    """Structural protocol satisfied by all openhanji document model types."""

    @property
    def metadata(self) -> MetadataProtocol: ...

    @property
    def paragraphs(self) -> Sequence[object]: ...

    @property
    def tables(self) -> Sequence[object]: ...

    @property
    def images(self) -> Sequence[object]: ...

    def to_markdown(self) -> str: ...
    def to_text(self) -> str: ...


class BaseParser(abc.ABC):
    def __init__(
        self,
        strict: bool = False,
        with_images: bool = False,
        heading_detection: HeadingDetection = "structural",
    ) -> None:
        if heading_detection == "auto":
            warnings.warn(
                "heading_detection='auto' is deprecated and now aliases 'structural'; "
                "font, size and style-name inference is no longer applied.",
                DeprecationWarning,
                stacklevel=2,
            )
            heading_detection = "structural"
        self.max_diagnostics = 10_000
        self.report = ExtractionReport(max_diagnostics=self.max_diagnostics)
        self.strict = strict
        self.with_images = with_images
        self.heading_detection: HeadingDetection = heading_detection

    @abc.abstractmethod
    def parse(self, path: pathlib.Path) -> Document: ...


if TYPE_CHECKING:
    HancomDocument = DocumentProtocol
    HancomMetadata = MetadataProtocol


def _deprecated_protocol(name: str) -> object:
    aliases = {"HancomDocument": DocumentProtocol, "HancomMetadata": MetadataProtocol}
    if name not in aliases:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    replacement = aliases[name]
    warnings.warn(
        f"{name} is deprecated in OpenHanji 0.1.1. Use {replacement.__name__}.",
        DeprecationWarning,
        stacklevel=3,
    )
    return replacement


def __getattr__(name: str) -> object:
    return _deprecated_protocol(name)
