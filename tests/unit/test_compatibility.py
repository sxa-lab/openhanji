"""Legacy JSON retirement uses a fixed publication date, never a rolling date."""

from dataclasses import FrozenInstanceError
from datetime import date

import pytest

from openhanji.compatibility import (
    LEGACY_JSON_POLICY,
    REPLACEMENT_RELEASE_DATE,
    LegacyJsonPolicy,
    add_calendar_months,
    warn_legacy_json,
)


@pytest.mark.parametrize(
    ("published", "retirement"),
    [
        (date(2026, 1, 15), date(2026, 7, 15)),
        (date(2026, 8, 31), date(2027, 2, 28)),
        (date(2023, 8, 31), date(2024, 2, 29)),
        (date(2024, 2, 29), date(2024, 8, 29)),
        (date(2026, 12, 31), date(2027, 6, 30)),
        (date(2099, 8, 31), date(2100, 2, 28)),
        (date(1999, 8, 31), date(2000, 2, 29)),
    ],
)
def test_retirement_is_six_calendar_months(published, retirement):
    assert LegacyJsonPolicy(published).retirement_date == retirement


def test_calendar_month_arithmetic_preserves_zero_and_clamps_backwards():
    assert add_calendar_months(date(2024, 2, 29), 0) == date(2024, 2, 29)
    assert add_calendar_months(date(2024, 3, 31), -1) == date(2024, 2, 29)


def test_unpublished_policy_has_no_invented_dates():
    assert REPLACEMENT_RELEASE_DATE is None
    assert LEGACY_JSON_POLICY.replacement_release_date is None
    assert LEGACY_JSON_POLICY.retirement_date is None
    notice = LEGACY_JSON_POLICY.notice("flat")
    assert "clock has not started" in notice
    assert "No retirement date is set" in notice
    assert "schema_version=2" in notice
    assert "Older HWP input support is unaffected" in notice


def test_release_policy_is_immutable():
    policy = LegacyJsonPolicy(date(2026, 8, 31))
    with pytest.raises(FrozenInstanceError):
        policy.replacement_release_date = date(2027, 1, 1)
    assert policy.retirement_date == date(2027, 2, 28)
    assert policy.retirement_date == date(2027, 2, 28)


def test_published_notice_names_fixed_dates_and_migration():
    notice = LegacyJsonPolicy(date(2023, 8, 31)).notice("structured")
    assert "mode='structured'" in notice
    assert "schema_version=2" in notice
    assert "published on 2023-08-31" in notice
    assert "retire on 2024-02-29" in notice


@pytest.mark.parametrize("mode", ["flat", "structured"])
def test_warning_is_actionable_and_points_to_caller(mode):
    with pytest.warns(DeprecationWarning, match="schema_version=2") as caught:
        warn_legacy_json(mode)
    assert caught[0].filename == __file__
    assert f"mode={mode!r}" in str(caught[0].message)
    assert "clock has not started" in str(caught[0].message)


def test_unknown_modes_do_not_receive_a_misleading_notice():
    with pytest.raises(ValueError, match="Unknown legacy JSON mode"):
        LEGACY_JSON_POLICY.notice("unknown")
