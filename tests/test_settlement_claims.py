from __future__ import annotations

import pytest

from behaviour_os.errors import DomainError
from behaviour_os.ports import FakeChainPort
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"


def _fund(engine, chain, day: str, request_id: str = "stake") -> None:
    quote = engine.place_stake(local_date=day, request_id=request_id)
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash=f"0xdep-{day}",
        state="CONFIRMED",
        at=at(*[int(part) for part in day.split("-")], 12),
    )
    engine.place_stake(
        local_date=day,
        request_id=f"{request_id}-confirm",
        tx_hash=f"0xdep-{day}",
    )


def _close_day(engine, clock, chain, day: str, steps: int) -> None:
    _fund(engine, chain, day)
    engine.check_in(local_date=day, steps=steps, request_id=f"ci-{day}")
    year, month, dom = (int(part) for part in day.split("-"))
    clock.set(at(year, month, dom + 1, 0, 1))
    engine.status(day)


def test_hit_settlement_confirms_and_creates_claim_then_claim_confirms(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 100)

    settled = engine.settle(local_date="2026-11-18", request_id="settle-1")

    assert settled["ok"] is True
    assert settled["outcome"] == "HIT"
    assert settled["settlement"]["state"] == "CONFIRMED"
    assert settled["settlement"]["operation_key"] == "settle:2026-11-18"
    assert settled["settlement"]["attempts"] == 1
    assert [claim["state"] for claim in settled["claims"]] == ["OUTSTANDING"]

    claimed = engine.claim(request_id="claim-1")

    assert claimed["ok"] is True
    assert [claim["state"] for claim in claimed["claims"]] == ["CONFIRMED"]
    assert claimed["outstanding"] == []
    status = engine.status("2026-11-18")
    assert status["settlement"]["state"] == "CONFIRMED"
    assert status["claims"][0]["state"] == "CONFIRMED"


def test_void_settlement_confirms_refund_claim(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _fund(engine, chain, "2026-11-18")
    clock.set(at(2026, 11, 19, 0, 1))

    settled = engine.settle(local_date="2026-11-18", request_id="settle-1")

    assert settled["outcome"] == "VOID"
    assert settled["settlement"]["state"] == "CONFIRMED"
    assert settled["claims"][0]["state"] == "OUTSTANDING"
    assert settled["claims"][0]["amount_wei"] == "10"


def test_miss_settlement_confirms_without_a_refund_claim(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 0)

    settled = engine.settle(local_date="2026-11-18", request_id="settle-1")

    assert settled["outcome"] == "MISS"
    assert settled["settlement"]["state"] == "CONFIRMED"
    assert settled["claims"] == []
    assert chain.pot_wei() == "10"
    assert engine.claim(request_id="claim-none")["claims"] == []


@pytest.mark.parametrize(
    "mode, expected",
    [
        ("submitted", "SUBMITTED"),
        ("uncertain", "UNCERTAIN"),
        ("failed", "FAILED"),
    ],
)
def test_settlement_exposes_typed_non_confirmed_states(tmp_path, mode, expected):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 100)
    chain.set_mode(settlement=mode)

    settled = engine.settle(local_date="2026-11-18", request_id="settle-1")

    assert settled["settlement"]["state"] == expected
    assert settled["claims"] == []
    assert engine.status("2026-11-18")["settlement"]["state"] == expected


def test_pending_settlement_never_recalculates_result_or_next_multiplier(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 0)
    chain.set_mode(settlement="uncertain")

    settled = engine.settle(local_date="2026-11-18", request_id="settle-1")

    assert settled["settlement"]["state"] == "UNCERTAIN"
    frozen = engine.status("2026-11-18")
    assert frozen["outcome"] == "MISS"
    assert frozen["evaluation"]["streak_after"] == 0
    assert frozen["evaluation"]["miss_flag_after"] is True
    assert engine.status("2026-11-19")["goal"]["principal_wei"] == "20"

    chain.set_mode(settlement="confirmed")
    retried = engine.settle(local_date="2026-11-18", request_id="settle-2")
    assert retried["settlement"]["state"] == "CONFIRMED"
    assert engine.status("2026-11-18")["outcome"] == "MISS"
    assert engine.status("2026-11-19")["goal"]["principal_wei"] == "20"


def test_settle_rejects_open_day_unfunded_round_and_mismatch(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    with pytest.raises(DomainError) as raised:
        engine.settle(local_date="2026-11-18", request_id="open")
    assert raised.value.code == "DAY_NOT_CLOSED"

    clock.set(at(2026, 11, 19, 0, 1))
    with pytest.raises(DomainError) as raised:
        engine.settle(local_date="2026-11-18", request_id="unfunded")
    assert raised.value.code == "NO_FUNDED_ROUND"

    quote = engine.place_stake(local_date="2026-11-19", request_id="quote")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=5,
        tx_hash="0xshort",
        state="CONFIRMED",
        at=at(2026, 11, 19, 12),
    )
    engine.place_stake(
        local_date="2026-11-19", request_id="observe", tx_hash="0xshort"
    )
    clock.set(at(2026, 11, 20, 0, 1))
    with pytest.raises(DomainError) as raised:
        engine.settle(local_date="2026-11-19", request_id="mismatch")
    assert raised.value.code == "FUNDING_MISMATCH"


def test_claim_retry_preserves_outstanding_entitlement_and_wrong_payee_fails(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 100)
    engine.settle(local_date="2026-11-18", request_id="settle-1")
    chain.set_mode(claim="failed")

    first = engine.claim(request_id="claim-1")

    assert first["claims"][0]["state"] == "FAILED"
    assert [claim["amount_wei"] for claim in first["outstanding"]] == ["10"]

    chain.set_mode(claim="confirmed")
    retried = engine.claim(request_id="claim-2")

    assert retried["claims"][0]["state"] == "CONFIRMED"
    assert retried["outstanding"] == []


def test_settle_cannot_accept_a_caller_chosen_outcome(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 0)

    with pytest.raises(TypeError):
        engine.settle(local_date="2026-11-18", request_id="x", outcome="HIT")  # type: ignore[call-arg]

    settled = engine.settle(local_date="2026-11-18", request_id="settle-1")
    assert settled["outcome"] == "MISS"


def test_settle_replay_returns_the_recorded_result(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 100)

    first = engine.settle(local_date="2026-11-18", request_id="settle-1")
    replay = engine.settle(local_date="2026-11-18", request_id="settle-1")

    assert replay == first
    assert engine.status("2026-11-18")["settlement"]["attempts"] == 1
