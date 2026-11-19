from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from behaviour_os.engine import ACCEPTED_REWARD_RULE, Engine
from behaviour_os.ports import FakeChainPort

HKT = ZoneInfo("Asia/Hong_Kong")


class MutableClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant.astimezone(ZoneInfo("UTC"))

    def now(self) -> datetime:
        return self.instant

    def set(self, instant: datetime) -> None:
        self.instant = instant.astimezone(ZoneInfo("UTC"))


class FakeCorosPort:
    def __init__(self) -> None:
        self.readings: list = []
        self.fail = False
        self.fetches = 0

    def fetch_daily_observations(self, days: int = 7) -> list:
        self.fetches += 1
        if self.fail:
            from behaviour_os.errors import CorosUnavailable

            raise CorosUnavailable("fake COROS endpoint timeout")
        return list(self.readings)


class FakeNotifierPort:
    def send(self, message: str) -> None:
        return None


def at(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=HKT)


def make_engine(
    tmp_path: Path,
    clock: MutableClock,
    coros: FakeCorosPort | None = None,
    chain=None,
    notifier=None,
    reward_rule=ACCEPTED_REWARD_RULE,
) -> Engine:
    return Engine(
        db_path=tmp_path / "behaviour.sqlite3",
        clock=clock,
        coros=coros or FakeCorosPort(),
        chain=chain or FakeChainPort(),
        notifier=notifier or FakeNotifierPort(),
        reward_rule=reward_rule,
    )
