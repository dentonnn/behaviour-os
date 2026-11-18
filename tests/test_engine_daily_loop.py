from tests.support import MutableClock, at, make_engine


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
