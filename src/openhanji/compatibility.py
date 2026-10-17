"""Release-anchored compatibility policy for the legacy JSON projections."""

import calendar
import warnings
from dataclasses import dataclass
from datetime import date
from typing import Final

# Set only when the first replacement version is actually published. Never derive
# this value from import time, installation time, or the current date.
REPLACEMENT_RELEASE_DATE: Final[date | None] = None
LEGACY_JSON_SUPPORT_MONTHS: Final = 6


def add_calendar_months(value: date, months: int) -> date:
    """Add calendar months, clamping the day to the target month's last day."""
    month_index = value.year * 12 + value.month - 1 + months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


@dataclass(frozen=True)
class LegacyJsonPolicy:
    """An immutable publication date and its six-calendar-month deadline."""

    replacement_release_date: date | None = None

    @property
    def retirement_date(self) -> date | None:
        if self.replacement_release_date is None:
            return None
        return add_calendar_months(
            self.replacement_release_date, LEGACY_JSON_SUPPORT_MONTHS
        )

    def notice(self, mode: str) -> str:
        if mode not in {"flat", "structured"}:
            raise ValueError(f"Unknown legacy JSON mode: {mode!r}")
        action = (
            f"Legacy JSON mode={mode!r} is deprecated; "
            "migrate to Document.to_json(schema_version=2). "
        )
        retirement = self.retirement_date
        if retirement is None:
            return action + (
                "The six-calendar-month retirement clock has not started: "
                "the first replacement version has not been published. "
                "No retirement date is set. Older HWP input support is unaffected."
            )
        assert self.replacement_release_date is not None
        return action + (
            f"The first replacement version was published on "
            f"{self.replacement_release_date.isoformat()}; "
            f"legacy JSON modes retire on {retirement.isoformat()} "
            "(six calendar months later). Older HWP input support is unaffected."
        )


LEGACY_JSON_POLICY: Final = LegacyJsonPolicy(REPLACEMENT_RELEASE_DATE)


def warn_legacy_json(mode: str, *, stacklevel: int = 2) -> None:
    """Warn callers without changing the selected legacy JSON projection."""
    warnings.warn(
        LEGACY_JSON_POLICY.notice(mode),
        DeprecationWarning,
        stacklevel=stacklevel,
    )
