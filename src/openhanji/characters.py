"""Explicit decoding for the documented Hanyang private-use character encoding."""

from functools import lru_cache
from importlib.resources import files


@lru_cache(maxsize=1)
def _hanyang_table() -> dict[int, str]:
    table: dict[int, str] = {}
    resource = files("openhanji").joinpath("data/hanyang-pua.txt")
    for line in resource.read_text(encoding="utf-8").splitlines():
        entry = line.partition("%%%")[0].strip()
        if not entry:
            continue
        source, separator, target = entry.partition("=>")
        if not separator:
            raise ValueError("Invalid packaged Hanyang mapping table")
        values = target.split()
        if not values:
            continue
        key = int(source.strip().removeprefix("U+"), 16)
        if key in table:
            raise ValueError("Duplicate packaged Hanyang mapping")
        table[key] = "".join(chr(int(value.removeprefix("U+"), 16)) for value in values)
    return table


def decode_hanyang_pua(text: str) -> str:
    """Decode explicitly identified Hanyang PUA text into Unicode Hangul Jamo.

    Unmapped and undefined codepoints retain their original values. The caller
    selects this encoding; source text and font metadata remain unchanged.
    """
    return text.translate(_hanyang_table())
