"""Verified native drawing text-list ownership, independent of geometry."""

from __future__ import annotations

import struct
from collections.abc import Callable
from typing import TYPE_CHECKING

from openhanji.parsers.hwp_records import control_id

if TYPE_CHECKING:
    from openhanji.parsers.hwp import Node


def ellipse_text_list(node: Node, checkpoint: Callable[[], None]) -> list[Node] | None:
    if control_id(node.record.payload) != "$ell":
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
        elif tag == 80:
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
