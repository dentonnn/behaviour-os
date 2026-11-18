from datetime import date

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
