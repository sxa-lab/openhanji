"""Support types, constants, and pure helpers for the HWPX parser.

Stateless helpers and shared definitions used by ``HwpxParser``.
"""

from __future__ import annotations

import json
import math
import posixpath
import xml.etree.ElementTree as ET
from collections.abc import Callable, Container
from dataclasses import dataclass, field

from openhanji.document import ParagraphStyle
from openhanji.exceptions import NotSupportedError
from openhanji.parsers.fields import hyperlink_command_target
from openhanji.parsers.hwpx_numbering import NumberingIndex
from openhanji.parsers.hwpx_revision_metadata import RevisionMetadata, revision_key


@dataclass
class CharShape:
    bold: bool = False
    italic: bool = False
    underline: bool = False
    font_size: float | None = None
    color: str | None = None
    font_face: str | None = None  # Hangul font face
    font_face_latin: str | None = None  # Latin font face
    reference: str | None = None


@dataclass
class ParaShape:
    outline_level: str = ""
    list_kind: str = ""  # "ordered" | "unordered" | ""
    align: str = ""
    level: int | None = None


_BULLET_NUM_FORMATS = frozenset({"BULLET", "DISC", "CIRCLE", "SQUARE", "NONE"})


@dataclass
class HeaderIndex:
    font_faces: dict[str, dict[str, str]] = field(default_factory=dict)
    char_shapes: dict[str, CharShape] = field(default_factory=dict)
    para_shapes: dict[str, ParaShape] = field(default_factory=dict)
    styles: dict[str, str] = field(default_factory=dict)
    # Numbering ID -> "ordered" | "unordered"
    numbering: dict[str, str] = field(default_factory=dict)
    numbering_source: NumberingIndex = field(default_factory=NumberingIndex)
    revision_metadata: RevisionMetadata = field(default_factory=RevisionMetadata)
    source_path: str | None = None
    formatting_definitions: list[dict[str, object]] = field(default_factory=list)
    ambiguous_fonts: set[tuple[str, str]] = field(default_factory=set)
    ambiguous_char_shapes: set[str] = field(default_factory=set)
    ambiguous_para_shapes: set[str] = field(default_factory=set)


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def control_properties(
    element: ET.Element, *, in_cell: bool
) -> dict[str, object] | None:
    tag = _strip_ns(element.tag)
    if tag in {"colPr", "pageHiding"}:
        return {"type": "layout_control"}
    if tag == "header" and in_cell:
        side = element.get("applyPageType")
        identifier = element.get("id", "")
        if side not in {"ODD", "EVEN"} or not identifier.isdecimal():
            return None
        node = element
        for expected in ("subList", "p"):
            if len(node) != 1 or _strip_ns(node[0].tag) != expected:
                return None
            node = node[0]
        if len(node) == 2:
            lines = node[1]
            if _strip_ns(lines.tag) != "linesegarray" or any(
                _strip_ns(line.tag) != "lineseg" or len(line) for line in lines
            ):
                return None
        elif len(node) != 1:
            return None
        if (
            _empty_text_run(node[0])
            and not any(child.attrib for child in node[0])
            and not "".join(element.itertext()).strip()
        ):
            return {
                "type": "header_declaration",
                "header_id": identifier,
                "apply_page_type": side,
            }
        return None
    if len(element) or (element.text or "").strip():
        return None
    if tag == "bookmark" and set(element.attrib) == {"name"}:
        name = element.attrib["name"]
        if name.strip():
            return {"type": "bookmark", "name": name}
    if tag == "newNum" and element.get("numType") == "PAGE":
        number = element.get("num", "")
        if (
            set(element.attrib) == {"num", "numType"}
            and 0 < len(number) <= 10
            and number.isascii()
            and number.isdecimal()
            and 0 < int(number) <= 0x7FFFFFFF
        ):
            return {"type": "page_number_restart", "number": int(number)}
    return None


def _extract_hyperlink_url(field_begin: ET.Element) -> str | None:
    """Return the URL from a fieldBegin[type=HYPERLINK] element, or None."""
    command = None
    for child in field_begin:
        if _strip_ns(child.tag) == "parameters":
            for param in child:
                if (
                    _strip_ns(param.tag) == "stringParam"
                    and param.get("name") == "Path"
                    and param.text
                ):
                    return param.text.strip()
                if (
                    _strip_ns(param.tag) == "stringParam"
                    and param.get("name") == "Command"
                    and param.text
                ):
                    command = param.text
    target = hyperlink_command_target(command) if command is not None else None
    return target if isinstance(target, str) else None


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

_SPACE_TAGS = frozenset({"tab", "nbSpace", "fwSpace"})


def _t_text(t: ET.Element) -> str:
    """Return the full text of an <hp:t> element.

    Hancom Office writes soft line breaks (Shift+Enter) and tabs *inside*
    <hp:t> as mixed content, e.g. ``<hp:t>first<hp:lineBreak/>second</hp:t>``.
    The text after each inline element is that element's tail, so reading only
    ``t.text`` drops everything after the first one. Line breaks become "\n"
    and space-like elements become " ", matching how they are handled when
    they appear outside <hp:t>; other inline markers are skipped but their
    tails are kept.
    """
    parts = [t.text or ""]
    for child in t:
        tag = _strip_ns(child.tag)
        if tag == "lineBreak":
            parts.append("\n")
        elif tag in _SPACE_TAGS:
            parts.append(" ")
        parts.append(child.tail or "")
    return "".join(parts)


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

# Notes retain their bodies as owned semantic content.
_NOTE_TAGS = frozenset({"footnote", "endnote", "footNote", "endNote"})
_EQUATION_TAGS = frozenset({"equation", "equationObject"})


class BoundedXmlBuilder(ET.TreeBuilder):
    """Bound XML structure as it is built and reject entity declarations."""

    def __init__(
        self,
        max_depth: int = 128,
        max_elements: int = 1_000_000,
        checkpoint: Callable[[], None] | None = None,
        *,
        context: str = "HWPX",
    ) -> None:
        super().__init__()
        self.max_depth = max_depth
        self.max_elements = max_elements
        self.depth = 0
        self.elements = 0
        self.checkpoint = checkpoint
        self.context = context

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        self.depth += 1
        self.elements += 1
        if self.checkpoint is not None and self.elements % 128 == 0:
            self.checkpoint()
        if self.depth > self.max_depth:
            raise NotSupportedError(
                f"{self.context} XML depth limit ({self.max_depth})"
            )
        if self.elements > self.max_elements:
            raise NotSupportedError(
                f"{self.context} XML element limit ({self.max_elements})"
            )
        return super().start(tag, attrs)

    def end(self, tag: str) -> ET.Element:
        elem = super().end(tag)
        self.depth -= 1
        return elem

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise NotSupportedError(f"{self.context} XML DTD declarations are unsupported")


_GEOMETRY_FIELDS = {
    "sz": (
        "size",
        {
            "width": ("width", "uint"),
            "height": ("height", "uint"),
            "widthRelTo": ("width_relative_to", "text"),
            "heightRelTo": ("height_relative_to", "text"),
        },
    ),
    "orgSz": (
        "original_size",
        {"width": ("width", "uint"), "height": ("height", "uint")},
    ),
    "curSz": (
        "current_size",
        {"width": ("width", "uint"), "height": ("height", "uint")},
    ),
    "offset": ("offset", {"x": ("x", "coordinate"), "y": ("y", "coordinate")}),
    "rotationInfo": (
        "rotation",
        {
            "angle": ("angle_degrees", "int"),
            "centerX": ("center_x", "coordinate"),
            "centerY": ("center_y", "coordinate"),
            "rotateimage": ("rotate_image", "bool"),
        },
    ),
    "flip": (
        "flip",
        {"horizontal": ("horizontal", "bool"), "vertical": ("vertical", "bool")},
    ),
    "imgClip": (
        "crop",
        {name: (name, "int") for name in ("left", "top", "right", "bottom")},
    ),
    "pos": (
        "anchor",
        {
            "horzOffset": ("x", "coordinate"),
            "vertOffset": ("y", "coordinate"),
            "horzRelTo": ("horizontal_reference", "text"),
            "vertRelTo": ("vertical_reference", "text"),
            "horzAlign": ("horizontal_alignment", "text"),
            "vertAlign": ("vertical_alignment", "text"),
            "treatAsChar": ("inline", "bool"),
            "flowWithText": ("flow_with_text", "bool"),
            "allowOverlap": ("allow_overlap", "bool"),
        },
    ),
}
_GEOMETRY_FIELDS.update(
    {
        tag: (target, {"x": ("x", "coordinate"), "y": ("y", "coordinate")})
        for tag, target in (
            ("startPt", "start"),
            ("endPt", "end"),
            ("pt0", "point0"),
            ("pt1", "point1"),
            ("pt2", "point2"),
            ("pt3", "point3"),
            ("center", "center"),
            ("ax1", "axis1"),
            ("ax2", "axis2"),
            ("start1", "start1"),
            ("end1", "end1"),
            ("start2", "start2"),
            ("end2", "end2"),
        )
    }
)


def _geometry_integer(value: str, kind: str) -> int:
    lexical = value.strip()
    digits = lexical.lstrip("+-")
    if (
        not digits.isascii()
        or not digits.isdecimal()
        or lexical[:2] in {"+-", "-+", "++", "--"}
    ):
        raise ValueError
    normalized = digits.lstrip("0") or "0"
    if len(normalized) > 10:
        raise ValueError
    number = int(normalized) * (-1 if lexical.startswith("-") else 1)
    minimum = 0 if kind == "uint" else -(2**31)
    maximum = 2**32 - 1 if kind in {"uint", "coordinate"} else 2**31 - 1
    if not minimum <= number <= maximum:
        raise ValueError
    return number


def geometry_properties(
    element: ET.Element,
    checkpoint: Callable[[], None],
    reserve_metadata: Callable[[int, str], None],
) -> tuple[dict[str, object], list[str]]:
    """Decode local source geometry without composing page coordinates."""
    result: dict[str, object] = {}
    unparsed: dict[str, object] = {}
    issues: list[str] = []
    unsigned_coordinates: list[str] = []
    children: dict[str, list[ET.Element]] = {}
    for child in element:
        checkpoint()
        children.setdefault(_strip_ns(child.tag), []).append(child)
    for tag, (key, attributes) in _GEOMETRY_FIELDS.items():
        candidates = children.get(tag, [])
        if not candidates:
            continue
        if len(candidates) != 1:
            unparsed[tag] = [dict(child.attrib) for child in candidates]
            issues.append(tag)
            continue
        child = candidates[0]
        values: dict[str, object] = {}
        invalid = False
        encoded_coordinates: list[str] = []
        for name, (target, kind) in attributes.items():
            checkpoint()
            value = child.get(name)
            if value is None:
                continue
            try:
                if kind == "text":
                    values[target] = value
                elif kind == "bool":
                    if value not in {"0", "1", "true", "false"}:
                        raise ValueError
                    values[target] = value in {"1", "true"}
                else:
                    number = _geometry_integer(value, kind)
                    values[target] = number
                    if kind == "coordinate" and number > 2**31 - 1:
                        encoded_coordinates.append(f"{key}.{target}")
            except ValueError:
                invalid = True
        if invalid:
            unparsed[tag] = dict(child.attrib)
            issues.append(tag)
        elif values:
            result[key] = values
            unsigned_coordinates.extend(encoded_coordinates)
    if _strip_ns(element.tag) == "polygon" and "pt" in children:
        reserve_metadata(
            len(json.dumps({"points": []})), "HWPX polygon geometry byte limit"
        )
        points = []
        invalid = False
        encoded_coordinates = []
        for index, point in enumerate(children["pt"]):
            checkpoint()
            try:
                point_values = {
                    axis: _geometry_integer(point.attrib[axis], "coordinate")
                    for axis in ("x", "y")
                }
            except (KeyError, ValueError):
                invalid = True
            else:
                reserve_metadata(
                    len(json.dumps(point_values)) + (2 if index else 0),
                    "HWPX polygon geometry byte limit",
                )
                points.append(point_values)
                for axis, coordinate in point_values.items():
                    if coordinate <= 2**31 - 1:
                        continue
                    marker = f"points[{index}].{axis}"
                    if not encoded_coordinates:
                        reserve_metadata(
                            len(json.dumps({"unsigned_coordinates": []})),
                            "HWPX polygon geometry byte limit",
                        )
                    reserve_metadata(
                        len(json.dumps(marker)) + (2 if encoded_coordinates else 0),
                        "HWPX polygon geometry byte limit",
                    )
                    encoded_coordinates.append(marker)
        if invalid:
            unparsed["pt"] = [dict(point.attrib) for point in children["pt"]]
            issues.append("pt")
        else:
            result["points"] = points
            unsigned_coordinates.extend(encoded_coordinates)
    transforms = []
    kinds = {
        "transMatrix": "translation",
        "scaMatrix": "scale",
        "rotMatrix": "rotation",
    }
    for rendering in children.get("renderingInfo", []):
        for index, matrix in enumerate(rendering):
            checkpoint()
            tag = _strip_ns(matrix.tag)
            try:
                if tag not in kinds:
                    raise ValueError
                coefficients = [float(matrix.attrib[f"e{i}"]) for i in range(1, 7)]
                if not all(math.isfinite(value) for value in coefficients):
                    raise ValueError
            except (KeyError, ValueError, OverflowError):
                unparsed[f"renderingInfo/{tag}[{index}]"] = dict(matrix.attrib)
                issues.append("renderingInfo")
            else:
                transforms.append({"kind": kinds[tag], "matrix": coefficients})
    if transforms:
        result["transforms"] = transforms
    if unparsed:
        result["unparsed"] = unparsed
    if unsigned_coordinates:
        result["unsigned_coordinates"] = unsigned_coordinates
    if result:
        result["unit"] = "hwpunit"
    return result, issues


def local_properties(
    element: ET.Element, content_tags: Container[str], checkpoint: Callable[[], None]
) -> list[dict[str, object]]:
    """Retain local source properties without duplicating owned content."""
    properties: list[dict[str, object]] = []
    pending = [(child, properties) for child in reversed(element)]
    while pending:
        child, destination = pending.pop()
        checkpoint()
        if _strip_ns(child.tag) in content_tags:
            continue
        children: list[dict[str, object]] = []
        destination.append(
            {
                "tag": child.tag,
                "attributes": dict(child.attrib),
                "text": child.text,
                "tail": child.tail,
                "children": children,
            }
        )
        pending.extend((nested, children) for nested in reversed(child))
    return properties


def select_chart_alternatives(
    root: ET.Element,
    locations: dict[int, str],
    source: str,
    checkpoint: Callable[[], None],
) -> tuple[list[dict[str, object]], set[int]]:
    annotations: list[dict[str, object]] = []
    inactive: set[int] = set()
    namespace = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    chart_namespace = "http://www.hancom.co.kr/hwpml/2016/ooxmlchart"
    for switch in list(root.iter()):
        checkpoint()
        if switch.tag != "{" + namespace + "}switch" or len(switch) != 2:
            continue
        case, default = switch
        if (
            case.tag != "{" + namespace + "}case"
            or default.tag != "{" + namespace + "}default"
            or case.get("{" + namespace + "}required-namespace") != chart_namespace
            or len(case) != 1
            or len(default) != 1
        ):
            continue
        chart, ole = case[0], default[0]
        if (
            chart.tag != "{" + namespace + "}chart"
            or ole.tag != "{" + namespace + "}ole"
            or not chart.get("id")
            or chart.get("id") != ole.get("id")
        ):
            continue
        annotations.append(
            {
                "type": "compatibility_alternative",
                "source": source,
                "source_ref": locations[id(default)],
                "selected_source_ref": locations[id(case)],
                "required_namespace": chart_namespace,
                "xml": ET.tostring(default, encoding="unicode"),
            }
        )
        for element in default.iter():
            checkpoint()
            inactive.add(id(element))
        # Locations are indexed before selection; following source paths stay stable.
        switch.remove(default)
    return annotations, inactive


def _empty_text_run(element: ET.Element) -> bool:
    return _strip_ns(element.tag) == "run" and all(
        _strip_ns(child.tag) == "t" and not child.text and len(child) == 0
        for child in element
    )


def character_revision_snapshot(
    element: ET.Element, index: HeaderIndex, supported_markers: set[int]
) -> dict[str, object] | None:
    change_id = revision_key(element.get("charTcId"))
    if change_id is None or change_id == 0:
        return None
    changes = index.revision_metadata.changes.get(change_id, [])
    if len(changes) != 1 or changes[0].get("formatting_status") != "resolved":
        return None
    change = changes[0]
    attributes = change["attributes"]
    assert isinstance(attributes, dict)
    if attributes.get("type") != "CharShape":
        return None
    original_id = revision_key(attributes.get("charshapeID"))
    current_id = revision_key(element.get("charPrIDRef"))
    original = index.char_shapes.get(str(original_id))
    current = index.char_shapes.get(str(current_id))
    if original is None or current is None:
        return None
    memo_id = None
    for child in element:
        if _strip_ns(child.tag) == "ctrl" and len(child) == 1:
            field = child[0]
            if (
                _strip_ns(field.tag) == "fieldBegin"
                and id(field) in supported_markers
                and field.get("type") == "MEMO"
                and memo_id is None
            ):
                memo_id = revision_key(field.get("id"))
            elif (
                _strip_ns(field.tag) == "fieldEnd"
                and memo_id is not None
                and revision_key(field.get("beginIDRef")) == memo_id
            ):
                memo_id = None
            else:
                return None
        elif any(
            id(node) not in supported_markers
            and _strip_ns(node.tag)
            not in {"t", "lineBreak", "tab", "nbSpace", "fwSpace"}
            for node in child.iter()
        ):
            return None
    if memo_id is not None:
        return None
    return {
        "kind": "character",
        "change_id": str(change_id),
        "source": change["source"],
        "change_ref": change["source_ref"],
        "original_character_shape_id": str(original_id),
        "original": {
            "bold": original.bold,
            "italic": original.italic,
            "underline": original.underline,
            "font_size": original.font_size,
            "color": original.color,
            "font_face": original.font_face,
        },
    }


def paragraph_revision_snapshot(
    element: ET.Element, index: HeaderIndex
) -> dict[str, object] | None:
    change_id = revision_key(element.get("paraTcId"))
    if change_id is None or change_id == 0:
        return None
    changes = index.revision_metadata.changes.get(change_id, [])
    if len(changes) != 1 or changes[0].get("formatting_status") != "resolved":
        return None
    change = changes[0]
    attributes = change["attributes"]
    assert isinstance(attributes, dict)
    if attributes.get("type") != "ParaShape":
        return None
    original_id = revision_key(attributes.get("parashapeID"))
    current_id = revision_key(element.get("paraPrIDRef", element.get("paraPrIdRef")))
    original = index.para_shapes.get(str(original_id))
    current = index.para_shapes.get(str(current_id))
    if original is None or current is None:
        return None
    old_heading = index.numbering_source.shapes.get(str(original_id))
    new_heading = index.numbering_source.shapes.get(str(current_id))
    if old_heading is None or new_heading is None:
        return None
    numbering_added = (
        old_heading.get("type", "NONE") == "NONE"
        and new_heading.get("type") == "NUMBER"
        and revision_key(new_heading.get("level", "0")) == 0
        and not original.outline_level
        and not original.list_kind
        and current.list_kind == "ordered"
        and current.level == 0
    )
    original_numbering = revision_key(old_heading.get("idRef"))
    numbering_level_changed = (
        old_heading.get("type") == new_heading.get("type") == "NUMBER"
        and original_numbering is not None
        and original_numbering > 0
        and original_numbering == revision_key(new_heading.get("idRef"))
        and original.list_kind == current.list_kind == "ordered"
        and not original.outline_level
        and not current.outline_level
        and original.level is not None
        and current.level is not None
        and 0 <= original.level < 7
        and 0 <= current.level < 7
        and original.level != current.level
    )
    if not numbering_added and old_heading.get("type", "NONE") != new_heading.get(
        "type", "NONE"
    ):
        return None
    if old_heading.get("type", "NONE") != "NONE":
        for key in ("idRef", "level"):
            if key == "level" and numbering_level_changed:
                continue
            old_value = revision_key(old_heading.get(key))
            if old_value is None or old_value != revision_key(new_heading.get(key)):
                return None
    alignments = {
        "LEFT", "CENTER", "RIGHT", "JUSTIFY", "DISTRIBUTE", "DISTRIBUTE_SPACE",
    }
    if (
        original.align not in alignments
        or current.align not in alignments
        or (
            not numbering_added
            and not numbering_level_changed
            and (original.outline_level, original.list_kind, original.level)
            != (current.outline_level, current.list_kind, current.level)
        )
    ):
        return None
    original_values: dict[str, object] = {"align": original.align}
    if numbering_added:
        original_values.update(style=ParagraphStyle.BODY, level=0)
    elif numbering_level_changed:
        original_values["level"] = original.level
    return {
        "kind": "paragraph",
        "change_id": str(change_id),
        "source": change["source"],
        "change_ref": change["source_ref"],
        "original_paragraph_shape_id": str(original_id),
        "original": original_values,
    }
