from typing import TYPE_CHECKING

from openhanji.parsers.base import (
    BaseParser,
    DocumentProtocol,
    HeadingDetection,
    MetadataProtocol,
    _deprecated_protocol,
)

__all__ = [
    "BaseParser",
    "DocumentProtocol",
    "MetadataProtocol",
    "HancomDocument",
    "HeadingDetection",
]

if TYPE_CHECKING:
    HancomDocument = DocumentProtocol


def __getattr__(name: str) -> object:
    if name == "HancomDocument":
        return _deprecated_protocol(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
