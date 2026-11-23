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


def parse_timestamp(value: str) -> datetime:
    """Parse a stored timestamp of any supported precision or offset.

    Legacy rows may carry microsecond precision, seconds precision or a local
    offset. A naive value is treated as UTC so ordering never depends on the
    host's current timezone.
    """
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    instant = datetime.fromisoformat(text)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(UTC)


def parse_utc(value: str) -> datetime:
    return parse_timestamp(value)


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
