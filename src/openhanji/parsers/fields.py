"""Stored field instructions shared by the HWP and HWPX parsers."""

from __future__ import annotations

import re

from openhanji.exceptions import CorruptedFileError
from openhanji.parsers.hwp_records import Reader


def native_field_name(data: bytes, context: str) -> str | None:
    """Decode one flat string parameter with IDs 0x021B and 0x4000."""
    match control_parameters(data, context):
        case {"id": 0x021B, "items": [{"id": 0x4000, "type": 1, "value": str(name)}]}:
            return name
    return None


def hyperlink_command_target(command: str) -> str | dict[str, str] | None:
    """Decode a stored hyperlink without inventing a URL for non-URI targets."""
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
    if parts[1:3] == ["0", "1"]:
        outline = re.fullmatch(r"\?#([1-9][0-9]{0,9})", parts[0])
        if outline and int(outline[1]) <= 0xFFFFFFFF:
            return {"kind": "outline", "instance_id": outline[1]}
    if (
        parts[1:3] == ["1", "0"]
        and len(target) <= 253
        and "." in target
        and all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in target.split(".")
        )
    ):
        return {"kind": "web", "host": target}
    return None


def control_parameters(data: bytes, context: str) -> dict[str, object] | None:
    """Read bounded HWP parameter sets with zero padding after the item count."""
    reader = Reader(data, context)

    def read_set(depth: int) -> dict[str, object]:
        identifier, count, padding = (
            reader.number("H"),
            reader.number("h"),
            reader.number("H"),
        )
        if depth > 2 or not 0 <= count <= 64 or padding:
            raise ValueError
        items = []
        for _ in range(count):
            key, kind = reader.number("H"), reader.number("H")
            value: object
            if kind == 1:
                value = reader.string()
            elif 2 <= kind <= 9:
                value = reader.number("i" if kind <= 5 else "I")
            elif kind == 0x8000:
                value = read_set(depth + 1)
            elif kind == 0x8001:
                size = reader.number("h")
                if not 1 <= size <= 64:
                    raise ValueError
                array_id = reader.number("H")
                values = []
                for _ in range(size):
                    if reader.number("H") != 5:
                        raise ValueError
                    values.append(reader.number("i"))
                value = {"id": array_id, "type": 5, "values": values}
            elif kind == 0x8002:
                value = reader.number("H")
            else:
                raise ValueError
            items.append({"id": key, "type": kind, "value": value})
        return {"id": identifier, "items": items}

    try:
        result = read_set(0)
    except (CorruptedFileError, ValueError):
        return None
    return result if reader.pos == len(data) else None


def checkbox_properties(data: bytes, context: str) -> dict[str, object] | None:
    """Read length-prefixed checkbox property sets without evaluating commands."""
    if data[:8] != b"tbc+tbc+" or len(data) < 14:
        return None
    reader = Reader(data, context)
    reader.take(8)
    units = reader.number("I")
    if units > 65535 or len(data) != 14 + 2 * units or reader.number("H") != units:
        return None

    def properties(text: str, nested: bool) -> dict[str, object]:
        result: dict[str, object] = {}
        pos = 0
        while pos < len(text):
            end = text.index(":", pos)
            key = text[pos:end]
            if not key or key in result or len(result) >= 128:
                raise ValueError
            start = end + 1
            pos = text.index(":", start) + 1
            kind = text[start : pos - 1]
            if kind in ("wstring", "set"):
                end = text.index(":", pos)
                if end - pos > 5 or not text[pos:end].isdecimal():
                    raise ValueError
                size = int(text[pos:end])
                pos = end + 1
                while size > 0 and pos < len(text):
                    size -= 2 if ord(text[pos]) > 0xFFFF else 1
                    pos += 1
                if size:
                    raise ValueError
                if nested and kind == "set":
                    raise ValueError
                value = text[end + 1 : pos]
                result[key] = properties(value, True) if kind == "set" else value
            elif kind in ("int", "bool"):
                end = text.index(" ", pos)
                if end - pos > 11 or not re.fullmatch(r"-?[0-9]+", text[pos:end]):
                    raise ValueError
                number = int(text[pos:end])
                if kind == "bool" and number not in (0, 1):
                    raise ValueError
                result[key] = bool(number) if kind == "bool" else number
                pos = end
            else:
                raise ValueError
            if text[pos : pos + 1] != " ":
                raise ValueError
            pos += 1
        return result

    try:
        text = reader.take(2 * units).decode("utf-16le")
        result = properties(text, False)
    except ValueError:
        return None
    button = result.get("ButtonSet")
    if not isinstance(button, dict) or not isinstance(button.get("Caption"), str):
        return None
    if type(button.get("Value")) is not int:
        return None
    return result
