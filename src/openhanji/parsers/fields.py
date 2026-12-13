"""Stored field instructions shared by the native document parsers."""

from __future__ import annotations

import re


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
