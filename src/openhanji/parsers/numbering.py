"""Bounded source-order counters shared by the native parsers."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from openhanji.exceptions import NotSupportedError


@dataclass(frozen=True)
class NumberingLevel:
    pattern: str
    num_format: str
    start: int | None


class NumberingCounters:
    def __init__(
        self,
        checkpoint: Callable[[], None] = lambda: None,
        max_text_units: int = 1_000_000,
    ) -> None:
        self.checkpoint = checkpoint
        self.max_text_units = max_text_units
        self.counters: dict[str, list[int | None]] = {}
        self.outline: list[int | None] = [None] * 10
        self.uncertain: set[str] = set()

    def advance(
        self,
        item: dict[str, object],
        heads: dict[int, NumberingLevel | None],
        level: int | None,
        key: str,
        is_outline: bool,
    ) -> str:
        if (
            level is None
            or not 0 <= level <= 9
            or any(heads.get(i) is None for i in range(level + 1))
        ):
            self.uncertain.add(key)
            return "invalid_definition"
        counters = (
            self.outline if is_outline else self.counters.setdefault(key, [None] * 10)
        )
        starts = []
        for i in range(level + 1):
            head = heads[i]
            assert head is not None
            start = head.start
            if start is None or start < 1:
                self.uncertain.add(key)
                return "invalid_definition"
            starts.append(start)
        for i in range(level):
            if counters[i] is None:
                counters[i] = starts[i]
        value = counters[level]
        counters[level] = starts[level] if value is None else value + 1
        counters[level + 1 :] = [None] * (9 - level)
        current = heads[level]
        assert current is not None
        pattern = current.pattern
        item["format"] = pattern
        item["num_format"] = current.num_format
        item["counter"] = counters[level] or 0
        parts: list[str] = []
        offset = 0
        units = 0

        def append(part: str) -> None:
            nonlocal units
            units += len(part.encode("utf-16le")) // 2
            if units > self.max_text_units:
                raise NotSupportedError("Numbering label text unit limit")
            parts.append(part)

        for match in re.finditer(r"\^(10|[1-9])", pattern):
            self.checkpoint()
            target = int(match[1]) - 1
            head = heads.get(target)
            value = counters[target]
            if "^" in pattern[offset : match.start()] or head is None or value is None:
                return "unsupported_format"
            fmt = head.num_format
            if fmt == "DIGIT":
                text = str(value)
            elif fmt == "HANGUL_SYLLABLE" and 1 <= value <= 14:
                text = "가나다라마바사아자차카타파하"[value - 1]
            else:
                return "unsupported_format"
            append(pattern[offset : match.start()])
            append(text)
            offset = match.end()
        if not offset or "^" in pattern[offset:]:
            return "unsupported_format"
        append(pattern[offset:])
        item["label"] = "".join(parts)
        return "resolved"
