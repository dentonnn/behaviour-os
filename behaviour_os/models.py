from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class ObservationInput:
    source: str
    local_date: date
    steps: int
    received_at: datetime
    validation_status: str = "VALID"
    source_timestamp: datetime | None = None
    fixture_version: str | None = None
    external_id: str | None = None
    freshness: str | None = None


VALID_SOURCES = ("COROS", "MANUAL")
