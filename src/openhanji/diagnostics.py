"""Structured extraction diagnostics and completion status."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal, TypedDict

from openhanji.exceptions import NotSupportedError


class SourceLocation(TypedDict, total=False):
    """Source coordinates supplied by the parser; unknown fields are omitted."""

    source_path: str
    section_index: int
    record_offset: int
    record_tag: int
    xml_path: str


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    source: str | None = None
    severity: Literal["warning", "error"] = "warning"
    recovery: str = "preserved available content"
    feature: str | None = field(default=None, kw_only=True)
    affected_node: str | None = field(default=None, kw_only=True)
    source_location: SourceLocation | None = field(default=None, kw_only=True)

    def __hash__(self) -> int:
        location = self.source_location
        return hash((
            self.code, self.message, self.source, self.severity, self.recovery,
            self.feature, self.affected_node,
            frozenset(location.items()) if location is not None else None,
        ))

    def to_dict(self) -> dict[str, object]:
        """Preserve legacy keys; emit optional context only when supplied."""
        result = asdict(self)
        for name in ("feature", "affected_node", "source_location"):
            if result[name] is None:
                del result[name]
        return result


@dataclass
class ExtractionReport:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    cancelled: bool = False
    failed: bool = False
    max_diagnostics: int | None = field(default=None, kw_only=True, repr=False)

    def __post_init__(self) -> None:
        self._seen = set(self.diagnostics)
        if self.max_diagnostics is not None and (
            isinstance(self.max_diagnostics, bool)
            or not isinstance(self.max_diagnostics, int)
            or self.max_diagnostics <= 0
        ):
            raise ValueError("max_diagnostics must be a positive integer or None")

    @property
    def status(self) -> str:
        if self.failed:
            return "failed"
        if self.cancelled:
            return "cancelled"
        return "partial" if self.diagnostics else "complete"

    def add(
        self,
        code: str,
        message: str,
        source: str | None = None,
        severity: Literal["warning", "error"] = "warning",
        recovery: str = "preserved available content",
        *,
        feature: str | None = None,
        affected_node: str | None = None,
        source_location: SourceLocation | None = None,
    ) -> None:
        item = Diagnostic(
            code,
            message,
            source,
            severity,
            recovery,
            feature=feature,
            affected_node=affected_node,
            source_location=source_location.copy()
            if source_location is not None
            else None,
        )
        if item not in self._seen:
            if (
                self.max_diagnostics is not None
                and len(self.diagnostics) >= self.max_diagnostics
            ):
                raise NotSupportedError(
                    f"Diagnostic count limit ({self.max_diagnostics})"
                )
            self._seen.add(item)
            self.diagnostics.append(item)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "diagnostics": [item.to_dict() for item in self.diagnostics],
        }
