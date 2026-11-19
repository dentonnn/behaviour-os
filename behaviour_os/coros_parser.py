"""Normalization of the observed COROS ``queryDailyHealthData`` prose response.

Format facts are pinned to the 2026-11-18 capture observations, not to catalogue
prose: plain prose text, ``--- yyyyMMdd ---`` day blocks, comma thousands
separators, no timezone token and no sync timestamp. Activity fields are never
added to daily steps. This module carries no personal values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

PARSER_VERSION = "coros-dailyhealth-v1"
OBSERVED_RESPONSE_FORMAT = "plain-prose-day-blocks"
OBSERVED_DATE_FORMAT = "yyyyMMdd"
OBSERVED_STEPS_UNIT = "steps"
OBSERVED_TIMEZONE = "service-local-date"
FRESHNESS_UNVERIFIED = "UNVERIFIED"

BLOCK_MARKER = re.compile(r"^\s*---\s*(?P<raw>.*?)\s*---\s*$")
COMPACT_DATE = re.compile(r"^\d{8}$")
STEPS_FIELD = re.compile(r"(?m)(?:^|\|)\s*Steps\s*:\s*([^|\n]*)")
STEPS_VALUE = re.compile(r"^(?:\d+|\d{1,3}(?:,\d{3})+)$")
DRIFT_MARKERS = re.compile(r"(?im)^\s*(?:\{|\[|Date\s*:|Step Count\s*:)")
OBSERVED_RESPONSE_HEADER = re.compile(r"(?m)^\s*Daily Health Data\b")
DUPLICATE_FIELDS = (
    ("Steps", "STEPS"),
    ("Calories", "CALORIES"),
    ("Floors", "FLOORS"),
    ("Exercise", "EXERCISE"),
    ("Stress", "STRESS"),
)


@dataclass(frozen=True)
class CorosSchemaDrift(Exception):
    message: str

    @property
    def reason(self) -> str:
        return "SCHEMA_DRIFT"

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class ParsedDay:
    local_date: date | None
    raw_date: str | None
    steps: int | None
    status: str
    reason: str | None
    freshness: str | None
    source_timestamp: datetime | None


@dataclass(frozen=True)
class ParseResult:
    parser_version: str
    window_start: date
    window_end: date
    days: tuple[ParsedDay, ...]
    observations: tuple[ParsedDay, ...]
    diagnostics: tuple[ParsedDay, ...]
    stale: bool
    stale_reason: str | None


def _parse_raw_date(raw: str) -> date | None:
    if not COMPACT_DATE.match(raw):
        return None
    try:
        return datetime.strptime(raw, "%Y%m%d").date()
    except ValueError:
        return None


def _field_values(block: str, label: str) -> list[str]:
    pattern = re.compile(rf"(?m)(?:^|\|)\s*{re.escape(label)}\s*:\s*([^|\n]*)")
    return [match.group(1).strip() for match in pattern.finditer(block)]


def _normalized_field_value(value: str) -> str:
    collapsed = " ".join(value.split()).lower()
    return re.sub(r"(?<=\d),(?=\d)", "", collapsed)


def _conflicting_field(block: str) -> str | None:
    for label, token in DUPLICATE_FIELDS:
        values = {_normalized_field_value(value) for value in _field_values(block, label)}
        if len(values) > 1:
            return f"CONFLICTING_{token}"
    return None


def _steps_from_block(block: str) -> tuple[int | None, str | None]:
    values = _field_values(block, "Steps")
    if not values:
        return None, "MISSING_STEPS"
    value = values[0]
    if not STEPS_VALUE.match(value):
        return None, "INVALID_STEPS"
    return int(value.replace(",", "")), None


def _diagnostic(raw: str, reason: str, local_date: date | None = None) -> ParsedDay:
    return ParsedDay(
        local_date=local_date,
        raw_date=raw,
        steps=None,
        status="UNAVAILABLE",
        reason=reason,
        freshness=None,
        source_timestamp=None,
    )


def parse_daily_health(text: str, *, days: int, window_end: date) -> ParseResult:
    if days <= 0:
        raise ValueError("days must be positive")
    window_start = window_end - timedelta(days=days - 1)

    lines = text.splitlines()
    blocks: list[tuple[str, str]] = []
    current_raw: str | None = None
    current_lines: list[str] = []
    for line in lines:
        marker = BLOCK_MARKER.match(line)
        if marker is not None:
            if current_raw is not None:
                blocks.append((current_raw, "\n".join(current_lines)))
            current_raw = marker.group("raw").strip()
            current_lines = []
        elif current_raw is not None:
            current_lines.append(line)
    if current_raw is not None:
        blocks.append((current_raw, "\n".join(current_lines)))

    if not blocks and text.strip():
        if (
            DRIFT_MARKERS.search(text) is None
            and OBSERVED_RESPONSE_HEADER.search(text) is not None
        ):
            pass
        else:
            raise CorosSchemaDrift(
                "COROS response does not match the observed prose day-block format"
            )
    if blocks and not any(STEPS_FIELD.search(block) for _, block in blocks):
        raise CorosSchemaDrift(
            "COROS response does not match the observed prose day-block format"
        )

    in_window: dict[date, list[ParsedDay]] = {}
    diagnostics: list[ParsedDay] = []
    for raw, block in blocks:
        parsed_date = _parse_raw_date(raw)
        if parsed_date is None:
            diagnostics.append(_diagnostic(raw, "AMBIGUOUS_DATE"))
            continue
        if parsed_date < window_start or parsed_date > window_end:
            diagnostics.append(_diagnostic(raw, "OUT_OF_WINDOW", parsed_date))
            continue
        steps, reason = _steps_from_block(block)
        conflict_reason = _conflicting_field(block)
        if conflict_reason is not None:
            reason = conflict_reason
            if conflict_reason == "CONFLICTING_STEPS":
                steps = None
        in_window.setdefault(parsed_date, []).append(
            ParsedDay(
                local_date=parsed_date,
                raw_date=raw,
                steps=steps,
                status="VALID" if reason is None else "UNAVAILABLE",
                reason=reason,
                freshness=FRESHNESS_UNVERIFIED if reason is None else None,
                source_timestamp=None,
            )
        )

    stale = bool(blocks) and not in_window
    days_out: list[ParsedDay] = []
    for offset in range(days):
        expected = window_start + timedelta(days=offset)
        candidates = in_window.get(expected, [])
        if stale:
            days_out.append(
                ParsedDay(
                    local_date=expected,
                    raw_date=None,
                    steps=None,
                    status="MISSING",
                    reason="STALE_RESPONSE",
                    freshness=None,
                    source_timestamp=None,
                )
            )
        elif not candidates:
            days_out.append(
                ParsedDay(
                    local_date=expected,
                    raw_date=None,
                    steps=None,
                    status="MISSING",
                    reason="ABSENT_BLOCK",
                    freshness=None,
                    source_timestamp=None,
                )
            )
        elif len(candidates) > 1:
            days_out.append(
                ParsedDay(
                    local_date=expected,
                    raw_date=candidates[0].raw_date,
                    steps=None,
                    status="UNAVAILABLE",
                    reason="DUPLICATE_DAY_BLOCK",
                    freshness=None,
                    source_timestamp=None,
                )
            )
        else:
            days_out.append(candidates[0])

    observations = tuple(day for day in days_out if day.status == "VALID")
    return ParseResult(
        parser_version=PARSER_VERSION,
        window_start=window_start,
        window_end=window_end,
        days=tuple(days_out),
        observations=observations,
        diagnostics=tuple(diagnostics),
        stale=stale,
        stale_reason="STALE_RESPONSE" if stale else None,
    )
