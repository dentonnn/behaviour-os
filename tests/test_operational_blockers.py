from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from behaviour_os.engine import Engine
from behaviour_os.errors import OperationalBlocker
from behaviour_os.ports import FakeChainPort
from tests.support import FakeCorosPort, FakeNotifierPort, MutableClock, at


def _engine(db_path: Path, clock) -> Engine:
    return Engine(
        db_path=db_path,
        clock=clock,
        coros=FakeCorosPort(),
        chain=FakeChainPort(),
        notifier=FakeNotifierPort(),
    )


class NaiveClock:
    def now(self) -> datetime:
        return datetime(2026, 11, 18, 10, 0)


class BadClock:
    def now(self):
        return "2026-11-18T10:00:00+08:00"


def test_unopenable_database_is_an_operational_blocker_without_a_replacement(tmp_path):
    bad = tmp_path / "not-a-database"
    bad.mkdir()

    with pytest.raises(OperationalBlocker) as raised:
        _engine(bad, MutableClock(at(2026, 11, 18, 10, 0)))

    assert raised.value.code == "DATABASE_FAILURE"
    assert list(tmp_path.glob("*.sqlite3")) == []


def test_runtime_database_failure_surfaces_as_operational_blocker(tmp_path):
    engine = _engine(tmp_path / "ledger.sqlite3", MutableClock(at(2026, 11, 18, 10, 0)))
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    with engine.repo.transaction() as conn:
        conn.execute("DROP TABLE commitments")

    with pytest.raises(OperationalBlocker) as raised:
        engine.status()

    assert raised.value.code == "DATABASE_FAILURE"


@pytest.mark.parametrize("clock", [NaiveClock(), BadClock()])
def test_broken_clock_is_an_operational_blocker(tmp_path, clock):
    engine = _engine(tmp_path / "ledger.sqlite3", clock)

    with pytest.raises(OperationalBlocker) as raised:
        engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    assert raised.value.code == "CLOCK_MISCONFIGURED"


def test_backwards_clock_is_an_operational_blocker(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = _engine(tmp_path / "ledger.sqlite3", clock)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    clock.set(at(2026, 11, 18, 9, 0))

    with pytest.raises(OperationalBlocker) as raised:
        engine.status()

    assert raised.value.code == "CLOCK_MISCONFIGURED"
