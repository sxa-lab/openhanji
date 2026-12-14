"""Stored field instructions shared by the HWP and HWPX parsers."""

from __future__ import annotations

import re

from openhanji.exceptions import CorruptedFileError
from openhanji.parsers.hwp_records import Reader


def native_field_name(data: bytes, context: str) -> str | None:
    """Decode one flat string parameter with IDs 0x021B and 0x4000."""
    reader = Reader(data, context)
    try:
        if (reader.number("H"), reader.number("h"), reader.number("H")) != (
            0x021B,
            1,
            0,
        ):
            return None
        if (reader.number("H"), reader.number("H")) != (0x4000, 1):
            return None
        name = reader.string()
    except CorruptedFileError:
        return None
    return name if reader.pos == len(data) else None


def hyperlink_command_target(command: str) -> str | None:
    """Decode explicit web/mail targets and same-document bookmark commands."""
    parts = re.split(r"(?<!\\);", command)
    if len(parts) > 1:
        if len(parts) == 5 and not parts[-1]:
            parts.pop()
        if (
            len(parts) != 4
            or parts[1] not in {"0", "1", "2", "3"}
            or parts[2] not in {"0", "1", "2", "3", "4", "5"}
            or parts[3] not in {"0", "1", "2"}
        ):
            return None
    target = re.sub(r"\\([:?;#\\])", r"\1", parts[0])
    # Hancom Command: PATH;link kind;object kind;window option.
    if len(parts) == 4 and parts[1:3] == ["0", "0"]:
        return "#" + target[1:] if target.startswith("?") and len(target) > 1 else None
    kind = parts[1] if len(parts) == 4 else None
    if kind in {None, "1"} and target.lower().startswith(("https://", "http://")):
        return target
    if kind in {None, "2"} and target.lower().startswith("mailto:"):
        return target
    return None
