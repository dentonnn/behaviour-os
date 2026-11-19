from __future__ import annotations

from tests.support import MutableClock, at, make_engine


def _check_in(engine, clock, day: str, steps: int, hour: int = 21) -> None:
    year, month, dom = (int(part) for part in day.split("-"))
    clock.set(at(year, month, dom, hour, 0))
    engine.check_in(local_date=day, steps=steps, request_id=f"checkin-{day}")


def _midnight_after(clock, day: str) -> None:
    year, month, dom = (int(part) for part in day.split("-"))
    clock.set(at(year, month, dom + 1, 0, 1))


def test_streak_doubling_and_void_are_bounded_and_neutral(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    _check_in(engine, clock, "2026-11-18", 100)
    _midnight_after(clock, "2026-11-18")
    hit = engine.status("2026-11-18")
    assert hit["outcome"] == "HIT"
    assert hit["evaluation"]["streak_after"] == 1
    assert hit["evaluation"]["miss_flag_after"] is False
    assert engine.status("2026-11-19")["goal"]["principal_wei"] == "10"

    _check_in(engine, clock, "2026-11-19", 100)
    _midnight_after(clock, "2026-11-19")
    second_hit = engine.status("2026-11-19")
    assert second_hit["evaluation"]["streak_after"] == 2
    assert second_hit["evaluation"]["miss_flag_after"] is False

    _check_in(engine, clock, "2026-11-20", 0)
    _midnight_after(clock, "2026-11-20")
    miss = engine.status("2026-11-20")
    assert miss["outcome"] == "MISS"
    assert miss["evaluation"]["streak_after"] == 0
    assert miss["evaluation"]["miss_flag_after"] is True
    assert engine.status("2026-11-21")["goal"]["principal_wei"] == "20"

    _check_in(engine, clock, "2026-11-21", 0)
    _midnight_after(clock, "2026-11-21")
    assert engine.status("2026-11-21")["evaluation"]["miss_flag_after"] is True
    assert engine.status("2026-11-22")["goal"]["principal_wei"] == "20"

    _check_in(engine, clock, "2026-11-22", 0)
    _midnight_after(clock, "2026-11-22")
    assert engine.status("2026-11-22")["evaluation"]["miss_flag_after"] is True
    assert engine.status("2026-11-23")["goal"]["principal_wei"] == "20"

    _check_in(engine, clock, "2026-11-23", 100)
    _midnight_after(clock, "2026-11-23")
    cleared = engine.status("2026-11-23")
    assert cleared["evaluation"]["streak_after"] == 1
    assert cleared["evaluation"]["miss_flag_after"] is False
    assert engine.status("2026-11-24")["goal"]["principal_wei"] == "10"


def test_miss_void_miss_retains_doubling_without_compounding(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    _check_in(engine, clock, "2026-11-18", 0)
    _midnight_after(clock, "2026-11-18")
    assert engine.status("2026-11-18")["outcome"] == "MISS"
    assert engine.status("2026-11-19")["goal"]["principal_wei"] == "20"

    _midnight_after(clock, "2026-11-19")
    void = engine.status("2026-11-19")
    assert void["outcome"] == "VOID"
    assert void["evaluation"]["streak_after"] == 0
    assert void["evaluation"]["miss_flag_after"] is True
    assert engine.status("2026-11-20")["goal"]["principal_wei"] == "20"

    _check_in(engine, clock, "2026-11-20", 0)
    _midnight_after(clock, "2026-11-20")
    assert engine.status("2026-11-20")["outcome"] == "MISS"
    assert engine.status("2026-11-20")["evaluation"]["miss_flag_after"] is True
    assert engine.status("2026-11-21")["goal"]["principal_wei"] == "20"


def test_unfunded_days_keep_behavioural_streak_and_warn_not_funded(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    _check_in(engine, clock, "2026-11-18", 100)
    _midnight_after(clock, "2026-11-18")

    status = engine.status("2026-11-18")
    assert status["outcome"] == "HIT"
    assert status["evaluation"]["streak_after"] == 1
    assert status["coverage"]["state"] == "UNFUNDED"
    assert status["coverage"]["principal_wei"] == "0"
    assert "unfunded" in status["coverage"]["warning"].lower()
    assert "no escrow consequence" in status["coverage"]["warning"].lower()

    record = engine.history("2026-11-18", "2026-11-18")["records"][0]
    assert record["coverage"]["state"] == "UNFUNDED"
    assert "unfunded" in record["coverage"]["warning"].lower()
