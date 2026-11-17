"""Support types, constants, and pure helpers for the HWPX parser.

Stateless helpers and shared definitions used by ``HwpxParser``.
"""

from __future__ import annotations

import posixpath
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field

from openhanji.document import ParagraphStyle
from openhanji.exceptions import NotSupportedError
from openhanji.parsers.hwpx_revision_metadata import RevisionMetadata


@dataclass
class CharShape:
    bold: bool = False
    italic: bool = False
    underline: bool = False
    font_size: float | None = None
    color: str | None = None
    font_face: str | None = None  # Hangul font face
    font_face_latin: str | None = None  # Latin font face


@dataclass
class ParaShape:
    outline_level: str = ""
    list_kind: str = ""  # "ordered" | "unordered" | ""
    align: str = ""  # "left" | "center" | "right" | "justify" | ""


_BULLET_NUM_FORMATS = frozenset({"BULLET", "DISC", "CIRCLE", "SQUARE", "NONE"})


@dataclass
class HeaderIndex:
    font_faces: dict[str, dict[str, str]] = field(default_factory=dict)
    char_shapes: dict[str, CharShape] = field(default_factory=dict)
    para_shapes: dict[str, ParaShape] = field(default_factory=dict)
    styles: dict[str, str] = field(default_factory=dict)
    # Numbering ID -> "ordered" | "unordered"
    numbering: dict[str, str] = field(default_factory=dict)
    revision_metadata: RevisionMetadata = field(default_factory=RevisionMetadata)


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _extract_hyperlink_url(field_begin: ET.Element) -> str | None:
    """Return the URL from a fieldBegin[type=HYPERLINK] element, or None."""
    for child in field_begin:
        if _strip_ns(child.tag) == "parameters":
            for param in child:
                if (
                    _strip_ns(param.tag) == "stringParam"
                    and param.get("name") == "Path"
                    and param.text
                ):
                    return param.text.strip()
    return None


def _resolve_part(base_path: str, href: str) -> str:
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_path), href))


_HEADING_STYLES = {
    "1": ParagraphStyle.HEADING1,
    "2": ParagraphStyle.HEADING2,
    "3": ParagraphStyle.HEADING3,
    "4": ParagraphStyle.HEADING4,
    "5": ParagraphStyle.HEADING5,
    "6": ParagraphStyle.HEADING6,
}

# Font faces considered heading candidates by the optional heading heuristic.
_HEADING_FONT_FACES = frozenset(
    {
        "HY헤드라인M",
        "HY헤드라인B",
        "HY울릉도M",
        "HY견고딕",
        "바탕",
    }
)

# Font faces excluded from heading inference, regardless of size or weight.
_BODY_FONT_FACES = frozenset(
    {
        "맑은 고딕",
    }
)

_SPACE_TAGS = frozenset({"tab", "nbSpace", "fwSpace"})

_SKIP_TAGS = frozenset(
    {
        "linesegarray",
        "lineseg",
        "charShape",
        "paraShape",
        "secPr",
        "borderFill",
        "fillBrush",
        "trackChange",
        "fieldBegin",
        "fieldEnd",
        "pageNum",
        "cellAddr",
        "cellSpan",
        "cellSz",
        "cellMargin",
        "sz",
        "pos",
        "outMargin",
        "inMargin",
        "rotationInfo",
        "orgSz",
        "curSz",
        "flip",
        "offset",
        "stringParam",
        "head",
    }
)

_INLINE_OBJECT_TAGS = frozenset({"tbl", "pic", "img", "image"})
_TEXT_BOX_TAGS = frozenset({"gso", "drawText"})

# Tags whose text content is extracted with a label prefix.
_NOTE_TAGS = frozenset({"footnote", "endnote", "footNote", "endNote"})
_EQUATION_TAGS = frozenset({"equation", "equationObject"})


class BoundedXmlBuilder(ET.TreeBuilder):
    """Bound XML structure as it is built and reject entity declarations."""

    def __init__(
        self,
        max_depth: int = 128,
        max_elements: int = 1_000_000,
        checkpoint: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.max_depth = max_depth
        self.max_elements = max_elements
        self.depth = 0
        self.elements = 0
        self.checkpoint = checkpoint

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        self.depth += 1
        self.elements += 1
        if self.checkpoint is not None and self.elements % 128 == 0:
            self.checkpoint()
        if self.depth > self.max_depth:
            raise NotSupportedError(f"HWPX XML depth limit ({self.max_depth})")
        if self.elements > self.max_elements:
            raise NotSupportedError(f"HWPX XML element limit ({self.max_elements})")
        return super().start(tag, attrs)

    def end(self, tag: str) -> ET.Element:
        elem = super().end(tag)
        self.depth -= 1
        return elem

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise NotSupportedError("HWPX XML DTD declarations are unsupported")
