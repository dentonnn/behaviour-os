from __future__ import annotations

from datetime import timedelta

import pytest

from behaviour_os.engine import ACCEPTED_REWARD_RULE, Engine
from behaviour_os.ports import FakeChainPort
from tests.support import (
    FakeCorosPort,
    FakeNotifierPort,
    MutableClock,
    at,
    make_engine,
)

START = at(2030, 1, 1)


def _instant(index: int, hour: int = 10, minute: int = 0):
    return START + timedelta(days=index, hours=hour, minutes=minute)


def _day(index: int) -> str:
    return _instant(index).date().isoformat()


def _open_day(engine, chain, clock, index: int, steps: int | None):
    instant = _instant(index)
    clock.set(instant)
    day = instant.date().isoformat()
    quote = engine.place_stake(
        local_date=day, request_id=f"quote-{day}"
    )
    amount = int(quote["quote_wei"])
    tx_hash = f"0xdeposit{index}"
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=amount,
        tx_hash=tx_hash,
        state="CONFIRMED",
        at=instant,
    )
    confirmed = engine.place_stake(
        local_date=day, request_id=f"confirm-{day}", tx_hash=tx_hash
    )
    assert confirmed["coverage"]["state"] == "FUNDED"
    if steps is not None:
        engine.check_in(local_date=day, steps=steps, request_id=f"checkin-{day}")
    return day, amount


def _close_day(engine, clock, index: int):
    day = _day(index)
    clock.set(_instant(index + 1, hour=0, minute=1))
    engine.status(day)
    return engine.settle(local_date=day, request_id=f"settle-{day}")


def _pot_scenario(
    tmp_path,
    pot_wei: int,
    *,
    reward_rule=ACCEPTED_REWARD_RULE,
):
    clock = MutableClock(_instant(0))
    chain = FakeChainPort(path=tmp_path / "chain-state.json")
    engine = make_engine(tmp_path, clock, chain=chain, reward_rule=reward_rule)
    engine.set_target(
        target=100, base_stake_wei=pot_wei if pot_wei > 0 else 10, request_id="setup"
    )
    if pot_wei > 0:
        _open_day(engine, chain, clock, 0, steps=0)
        _close_day(engine, clock, 0)
    first_hit = 1 if pot_wei > 0 else 0
    for index in range(first_hit, first_hit + 7):
        _open_day(engine, chain, clock, index, steps=100)
        _close_day(engine, clock, index)
    return engine, chain, clock, first_hit + 6


def test_reward_rule_is_versioned_and_visible_in_status_and_history(tmp_path):
    engine, chain, clock, milestone_index = _pot_scenario(tmp_path, 10)

    status = engine.status(_day(milestone_index))
    rule = status["reward"]["rule"]
    assert rule["configured"] is True
    assert rule["version"] == "reward-rule-v1"
    assert rule["milestone_days"] == 7
    assert rule["numerator"] == 1
    assert rule["denominator"] == 2
    assert rule["cadence"] == "FIRST_MILESTONE_ONLY"
    assert rule["repeat_cadence"] == {
        "state": "DISABLED",
        "reason": "REPEAT_MILESTONE_DISABLED",
    }

    history = engine.history(from_date=_day(0), to_date=_day(milestone_index))
    assert history["reward_rule"]["version"] == "reward-rule-v1"
    milestone = [
        record
        for record in history["records"]
        if record["local_date"] == _day(milestone_index)
    ][0]
    assert milestone["reward"]["allocation"]["allocation_id"] == (
        "reward:first-7-day"
    )
    assert milestone["reward"]["allocation"]["rule_version"] == "reward-rule-v1"


def test_unconfigured_rule_leaves_pot_untouched_and_reports_typed_disabled(tmp_path):
    engine, chain, clock, milestone_index = _pot_scenario(
        tmp_path, 10, reward_rule=None
    )

    status = engine.status(_day(milestone_index))
    assert status["reward"]["rule"]["configured"] is False
    assert status["reward"]["eligibility"] == {
        "state": "DISABLED",
        "reason": "REWARD_RULE_UNCONFIGURED",
    }
    assert status["reward"]["allocation"] is None

    engine.process_pending_effects()
    assert chain.pot_wei() == "10"
    reward_claims = [
        claim for claim in engine.status(_day(milestone_index))["claims"]
        if claim["kind"] == "REWARD"
    ]
    assert reward_claims == []


@pytest.mark.parametrize(
    ("pot_wei", "expected_amount", "expected_pot_after", "expected_state"),
    [
        (0, "0", "0", "ZERO_ALLOCATION"),
        (1, "0", "1", "ZERO_ALLOCATION"),
        (5, "2", "3", "CONFIRMED"),
        (10, "5", "5", "CONFIRMED"),
    ],
)
def test_half_pot_allocation_uses_exact_integer_division(
    tmp_path, pot_wei, expected_amount, expected_pot_after, expected_state
):
    engine, chain, clock, milestone_index = _pot_scenario(tmp_path, pot_wei)
    engine.process_pending_effects()

    status = engine.status(_day(milestone_index))
    allocation = status["reward"]["allocation"]
    assert allocation["allocation_id"] == "reward:first-7-day"
    assert allocation["pot_at_allocation_wei"] == str(pot_wei)
    assert allocation["amount_wei"] == expected_amount
    assert allocation["state"] == expected_state
    assert chain.pot_wei() == expected_pot_after

    reward_claims = [claim for claim in status["claims"] if claim["kind"] == "REWARD"]
    if expected_amount == "0":
        assert reward_claims == []
        assert allocation["claim_id"] is None
    else:
        assert len(reward_claims) == 1
        assert reward_claims[0]["amount_wei"] == expected_amount
        assert reward_claims[0]["claim_id"] == allocation["claim_id"]
        assert reward_claims[0]["claim_id"].startswith("claim:reward:")
        refund_claims = [
            claim for claim in status["claims"] if claim["kind"] == "REFUND"
        ]
        assert all(
            reward_claims[0]["claim_id"] != claim["claim_id"]
            for claim in refund_claims
        )


def test_void_is_neutral_for_the_streak_and_reaches_the_milestone(tmp_path):
    clock = MutableClock(_instant(0))
    chain = FakeChainPort(path=tmp_path / "chain-state.json")
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    _open_day(engine, chain, clock, 0, steps=0)
    _close_day(engine, clock, 0)
    for index in range(1, 7):
        _open_day(engine, chain, clock, index, steps=100)
        _close_day(engine, clock, index)
    _open_day(engine, chain, clock, 7, steps=None)
    _close_day(engine, clock, 7)
    assert engine.status(_day(7))["reward"]["allocation"] is None

    _open_day(engine, chain, clock, 8, steps=100)
    _close_day(engine, clock, 8)
    status = engine.status(_day(8))
    assert status["evaluation"]["streak_after"] == 7
    assert status["reward"]["allocation"]["local_date"] == _day(8)
    engine.process_pending_effects()
    assert chain.pot_wei() == "5"


def test_repeat_milestone_after_a_reset_is_typed_disabled_not_allocated(tmp_path):
    engine, chain, clock, first_milestone = _pot_scenario(tmp_path, 10)
    engine.process_pending_effects()
    first_status = engine.status(_day(first_milestone))
    first_claim_id = first_status["reward"]["allocation"]["claim_id"]
    assert first_claim_id is not None
    assert chain.pot_wei() == "5"

    _open_day(engine, chain, clock, 8, steps=0)
    _close_day(engine, clock, 8)
    reset = engine.status(_day(8))
    assert reset["evaluation"]["streak_after"] == 0
    assert reset["reward"]["allocation"] is None

    for index in range(9, 16):
        _open_day(engine, chain, clock, index, steps=100)
        _close_day(engine, clock, index)

    status = engine.status(_day(15))
    assert status["evaluation"]["streak_after"] == 7
    event = status["reward"]["allocation"]
    assert event["state"] == "DISABLED"
    assert event["reason"] == "REPEAT_MILESTONE_DISABLED"
    assert event["allocation_id"] is None
    assert event["amount_wei"] == "0"

    engine.process_pending_effects()
    assert chain.pot_wei() == "15"
    first_claims = engine.status(_day(first_milestone))["claims"]
    reward_claims = [claim for claim in first_claims if claim["kind"] == "REWARD"]
    assert [claim["claim_id"] for claim in reward_claims] == [first_claim_id]


def test_allocation_failure_retries_without_changing_frozen_outcomes_or_losing_claims(
    tmp_path,
):
    engine, chain, clock, milestone_index = _pot_scenario(tmp_path, 10)
    before = engine.status(_day(milestone_index))

    chain.set_mode(reward="failed")
    engine.process_pending_effects()
    failed = engine.status(_day(milestone_index))
    assert failed["outcome"] == before["outcome"] == "HIT"
    assert failed["evaluation"]["streak_after"] == 7
    assert failed["reward"]["allocation"]["state"] == "FAILED"
    assert chain.pot_wei() == "10"
    assert [c for c in failed["claims"] if c["kind"] == "REWARD"] == []

    chain.set_mode(reward="confirmed")
    engine.process_pending_effects()
    retried = engine.status(_day(milestone_index))
    allocation = retried["reward"]["allocation"]
    assert allocation["state"] == "CONFIRMED"
    assert allocation["amount_wei"] == "5"
    assert chain.pot_wei() == "5"
    reward_claims = [c for c in retried["claims"] if c["kind"] == "REWARD"]
    assert [claim["amount_wei"] for claim in reward_claims] == ["5"]


def test_restart_and_replayed_processing_cannot_allocate_twice(tmp_path):
    engine, chain, clock, milestone_index = _pot_scenario(tmp_path, 10)
    engine.process_pending_effects()
    first = engine.status(_day(milestone_index))["reward"]["allocation"]
    assert first["state"] == "CONFIRMED"
    assert chain.pot_wei() == "5"

    restarted = Engine(
        db_path=tmp_path / "behaviour.sqlite3",
        clock=clock,
        coros=FakeCorosPort(),
        chain=FakeChainPort(path=tmp_path / "chain-state.json"),
        notifier=FakeNotifierPort(),
    )
    restarted.process_pending_effects()
    restarted.process_pending_effects()
    restarted.advance()
    restarted.recover()

    status = restarted.status(_day(milestone_index))
    assert status["reward"]["allocation"]["allocation_id"] == "reward:first-7-day"
    assert status["reward"]["allocation"]["claim_id"] == first["claim_id"]
    assert chain.pot_wei() == "5"

    with restarted.repo.transaction() as conn:
        reward_actions = conn.execute(
            "SELECT COUNT(*) AS total FROM chain_actions WHERE kind = 'REWARD'"
        ).fetchone()["total"]
        reward_events = conn.execute(
            "SELECT COUNT(*) AS total FROM reward_events"
            " WHERE allocation_id IS NOT NULL"
        ).fetchone()["total"]
        reward_claims = conn.execute(
            "SELECT COUNT(*) AS total FROM claims WHERE kind = 'REWARD'"
        ).fetchone()["total"]
    assert reward_actions == 1
    assert reward_events == 1
    assert reward_claims == 1


def test_mcp_status_and_history_expose_the_reward_seam(tmp_path):
    import asyncio
    import json

    from behaviour_os.mcp_server import build_server

    engine, chain, clock, milestone_index = _pot_scenario(tmp_path, 10)
    engine.process_pending_effects()

    def structured(result):
        if result.structured_content is not None:
            return result.structured_content
        return json.loads(result.content[0].text)

    async def journey():
        server = build_server(engine)
        status = structured(
            await server.call_tool("status", {"local_date": _day(milestone_index)})
        )
        assert status["reward"]["rule"]["version"] == "reward-rule-v1"
        assert status["reward"]["allocation"]["allocation_id"] == (
            "reward:first-7-day"
        )
        assert status["reward"]["allocation"]["pot_at_allocation_wei"] == "10"
        assert any(claim["kind"] == "REWARD" for claim in status["claims"])

        history = structured(
            await server.call_tool(
                "history", {"from_date": _day(0), "to_date": _day(milestone_index)}
            )
        )
        milestone = history["records"][-1]
        assert milestone["reward"]["allocation"]["allocation_id"] == (
            "reward:first-7-day"
        )
        assert milestone["reward"]["allocation"]["claim_id"]

    asyncio.run(journey())
