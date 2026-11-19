from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from behaviour_os.errors import CorosUnavailable
from behaviour_os.models import ObservationInput
from behaviour_os.timeutil import HKT, UTC, parse_date


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FileClock:
    """Injected clock for the local service; the file is re-read on every call."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def now(self) -> datetime:
        raw = self.path.read_text(encoding="utf-8").strip()
        instant = datetime.fromisoformat(raw)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=HKT)
        return instant.astimezone(UTC)


class EmptyCorosPort:
    def fetch_daily_observations(self, days: int = 7) -> list[ObservationInput]:
        return []


class FileCorosPort:
    """Fixture-backed COROS boundary for local runs and transport tests."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def fetch_daily_observations(self, days: int = 7) -> list[ObservationInput]:
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            readings: list[dict[str, Any]] = []
            for item in payload:
                received_at = datetime.fromisoformat(item["received_at"])
                if received_at.tzinfo is None:
                    received_at = received_at.replace(tzinfo=HKT)
                readings.append(
                    ObservationInput(
                        source=item.get("source", "COROS"),
                        local_date=parse_date(item["local_date"]),
                        steps=int(item["steps"]),
                        received_at=received_at,
                        validation_status=item.get("validation_status", "VALID"),
                        fixture_version=item.get("fixture_version"),
                        external_id=item.get("external_id"),
                    )
                )
        except Exception as exc:
            raise CorosUnavailable(f"unusable COROS fixture: {exc}") from exc
        return readings


class StaticChainPort:
    def __init__(self, state: str = "UNFUNDED") -> None:
        self.state = state

    def funding_coverage(self, local_date: str) -> str:
        return self.state


class NullNotifier:
    def send(self, message: str) -> None:
        return None
