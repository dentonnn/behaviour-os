from __future__ import annotations

import pytest

from tests.support import MutableClock, at, make_engine


def _insert_manual(conn, received_at: str, steps: int) -> None:
    conn.execute(
        "INSERT INTO observations"
        " (source, local_date, steps, received_at, validation_status)"
        " VALUES ('MANUAL', '2026-11-18', ?, ?, 'VALID')",
        (steps, received_at),
    )


@pytest.mark.parametrize(
    "earlier, later",
    [
        ("2026-11-18T02:00:00Z", "2026-11-18T02:00:00.500000Z"),
        ("2026-11-18T10:00:00+08:00", "2026-11-18T02:00:01Z"),
    ],
)
def test_mixed_precision_legacy_timestamps_select_the_later_instant(
    tmp_path, earlier, later
):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    with engine.repo.transaction() as conn:
        _insert_manual(conn, earlier, 5_000)
        _insert_manual(conn, later, 12_000)

    snapshot = engine.check()

    assert snapshot["steps"] == 12_000
    record = engine.history("2026-11-18", "2026-11-18")["records"][0]
    assert [observation["steps"] for observation in record["observations"]] == [
        5_000,
        12_000,
    ]
    assert record["selected_observation"]["steps"] == 12_000


def test_outcome_uses_the_later_mixed_format_observation_at_cutoff(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    with engine.repo.transaction() as conn:
        _insert_manual(conn, "2026-11-18T02:00:00Z", 100)
        _insert_manual(conn, "2026-11-18T02:00:00.750000Z", 12_000)

    clock.set(at(2026, 11, 19, 0, 1))

    frozen = engine.status("2026-11-18")

    assert frozen["outcome"] == "HIT"
    assert frozen["evaluation"]["selected_steps"] == 12_000
