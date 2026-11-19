from datetime import date, datetime

from behaviour_os.timeutil import UTC
from tests.support import FakeCorosPort, MutableClock, at, make_engine


def test_initial_set_target_opens_today_and_status_reports_unfunded(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)

    result = engine.set_target(
        target=10_000,
        base_stake_wei=5_000_000_000_000_000,
        request_id="req-setup-1",
    )

    assert result["ok"] is True
    assert result["effective_date"] == "2026-11-18"
    assert result["opened_today"] is True

    status = engine.status()

    assert status["ok"] is True
    assert status["effective_date"] == "2026-11-18"
    assert status["goal"]["target"] == 10_000
    assert status["goal"]["base_stake_wei"] == "5000000000000000"
    assert status["outcome"] == "PENDING"
    assert status["coverage"]["state"] == "UNFUNDED"
    assert status["coverage"]["principal_wei"] == "0"


import pytest

from behaviour_os.errors import DomainError


def test_initial_setup_requires_base_stake(tmp_path):
    engine = make_engine(tmp_path, MutableClock(at(2026, 11, 18, 10, 0)))

    with pytest.raises(DomainError) as raised:
        engine.set_target(target=10_000, base_stake_wei=None, request_id="req-1")

    assert raised.value.code == "BASE_STAKE_REQUIRED"


def test_status_before_setup_is_a_typed_setup_error(tmp_path):
    engine = make_engine(tmp_path, MutableClock(at(2026, 11, 18, 10, 0)))

    with pytest.raises(DomainError) as raised:
        engine.status()

    assert raised.value.code == "SETUP_REQUIRED"


@pytest.mark.parametrize(
    "target, base_stake, code",
    [
        (0, 100, "INVALID_TARGET"),
        (-5, 100, "INVALID_TARGET"),
        (10_000.5, 100, "INVALID_TARGET"),
        (True, 100, "INVALID_TARGET"),
        (10_000, 0, "INVALID_BASE_STAKE"),
        (10_000, -1, "INVALID_BASE_STAKE"),
        (10_000, 1.5, "INVALID_BASE_STAKE"),
        (10_000, True, "INVALID_BASE_STAKE"),
    ],
)
def test_set_target_rejects_nonpositive_or_noninteger_numbers(
    tmp_path, target, base_stake, code
):
    engine = make_engine(tmp_path, MutableClock(at(2026, 11, 18, 10, 0)))

    with pytest.raises(DomainError) as raised:
        engine.set_target(
            target=target, base_stake_wei=base_stake, request_id="req-1"
        )

    assert raised.value.code == code


def test_later_config_change_applies_next_day_and_cannot_replace_today(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="req-1")

    change = engine.set_target(target=12_000, base_stake_wei=200, request_id="req-2")

    assert change["effective_date"] == "2026-11-19"
    assert change["opened_today"] is False
    assert engine.status()["goal"]["target"] == 10_000

    clock.set(at(2026, 11, 19, 0, 1))

    tomorrow = engine.status()
    assert tomorrow["effective_date"] == "2026-11-19"
    assert tomorrow["goal"]["target"] == 12_000
    assert tomorrow["goal"]["base_stake_wei"] == "200"


from behaviour_os.models import ObservationInput


def test_manual_check_in_records_and_coros_reading_takes_precedence(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="req-1")

    manual = engine.check_in(
        local_date="2026-11-18", steps=8_000, request_id="checkin-1"
    )

    assert manual["ok"] is True
    assert manual["source"] == "MANUAL"
    assert manual["eligible_for_selection"] is True
    assert engine.check()["steps"] == 8_000

    coros.readings.append(
        ObservationInput(
            source="COROS",
            local_date=date(2026, 11, 18),
            steps=9_000,
            received_at=at(2026, 11, 18, 10, 30),
            external_id="coros-2026-11-18",
        )
    )
    refreshed = engine.check(refresh=True)

    assert refreshed["steps"] == 9_000
    assert refreshed["source"] == "COROS"
    assert refreshed["gap"] == 1_000

    later_manual = engine.check_in(
        local_date="2026-11-18", steps=9_500, request_id="checkin-2"
    )
    assert later_manual["eligible_for_selection"] is False
    assert later_manual["precedence"]["coros_available"] is True
    assert engine.check()["steps"] == 9_000


def test_midnight_evaluation_hit_miss_void_and_neutral_streak(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    engine.check_in(local_date="2026-11-18", steps=10_000, request_id="d1")
    clock.set(at(2026, 11, 19, 0, 1))

    hit = engine.status("2026-11-18")
    assert hit["outcome"] == "HIT"
    assert hit["evaluation"]["streak_before"] == 0
    assert hit["evaluation"]["streak_after"] == 1
    assert hit["evaluation"]["miss_flag_after"] is False

    engine.check_in(local_date="2026-11-19", steps=0, request_id="d2")
    clock.set(at(2026, 11, 20, 0, 1))

    miss = engine.status("2026-11-19")
    assert miss["outcome"] == "MISS"
    assert miss["evaluation"]["selected_steps"] == 0
    assert miss["evaluation"]["streak_after"] == 0
    assert miss["evaluation"]["miss_flag_after"] is True

    assert engine.check()["steps"] is None
    assert engine.check()["gap"] is None
    clock.set(at(2026, 11, 21, 0, 1))

    void = engine.status("2026-11-20")
    assert void["outcome"] == "VOID"
    assert void["evaluation"]["selected_steps"] is None
    assert void["evaluation"]["absence_reason"] == "NO_USABLE_OBSERVATION"
    assert void["evaluation"]["streak_after"] == 0
    assert void["evaluation"]["miss_flag_after"] is True


def test_doubling_is_bounded_and_void_preserves_it(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    engine.check_in(local_date="2026-11-18", steps=5_000, request_id="d1")
    clock.set(at(2026, 11, 19, 0, 1))
    assert engine.status("2026-11-19")["goal"]["principal_wei"] == "200"

    engine.check_in(local_date="2026-11-19", steps=0, request_id="d2")
    clock.set(at(2026, 11, 20, 0, 1))
    assert engine.status("2026-11-20")["goal"]["principal_wei"] == "200"

    clock.set(at(2026, 11, 21, 0, 1))
    assert engine.status("2026-11-20")["outcome"] == "VOID"
    assert engine.status("2026-11-21")["goal"]["principal_wei"] == "200"

    engine.check_in(local_date="2026-11-21", steps=10_000, request_id="d4")
    clock.set(at(2026, 11, 22, 0, 1))
    assert engine.status("2026-11-22")["goal"]["principal_wei"] == "100"


def test_request_ids_replay_identically_and_conflict_on_reuse(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros)

    first = engine.set_target(target=10_000, base_stake_wei=100, request_id="req-1")
    replay = engine.set_target(target=10_000, base_stake_wei=100, request_id="req-1")
    assert replay == first

    with pytest.raises(DomainError) as raised:
        engine.set_target(target=11_000, base_stake_wei=100, request_id="req-1")
    assert raised.value.code == "REQUEST_ID_CONFLICT"

    with pytest.raises(DomainError) as raised:
        engine.check_in(
            local_date="2026-11-18", steps=500, request_id="req-1"
        )
    assert raised.value.code == "REQUEST_ID_CONFLICT"

    manual = engine.check_in(
        local_date="2026-11-18", steps=8_000, request_id="checkin-1"
    )
    coros.readings.append(
        ObservationInput(
            source="COROS",
            local_date=date(2026, 11, 18),
            steps=20_000,
            received_at=at(2026, 11, 18, 11, 0),
            external_id="coros-late",
        )
    )
    engine.check(refresh=True)
    replayed_manual = engine.check_in(
        local_date="2026-11-18", steps=8_000, request_id="checkin-1"
    )
    assert replayed_manual == manual
    assert replayed_manual["eligible_for_selection"] is True

    restarted = make_engine(tmp_path, clock, coros)
    assert (
        restarted.set_target(
            target=10_000, base_stake_wei=100, request_id="req-1"
        )
        == first
    )
    assert (
        restarted.check_in(
            local_date="2026-11-18", steps=8_000, request_id="checkin-1"
        )
        == manual
    )


def test_history_is_inclusive_paginated_and_snapshot_stable(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    engine.check_in(local_date="2026-11-18", steps=12_000, request_id="d1")
    clock.set(at(2026, 11, 19, 9, 0))
    engine.status("2026-11-19")

    first = engine.history("2026-11-18", "2026-11-25", page_size=1)
    assert [r["local_date"] for r in first["records"]] == ["2026-11-18"]
    assert first["has_more"] is True
    cursor = first["next_cursor"]

    clock.set(at(2026, 11, 20, 9, 0))
    engine.status("2026-11-20")
    second = engine.history("2026-11-18", "2026-11-25", page_size=1, cursor=cursor)

    assert [r["local_date"] for r in second["records"]] == ["2026-11-19"]
    assert second["has_more"] is False

    fresh = engine.history("2026-11-18", "2026-11-25", page_size=2)
    assert [r["local_date"] for r in fresh["records"]] == ["2026-11-18", "2026-11-19"]
    assert fresh["has_more"] is True


def test_late_backfill_is_visible_without_changing_frozen_outcome(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    engine.check_in(local_date="2026-11-18", steps=12_000, request_id="d1")

    clock.set(at(2026, 11, 21, 9, 0))
    assert engine.status("2026-11-19")["outcome"] == "VOID"

    coros.readings.append(
        ObservationInput(
            source="COROS",
            local_date=date(2026, 11, 19),
            steps=20_000,
            received_at=at(2026, 11, 20, 1, 0),
            external_id="coros-backfill-19",
        )
    )
    engine.check(refresh=True)

    assert engine.status("2026-11-19")["outcome"] == "VOID"

    page = engine.history("2026-11-19", "2026-11-19")
    record = page["records"][0]
    assert record["outcome"] == "VOID"
    assert record["late_backfill"] is True
    assert record["observations"][0]["source"] == "COROS"
    assert record["observations"][0]["late"] is True
    assert record["selected_observation"] is None


def test_manual_corrections_append_and_latest_before_cutoff_wins(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    engine.check_in(local_date="2026-11-18", steps=5_000, request_id="c1")
    engine.check_in(local_date="2026-11-18", steps=7_000, request_id="c2")

    assert engine.check()["steps"] == 7_000
    record = engine.history("2026-11-18", "2026-11-18")["records"][0]
    assert [o["steps"] for o in record["observations"]] == [5_000, 7_000]
    assert [o["selected"] for o in record["observations"]] == [False, True]


def test_check_in_rejects_non_today_invalid_steps_and_post_cutoff(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    with pytest.raises(DomainError) as raised:
        engine.check_in(local_date="2026-11-17", steps=100, request_id="c1")
    assert raised.value.code == "DATE_NOT_TODAY"

    for bad in (-1, 1.5, True):
        with pytest.raises(DomainError) as raised:
            engine.check_in(local_date="2026-11-18", steps=bad, request_id="c2")
        assert raised.value.code == "INVALID_STEPS"

    clock.set(at(2026, 11, 19, 0, 0))
    with pytest.raises(DomainError) as raised:
        engine.check_in(local_date="2026-11-18", steps=100, request_id="c3")
    assert raised.value.code == "DATE_NOT_TODAY"


def test_refresh_failure_is_explicit_and_never_invents_zero(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    coros.fail = True

    result = engine.check(refresh=True)

    assert result["connectivity"]["state"] == "DEGRADED"
    assert "timeout" in result["connectivity"]["reason"]
    assert result["steps"] is None
    assert result["gap"] is None


def test_invalid_coros_reading_does_not_block_manual_fallback(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    coros.readings.append(
        ObservationInput(
            source="COROS",
            local_date=date(2026, 11, 18),
            steps=15_000,
            received_at=at(2026, 11, 18, 9, 0),
            validation_status="INVALID",
            external_id="bad-coros",
        )
    )
    engine.check(refresh=True)

    manual = engine.check_in(
        local_date="2026-11-18", steps=8_000, request_id="c1"
    )

    assert manual["eligible_for_selection"] is True
    assert engine.check()["source"] == "MANUAL"
    assert engine.check()["steps"] == 8_000


def test_check_after_midnight_evaluates_before_opening_doubled_day(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    engine.check_in(local_date="2026-11-18", steps=5_000, request_id="d1")

    clock.set(at(2026, 11, 19, 0, 1))
    engine.check()

    assert engine.status("2026-11-18")["outcome"] == "MISS"
    assert engine.status("2026-11-19")["goal"]["principal_wei"] == "200"


def test_history_caps_page_size_and_states_next_action(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    page = engine.history("2026-11-18", "2026-11-18", page_size=500)

    assert page["page_size"] == 50
    assert isinstance(page["next_action"], str) and page["next_action"]
    record = page["records"][0]
    assert record["commitment"]["opened_at"].endswith("Z")
    assert record["commitment"]["timezone"] == "Asia/Hong_Kong"
    assert record["commitment"]["rule_version"] == "bos-rules-v1"


def test_cumulative_coros_snapshots_are_never_summed(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    coros.readings.extend(
        [
            ObservationInput(
                source="COROS",
                local_date=date(2026, 11, 18),
                steps=9_000,
                received_at=at(2026, 11, 18, 9, 0),
                external_id="snapshot-0900",
            ),
            ObservationInput(
                source="COROS",
                local_date=date(2026, 11, 18),
                steps=12_000,
                received_at=at(2026, 11, 18, 10, 0),
                external_id="snapshot-1000",
            ),
        ]
    )

    engine.check(refresh=True)

    assert engine.check()["steps"] == 12_000
    record = engine.history("2026-11-18", "2026-11-18")["records"][0]
    assert [o["steps"] for o in record["observations"]] == [9_000, 12_000]
    assert record["selected_observation"]["steps"] == 12_000


def test_manual_correction_later_by_instant_wins_across_timestamp_precision(tmp_path):
    clock = MutableClock(datetime(2026, 11, 17, 18, 0, tzinfo=UTC))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    engine.check_in(local_date="2026-11-18", steps=5_000, request_id="c1")
    clock.set(datetime(2026, 11, 17, 18, 0, 0, 500_000, tzinfo=UTC))
    engine.check_in(local_date="2026-11-18", steps=12_000, request_id="c2")

    assert engine.check()["steps"] == 12_000

    clock.set(datetime(2026, 11, 18, 16, 0, 1, tzinfo=UTC))

    frozen = engine.status("2026-11-18")
    assert frozen["outcome"] == "HIT"
    assert frozen["evaluation"]["selected_steps"] == 12_000


def test_observation_one_microsecond_after_cutoff_is_not_selected(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    coros.readings.append(
        ObservationInput(
            source="COROS",
            local_date=date(2026, 11, 18),
            steps=12_000,
            received_at=datetime(2026, 11, 18, 16, 0, 0, 1, tzinfo=UTC),
            external_id="coros-after-cutoff",
        )
    )
    clock.set(at(2026, 11, 18, 23, 50))
    engine.check(refresh=True)

    clock.set(at(2026, 11, 19, 0, 1))

    assert engine.status("2026-11-18")["outcome"] == "VOID"
    assert engine.history("2026-11-18", "2026-11-18")["records"][0]["late_backfill"] is True


@pytest.mark.parametrize("bad_date", ["not-a-date", "2026-13-01", "18/11/2026"])
def test_malformed_dates_are_typed_domain_errors(tmp_path, bad_date):
    engine = make_engine(tmp_path, MutableClock(at(2026, 11, 18, 10, 0)))
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    with pytest.raises(DomainError) as raised:
        engine.status(bad_date)
    assert raised.value.code == "INVALID_DATE"

    with pytest.raises(DomainError) as raised:
        engine.check_in(local_date=bad_date, steps=100, request_id="c1")
    assert raised.value.code == "INVALID_DATE"

    with pytest.raises(DomainError) as raised:
        engine.history(bad_date, "2026-11-18")
    assert raised.value.code == "INVALID_DATE"
