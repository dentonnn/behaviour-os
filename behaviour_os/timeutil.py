from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

HKT = ZoneInfo("Asia/Hong_Kong")
UTC = ZoneInfo("UTC")
SERVICE_TIMEZONE = "Asia/Hong_Kong"


def utc_iso(instant: datetime) -> str:
    """Canonical fixed-precision UTC form, so TEXT ordering equals instant ordering."""
    utc = instant.astimezone(UTC)
    return utc.isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value).astimezone(UTC)


def local_date_of(instant: datetime) -> date:
    return instant.astimezone(HKT).date()


def local_midnight(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), tzinfo=HKT)


def cutoff_at(day: date) -> datetime:
    return local_midnight(day + timedelta(days=1)).astimezone(UTC)


def iso_date(day: date) -> str:
    return day.isoformat()


def parse_date(value: str) -> date:
    return date.fromisoformat(value)
