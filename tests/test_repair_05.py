from __future__ import annotations

from datetime import timedelta

from behaviour_os.engine import ACCEPTED_REWARD_RULE
from behaviour_os.ports import FakeChainPort
from tests.support import MutableClock, at, make_engine

START = at(2030, 1, 1)
CHAIN_STATE = "chain-state.json"


def _instant(index: int, hour: int = 10, minute: int = 0):
    return START + timedelta(days=index, hours=hour, minutes=minute)


def _day(index: int) -> str:
    return _instant(index).date().isoformat()


def _open_day(engine, chain, clock, index: int, steps: int | None):
    clock.set(_instant(index))
    day = _day(index)
    quote = engine.place_stake(local_date=day, request_id=f"quote-{day}")
    amount = int(quote["quote_wei"])
    tx_hash = f"0xdeposit{index}"
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=amount,
        tx_hash=tx_hash,
        state="CONFIRMED",
        at=_instant(index),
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


def _milestone_ready(tmp_path):
    """Reach the seven-day milestone with the reward queued, not yet sent."""
    clock = MutableClock(_instant(0))
    chain = FakeChainPort(path=tmp_path / CHAIN_STATE)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    _open_day(engine, chain, clock, 0, steps=0)
    _close_day(engine, clock, 0)
    assert chain.pot_wei() == "10"
    for index in range(1, 8):
        _open_day(engine, chain, clock, index, steps=100)
        _close_day(engine, clock, index)

    status = engine.status(_day(7))
    assert status["evaluation"]["streak_after"] == 7
    assert status["reward"]["allocation"]["state"] == "QUEUED"
    return engine, chain, clock


def _restart_unconfigured(tmp_path, clock, chain):
    return make_engine(
        tmp_path,
        clock,
        chain=FakeChainPort(path=tmp_path / CHAIN_STATE),
        reward_rule=None,
    )


def test_pending_reward_retry_is_gated_when_the_rule_disappears(tmp_path):
    engine, chain, clock = _milestone_ready(tmp_path)
    chain.set_mode(reward="failed")
    engine.process_pending_effects()
    failed = engine.status(_day(7))["reward"]["allocation"]
    assert failed["state"] == "FAILED"
    assert chain.pot_wei() == "10"

    chain.set_mode(reward="confirmed")
    restarted = _restart_unconfigured(tmp_path, clock, chain)
    restarted.process_pending_effects()

    status = restarted.status(_day(7))
    allocation = status["reward"]["allocation"]
    assert allocation["state"] == "DISABLED"
    assert allocation["reason"] == "REWARD_RULE_UNCONFIGURED"
    assert chain.pot_wei() == "10"
    assert [c for c in status["claims"] if c["kind"] == "REWARD"] == []


def test_pending_reward_recovery_is_gated_when_the_rule_disappears(tmp_path):
    engine, chain, clock = _milestone_ready(tmp_path)

    restarted = _restart_unconfigured(tmp_path, clock, chain)
    restarted.recover()

    status = restarted.status(_day(7))
    allocation = status["reward"]["allocation"]
    assert allocation["state"] == "DISABLED"
    assert allocation["reason"] == "REWARD_RULE_UNCONFIGURED"
    assert chain.pot_wei() == "10"
    assert [c for c in status["claims"] if c["kind"] == "REWARD"] == []


def _milestone_with_pending_settlement(tmp_path):
    clock = MutableClock(_instant(0))
    chain = FakeChainPort(path=tmp_path / CHAIN_STATE)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    _open_day(engine, chain, clock, 0, steps=0)
    _close_day(engine, clock, 0)
    assert chain.pot_wei() == "10"

    chain.set_mode(settlement="uncertain")
    _open_day(engine, chain, clock, 1, steps=100)
    _close_day(engine, clock, 1)
    chain.set_mode(settlement="confirmed")

    for index in range(2, 8):
        _open_day(engine, chain, clock, index, steps=100)
        _close_day(engine, clock, index)
    return engine, chain, clock


def test_reward_pot_is_snapshotted_at_the_milestone_not_resampled(tmp_path):
    engine, chain, clock = _milestone_with_pending_settlement(tmp_path)

    at_reach = engine.status(_day(7))["reward"]["allocation"]
    assert at_reach["state"] == "ELIGIBLE"
    assert at_reach["pot_at_allocation_wei"] == "10"
    assert at_reach["amount_wei"] == "0"

    _open_day(engine, chain, clock, 8, steps=0)
    _close_day(engine, clock, 8)
    assert chain.pot_wei() == "20"

    engine.recover()

    status = engine.status(_day(7))
    allocation = status["reward"]["allocation"]
    assert allocation["state"] == "CONFIRMED"
    assert allocation["pot_at_allocation_wei"] == "10"
    assert allocation["amount_wei"] == "5"
    assert chain.pot_wei() == "15"
