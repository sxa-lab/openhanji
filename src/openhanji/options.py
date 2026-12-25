"""Shared extraction policy and finite resource budgets."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, fields
from typing import Literal


@dataclass(frozen=True)
class ResourceLimits:
    """Finite caps; byte budgets include expanded document content."""

    input_bytes: int = 256 * 1024 * 1024
    part_bytes: int = 64 * 1024 * 1024
    document_bytes: int = 256 * 1024 * 1024
    parts: int = 10_000
    records: int = 1_000_000
    depth: int = 128
    text_units: int = 1_000_000
    xml_elements: int = 1_000_000
    diagnostics: int = 10_000

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{item.name} must be a positive integer")

    @classmethod
    def large_document(cls) -> ResourceLimits:
        """Allow larger collections while retaining per-part and nesting caps."""
        return cls(
            input_bytes=1024 * 1024 * 1024,
            document_bytes=1024 * 1024 * 1024,
            parts=40_000,
            records=4_000_000,
            xml_elements=4_000_000,
            diagnostics=40_000,
        )


@dataclass(frozen=True)
class SectionProgress:
    section_index: int
    source_path: str | None
    sections_completed: int


@dataclass(frozen=True)
class ParseOptions:
    strict: bool = False
    with_images: bool = False
    heading_detection: Literal["auto", "structural", "none"] = "structural"
    sections: tuple[int, ...] | None = None
    limits: ResourceLimits = field(default_factory=ResourceLimits)
    progress: Callable[[SectionProgress], None] | None = None
    cancelled: Callable[[], bool] | None = None

    def __post_init__(self) -> None:
        if self.heading_detection not in {"auto", "structural", "none"}:
            raise ValueError("heading_detection must be auto, structural, or none")
        if self.sections is not None:
            values = tuple(self.sections)
            if any(
                isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in values
            ):
                raise ValueError("sections must contain nonnegative integer indices")
            object.__setattr__(self, "sections", values)
