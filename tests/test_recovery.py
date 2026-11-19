from __future__ import annotations

from behaviour_os.ports import FakeChainPort
from behaviour_os.timeutil import utc_iso
from tests.support import FakeCorosPort, MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"


def _fund(engine, chain, day: str) -> None:
    quote = engine.place_stake(local_date=day, request_id=f"stake-{day}")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash=f"0xdep-{day}",
        state="CONFIRMED",
        at=at(*[int(part) for part in day.split("-")], 12),
    )
    engine.place_stake(
        local_date=day, request_id=f"confirm-{day}", tx_hash=f"0xdep-{day}"
    )


def _prepared_queued_settlement(tmp_path, clock, chain):
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _fund(engine, chain, "2026-11-18")
    engine.check_in(local_date="2026-11-18", steps=100, request_id="ci")
    clock.set(at(2026, 11, 19, 0, 1))
    engine.status("2026-11-18")
    with engine.repo.transaction() as conn:
        action = dict(
            conn.execute(
                "SELECT * FROM chain_actions WHERE operation_key = 'settle:2026-11-18'"
            ).fetchone()
        )
        claims = conn.execute("SELECT COUNT(*) AS value FROM claims").fetchone()["value"]
    assert action["state"] == "QUEUED"
    assert claims == 0
    return engine, action


def test_recover_attempts_persisted_intent_once_without_duplication(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    _, action = _prepared_queued_settlement(tmp_path, clock, chain)

    restarted = make_engine(tmp_path, clock, chain=chain)
    first = restarted.recover()

    assert first["ok"] is True
    assert restarted.status("2026-11-18")["settlement"]["state"] == "CONFIRMED"
    assert len(restarted.status("2026-11-18")["claims"]) == 1
    assert restarted.status("2026-11-18")["settlement"]["attempts"] == 1

    second = restarted.recover()

    assert second["ok"] is True
    assert restarted.status("2026-11-18")["settlement"]["attempts"] == 1
    assert len(restarted.status("2026-11-18")["claims"]) == 1
    assert chain.action_status(action["operation_key"])["state"] == "CONFIRMED"


def test_recover_reconciles_external_attempt_before_resuming(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    _, action = _prepared_queued_settlement(tmp_path, clock, chain)
    chain.settle(
        action["operation_key"],
        action["round_nonce"],
        "HIT",
        at=at(2026, 11, 19, 0, 2),
    )

    restarted = make_engine(tmp_path, clock, chain=chain)
    recovered = restarted.recover()

    assert any(
        item["operation_key"] == action["operation_key"]
        and item["state"] == "CONFIRMED"
        for item in recovered["reconciled"]
    )
    assert restarted.status("2026-11-18")["settlement"]["state"] == "CONFIRMED"
    assert len(restarted.status("2026-11-18")["claims"]) == 1


def test_catch_up_evaluates_elapsed_dates_in_order_with_pre_cutoff_evidence(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros=coros)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    engine.check_in(local_date="2026-11-18", steps=100, request_id="ci-18")
    from datetime import date

    from behaviour_os.models import ObservationInput

    coros.readings.append(
        ObservationInput(
            source="COROS",
            local_date=date(2026, 11, 19),
            steps=500,
            received_at=at(2026, 11, 20, 1, 0),
            external_id="late-19",
        )
    )
    engine.ingest()

    clock.set(at(2026, 11, 21, 9, 0))
    restarted = make_engine(tmp_path, clock, coros=coros)
    restarted.recover()

    day18 = restarted.status("2026-11-18")
    day19 = restarted.status("2026-11-19")
    day20 = restarted.status("2026-11-20")
    assert day18["outcome"] == "HIT"
    assert day18["evaluation"]["streak_after"] == 1
    assert day19["outcome"] == "VOID"
    assert day19["evaluation"]["streak_after"] == 1
    assert day19["evaluation"]["absence_reason"] == "NO_USABLE_OBSERVATION"
    assert day20["outcome"] == "VOID"
    assert day20["evaluation"]["streak_after"] == 1
    record = restarted.history("2026-11-19", "2026-11-19")["records"][0]
    assert record["late_backfill"] is True
    assert record["selected_observation"] is None


def test_recover_resumes_a_claim_intent_that_crashed_before_update(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _fund(engine, chain, "2026-11-18")
    engine.check_in(local_date="2026-11-18", steps=100, request_id="ci")
    clock.set(at(2026, 11, 19, 0, 1))
    settled = engine.settle(local_date="2026-11-18", request_id="settle")
    claim = settled["claims"][0]
    operation_key = f"claim:{claim['claim_id']}"
    now = utc_iso(clock.now())
    with engine.repo.transaction() as conn:
        action = dict(
            conn.execute(
                "SELECT * FROM chain_actions WHERE operation_key = 'settle:2026-11-18'"
            ).fetchone()
        )
        conn.execute(
            "INSERT INTO chain_actions (operation_key, local_date, round_nonce, kind,"
            " intent_json, state, attempts, updated_at) VALUES (?, ?, ?, 'CLAIM', ?,"
            " 'QUEUED', 0, ?)",
            (
                operation_key,
                "2026-11-18",
                action["round_nonce"],
                '{"claim_id": "%s", "payee": "%s"}' % (claim["claim_id"], WALLET),
                now,
            ),
        )
    chain.claim(operation_key, claim["claim_id"], WALLET, at=at(2026, 11, 19, 0, 2))

    restarted = make_engine(tmp_path, clock, chain=chain)
    restarted.recover()

    assert restarted.status("2026-11-18")["claims"][0]["state"] == "CONFIRMED"
    assert chain.action_status(operation_key)["state"] == "CONFIRMED"
