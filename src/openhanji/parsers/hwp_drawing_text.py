"""HWP drawing definitions and text-list ownership."""

from __future__ import annotations

import json
import struct
from collections.abc import Callable
from typing import TYPE_CHECKING

from openhanji.parsers.hwp_records import control_id

if TYPE_CHECKING:
    from openhanji.parsers.hwp import Node


def line_geometry(
    node: Node, checkpoint: Callable[[], None]
) -> dict[str, object] | None:
    checkpoint()
    if len(node.children) != 1:
        return None
    definition = node.children[0]
    if definition.record.tag != 78 or definition.children:
        return None
    data = definition.record.payload
    if len(data) not in {18, 20} or any(data[18:]):
        return None
    x0, y0, x1, y1, flags = struct.unpack_from("<4iH", data)
    return {
        "start": {"x": x0, "y": y0},
        "end": {"x": x1, "y": y1},
        "line_flags": flags,
    }


def rectangle_geometry(data: bytes) -> dict[str, object] | None:
    if len(data) != 33:
        return None
    # Stored x/y pairs match the corresponding HWPX pt0–pt3 elements.
    return {
        f"point{index}": dict(
            zip(("x", "y"), struct.unpack_from("<ii", data, 1 + 8 * index))
        )
        for index in range(4)
    }


def arc_geometry(
    node: Node, checkpoint: Callable[[], None]
) -> dict[str, object] | None:
    data = _text_shape_definition(node, 81, checkpoint)
    if data is None or len(data) != 25 or data[0] != 0:
        return None
    # Paired Web-saved HWP/HWPX records use one type byte, then interleaved x/y.
    return {
        name: dict(zip(("x", "y"), struct.unpack_from("<ii", data, 1 + 8 * index)))
        for index, name in enumerate(("center", "axis1", "axis2"))
    }


def polygon_geometry(
    node: Node,
    checkpoint: Callable[[], None],
    reserve_metadata: Callable[[int, str], None],
) -> dict[str, object] | None:
    data = _text_shape_definition(node, 82, checkpoint)
    if data is None or len(data) < 8:
        return None
    count = struct.unpack_from("<i", data)[0]
    # The producer writes a 32-bit count, interleaved pairs and four zero bytes.
    if count < 0 or len(data) != 8 + count * 8 or any(data[-4:]):
        return None
    reserve_metadata(len(json.dumps({"points": []})), "HWP polygon geometry byte limit")
    points = []
    for index in range(count):
        checkpoint()
        x, y = struct.unpack_from("<ii", data, 4 + index * 8)
        point = {"x": x, "y": y}
        reserve_metadata(
            len(json.dumps(point)) + (2 if index else 0),
            "HWP polygon geometry byte limit",
        )
        points.append(point)
    return {"points": points}


def drawing_text_list(node: Node, checkpoint: Callable[[], None]) -> list[Node] | None:
    definition_tag = {"$rec": 79, "$ell": 80, "$arc": 81, "$pol": 82}.get(
        control_id(node.record.payload)
    )
    if definition_tag is None:
        return None
    header: Node | None = None
    definition: Node | None = None
    paragraphs: list[Node] = []
    for child in node.children:
        checkpoint()
        tag = child.record.tag
        if tag == 72:
            if header is not None or definition is not None:
                return None
            header = child
        elif tag == 66:
            if header is None or definition is not None:
                return None
            paragraphs.append(child)
        elif tag == definition_tag:
            if header is None or definition is not None:
                return None
            definition = child
        elif header is not None and definition is None:
            return None
    if header is None or definition is None or len(header.record.payload) < 8:
        return None
    if struct.unpack_from("<i", header.record.payload)[0] != len(paragraphs):
        return None
    return paragraphs


def _text_shape_definition(
    node: Node, tag: int, checkpoint: Callable[[], None]
) -> bytes | None:
    definition: bytes | None = None
    has_text = False
    for child in node.children:
        checkpoint()
        if child.record.tag == tag and not child.children and definition is None:
            definition = child.record.payload
        elif child.record.tag in {66, 72}:
            has_text = True
        else:
            return None
    if has_text and drawing_text_list(node, checkpoint) is None:
        return None
    return definition


def ellipse_geometry(
    node: Node, checkpoint: Callable[[], None]
) -> dict[str, object] | None:
    data = _text_shape_definition(node, 80, checkpoint)
    if data is None or len(data) != 60:
        return None
    # HWP 5.0 revision 1.3, tables 96–97: seven signed coordinate pairs.
    if struct.unpack_from("<I", data)[0] != 0:
        return None
    return {
        name: dict(zip(("x", "y"), struct.unpack_from("<ii", data, 4 + index * 8)))
        for index, name in enumerate(
            ("center", "axis1", "axis2", "start1", "end1", "start2", "end2")
        )
    }
