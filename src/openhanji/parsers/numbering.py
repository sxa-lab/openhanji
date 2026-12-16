"""Bounded source-order counters shared by the HWP and HWPX parsers."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from openhanji.exceptions import NotSupportedError

# Hancom HWP 5.0 revision 1.3, tables 41 and 134; HWPX numFormat names.
NUMBER_FORMATS = (
    "DIGIT",
    "CIRCLED_DIGIT",
    "ROMAN_CAPITAL",
    "ROMAN_SMALL",
    "LATIN_CAPITAL",
    "LATIN_SMALL",
    "CIRCLED_LATIN_CAPITAL",
    "CIRCLED_LATIN_SMALL",
    "HANGUL_SYLLABLE",
    "CIRCLED_HANGUL_SYLLABLE",
    "HANGUL_JAMO",
    "CIRCLED_HANGUL_JAMO",
    "HANGUL_PHONETIC",
    "IDEOGRAPH",
    "CIRCLED_IDEOGRAPH",
    "DECAGON_CIRCLE",
    "DECAGON_CIRCLE_HANJA",
)
_CYCLIC_FORMATS = {
    "LATIN_CAPITAL": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "LATIN_SMALL": "abcdefghijklmnopqrstuvwxyz",
    "CIRCLED_LATIN_CAPITAL": "ⒶⒷⒸⒹⒺⒻⒼⒽⒾⒿⓀⓁⓂⓃⓄⓅⓆⓇⓈⓉⓊⓋⓌⓍⓎⓏ",
    "CIRCLED_LATIN_SMALL": "ⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ",
    "CIRCLED_DIGIT": "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳",
    "HANGUL_JAMO": "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ",
    "CIRCLED_HANGUL_SYLLABLE": "㉮㉯㉰㉱㉲㉳㉴㉵㉶㉷㉸㉹㉺㉻",
    "CIRCLED_HANGUL_JAMO": "㉠㉡㉢㉣㉤㉥㉦㉧㉨㉩㉪㉫㉬㉭",
    "CIRCLED_IDEOGRAPH": "㊀㊁㊂㊃㊄㊅㊆㊇㊈㊉",
    "DECAGON_CIRCLE": "갑을병정무기경신임계",
    "DECAGON_CIRCLE_HANJA": "甲乙丙丁戊己庚辛壬癸",
}


def format_number(value: int, num_format: str) -> str | None:
    """Decode a stored number shape; unknown or unverified ranges stay unresolved."""
    if value < 1:
        return None
    if num_format == "DIGIT":
        return str(value)
    if num_format in _CYCLIC_FORMATS:
        symbols = _CYCLIC_FORMATS[num_format]
        return symbols[(value - 1) % len(symbols)]
    if num_format == "HANGUL_SYLLABLE":
        initial = (0, 2, 3, 5, 6, 7, 9, 11, 12, 14, 15, 16, 17, 18)
        vowel = (0, 4, 8, 13, 18, 20)
        index = (value - 1) % 84
        return chr(0xAC00 + initial[index % 14] * 588 + vowel[index // 14] * 28)
    # Hancom paragraph-number shapes cycle at 999 (Roman) and 99 (spoken).
    if num_format in {"ROMAN_CAPITAL", "ROMAN_SMALL"}:
        value = (value - 1) % 999 + 1
        parts = []
        for amount, symbol in (
            (900, "CM"),
            (500, "D"),
            (400, "CD"),
            (100, "C"),
            (90, "XC"),
            (50, "L"),
            (40, "XL"),
            (10, "X"),
            (9, "IX"),
            (5, "V"),
            (4, "IV"),
            (1, "I"),
        ):
            count, value = divmod(value, amount)
            parts.append(symbol * count)
        text = "".join(parts)
        return text.lower() if num_format == "ROMAN_SMALL" else text
    if num_format in {"HANGUL_PHONETIC", "IDEOGRAPH"}:
        value = (value - 1) % 99 + 1
        digits, ten = (
            ("일이삼사오육칠팔구", "십")
            if num_format == "HANGUL_PHONETIC"
            else ("一二三四五六七八九", "十")
        )
        parts = []
        for power in (1, 0):
            digit, value = divmod(value, 10**power)
            if digit:
                if digit != 1 or power == 0:
                    parts.append(digits[digit - 1])
                if power:
                    parts.append(ten)
        return "".join(parts)
    return None


def format_auto_number(
    value: int,
    num_format: str,
    user_char: str = "",
    *,
    max_text_units: int = 1_000_000,
) -> str | None:
    """Decode a stored inline number without advancing a layout-dependent counter."""
    text: str | None
    if num_format == "DIGIT":
        text = str(value)
    elif num_format in {"SYMBOL", "USER_CHAR"}:
        if value < 1:
            return None
        if num_format == "SYMBOL":
            symbol = "*†‡§"[(value - 1) % 4]
            count = (value - 1) // 4 + 1
        else:
            if len(user_char) != 1 or 0xD800 <= ord(user_char) <= 0xDFFF:
                return None
            symbol, count = user_char, value
        if len(symbol.encode("utf-16le")) // 2 * count > max_text_units:
            raise NotSupportedError("Automatic number label text unit limit")
        return symbol * count
    else:
        text = format_number(value, num_format)
    if text is not None and len(text.encode("utf-16le")) // 2 > max_text_units:
        raise NotSupportedError("Automatic number label text unit limit")
    return text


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

        text: str | None
        for match in re.finditer(r"\^([1-9:nN])", pattern):
            self.checkpoint()
            if "^" in pattern[offset : match.start()]:
                return "unsupported_format"
            if match[1] in {"n", "N"}:
                path = []
                for target in range(level + 1):
                    self.checkpoint()
                    head = heads.get(target)
                    value = counters[target]
                    if (
                        head is None
                        or head.num_format not in NUMBER_FORMATS
                        or value is None
                    ):
                        return "unsupported_format"
                    path.append(str(value))
                text = ".".join(path) + ("." if match[1] == "N" else "")
            else:
                target = 9 if match[1] == ":" else int(match[1]) - 1
                head = heads.get(target)
                value = counters[target]
                if head is None or value is None:
                    return "unsupported_format"
                text = format_number(value, head.num_format)
            if text is None:
                return "unsupported_format"
            append(pattern[offset : match.start()])
            append(text)
            offset = match.end()
        if "^" in pattern[offset:]:
            return "unsupported_format"
        append(pattern[offset:])
        item["label"] = "".join(parts)
        return "resolved"
