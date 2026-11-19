from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "coros"
    / "queryDailyHealthData-synthetic-7day.txt"
)


def _parse(text: str, window_end: date = date(2026, 3, 15)):
    from behaviour_os.coros_parser import parse_daily_health

    return parse_daily_health(text, days=7, window_end=window_end)


def _fixture_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def _by_date(result):
    return {day.local_date: day for day in result.days}


def test_parses_the_observed_synthetic_fixture_into_the_expected_window():
    result = _parse(_fixture_text())

    assert result.parser_version == "coros-dailyhealth-v1"
    assert result.window_start == date(2026, 3, 9)
    assert result.window_end == date(2026, 3, 15)
    assert [day.local_date for day in result.days] == [
        date(2026, 3, 9),
        date(2026, 3, 10),
        date(2026, 3, 11),
        date(2026, 3, 12),
        date(2026, 3, 13),
        date(2026, 3, 14),
        date(2026, 3, 15),
    ]

    days = _by_date(result)
    assert days[date(2026, 3, 9)].steps == 0
    assert days[date(2026, 3, 10)].steps == 8_145
    assert days[date(2026, 3, 11)].steps == 61_240
    assert days[date(2026, 3, 12)].steps == 12
    assert days[date(2026, 3, 14)].steps == 0
    assert days[date(2026, 3, 15)].steps == 0

    for day in result.days:
        if day.local_date == date(2026, 3, 13):
            continue
        assert day.status == "VALID"
        assert day.reason is None
        assert day.freshness == "UNVERIFIED"
        assert day.source_timestamp is None


def test_explicit_zero_is_valid_and_an_absent_block_is_missing_not_zero():
    result = _parse(_fixture_text())
    days = _by_date(result)

    zero_day = days[date(2026, 3, 9)]
    absent_day = days[date(2026, 3, 13)]

    assert (zero_day.status, zero_day.steps, zero_day.reason) == ("VALID", 0, None)
    assert (absent_day.status, absent_day.steps, absent_day.reason) == (
        "MISSING",
        None,
        "ABSENT_BLOCK",
    )


def test_activity_fields_never_add_to_daily_steps():
    result = _parse(_fixture_text())
    days = _by_date(result)

    assert days[date(2026, 3, 11)].steps == 61_240
    assert days[date(2026, 3, 12)].steps == 12
    assert sum(day.steps or 0 for day in result.days if day.status == "VALID") == (
        0 + 8_145 + 61_240 + 12 + 0 + 0
    )


def test_block_without_steps_is_a_typed_unavailable_day():
    text = _fixture_text().replace(
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        "Calories: 312 kcal | Exercise: 2 min | Floors: 4",
    )

    day = _by_date(_parse(text))[date(2026, 3, 10)]

    assert day.status == "UNAVAILABLE"
    assert day.steps is None
    assert day.reason == "MISSING_STEPS"
    assert day.freshness is None


@pytest.mark.parametrize(
    "bad_steps",
    ["abc", "-1", "12.5", "1,23", "12,34x", "  "],
)
def test_invalid_steps_are_typed_unavailable_and_never_guessed(bad_steps):
    text = _fixture_text().replace(
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        f"Steps: {bad_steps} | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
    )

    day = _by_date(_parse(text))[date(2026, 3, 10)]

    assert day.status == "UNAVAILABLE"
    assert day.steps is None
    assert day.reason == "INVALID_STEPS"
    assert day.freshness is None


def test_empty_response_materializes_the_full_missing_window():
    result = _parse("")

    assert len(result.days) == 7
    assert all(day.status == "MISSING" for day in result.days)
    assert all(day.steps is None for day in result.days)
    assert all(day.reason == "ABSENT_BLOCK" for day in result.days)
    assert result.observations == ()
    assert result.stale is False


def test_duplicate_day_blocks_are_unavailable_and_are_never_summed():
    text = _fixture_text() + "\n\n--- 20260310 ---\nSteps: 9,999 | Calories: 1 kcal\n"

    result = _parse(text)
    day = _by_date(result)[date(2026, 3, 10)]

    assert day.status == "UNAVAILABLE"
    assert day.steps is None
    assert day.reason == "DUPLICATE_DAY_BLOCK"
    assert all(item.local_date != date(2026, 3, 10) for item in result.observations)
    assert all(
        item.local_date != date(2026, 3, 10)
        for item in result.days
        if item.status == "VALID"
    )


def test_ambiguous_and_out_of_window_dates_are_typed_and_not_assigned():
    text = """Daily Health Data — Last 7 days
--- 2026-03-10 ---
Steps: 1,000
--- 20260230 ---
Steps: 2,000
--- 20260308 ---
Steps: 3,000
--- 20260315 ---
Steps: 4,000
"""

    result = _parse(text)
    days = _by_date(result)

    assert days[date(2026, 3, 10)].status == "MISSING"
    assert days[date(2026, 3, 10)].reason == "ABSENT_BLOCK"
    assert days[date(2026, 3, 15)].steps == 4_000

    diagnostics = {item.raw_date: item for item in result.diagnostics}
    assert diagnostics["2026-03-10"].reason == "AMBIGUOUS_DATE"
    assert diagnostics["20260230"].reason == "AMBIGUOUS_DATE"
    assert diagnostics["20260308"].reason == "OUT_OF_WINDOW"
    assert all(item.steps is None for item in result.diagnostics)


def test_stale_response_with_no_in_window_blocks_is_typed():
    text = """Daily Health Data — Last 7 days
--- 20260201 ---
Steps: 1,000
--- 20260202 ---
Steps: 2,000
"""

    result = _parse(text)

    assert result.stale is True
    assert result.stale_reason == "STALE_RESPONSE"
    assert all(day.status == "MISSING" for day in result.days)
    assert all(day.reason == "STALE_RESPONSE" for day in result.days)
    assert result.observations == ()
    assert {item.reason for item in result.diagnostics} == {"OUT_OF_WINDOW"}


@pytest.mark.parametrize(
    "drifted",
    [
        '{"days": [{"date": "20260310", "steps": 8145}]}',
        "Daily Health Data — Last 7 days\nDate: 20260310\nStep Count: 8145\n",
    ],
)
def test_schema_drift_raises_a_typed_parse_failure(drifted):
    from behaviour_os.coros_parser import CorosSchemaDrift

    with pytest.raises(CorosSchemaDrift) as raised:
        _parse(drifted)

    assert raised.value.reason == "SCHEMA_DRIFT"


def test_parser_exposes_pinned_format_facts_without_health_fields():
    from behaviour_os import coros_parser

    assert coros_parser.PARSER_VERSION == "coros-dailyhealth-v1"
    assert coros_parser.OBSERVED_DATE_FORMAT == "yyyyMMdd"
    assert coros_parser.OBSERVED_STEPS_UNIT == "steps"
    assert coros_parser.OBSERVED_TIMEZONE == "service-local-date"

    result = _parse(_fixture_text())
    for day in result.days:
        assert set(day.__dataclass_fields__) == {
            "local_date",
            "raw_date",
            "steps",
            "status",
            "reason",
            "freshness",
            "source_timestamp",
        }
