from __future__ import annotations

from datetime import datetime

import pytest

from behaviour_os.errors import DomainError
from behaviour_os.ports import FakeChainPort
from behaviour_os.timeutil import UTC
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"


def _setup(tmp_path, clock, chain, target=100, base=10):
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=target, base_stake_wei=base, request_id="setup")
    return engine


def _fund(engine, chain, day: str, steps: int, request_id: str = "stake-1"):
    quote = engine.place_stake(local_date=day, request_id=request_id)
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash="0xdeposit",
        state="CONFIRMED",
        at=at(*[int(part) for part in day.split("-")], 12),
    )
    return engine.place_stake(
        local_date=day, request_id=f"{request_id}-confirm", tx_hash="0xdeposit"
    )


def test_place_stake_quotes_exact_integer_wei_and_unsigned_intent(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = _setup(tmp_path, clock, chain)

    quote = engine.place_stake(local_date="2026-11-18", request_id="quote-1")

    assert quote["ok"] is True
    assert quote["quote_wei"] == "10"
    assert isinstance(quote["quote_wei"], str)
    assert int(quote["quote_wei"]) == 10
    intent = quote["intent"]
    assert intent["signed"] is False
    assert intent["kind"] == "UNSIGNED_DEPOSIT"
    assert intent["value_wei"] == quote["quote_wei"]
    assert intent["round_nonce"] == quote["round"]["nonce"]
    assert intent["to"] == quote["round"]["vault"]
    assert intent["from"] == WALLET
    assert quote["coverage"]["state"] == "UNFUNDED"
    assert quote["coverage"]["principal_wei"] == "0"
    rendered = str(quote).lower()
    for forbidden in ("private_key", "secret", "bearer"):
        assert forbidden not in rendered


def test_place_stake_confirms_only_matching_funded_deposit_and_shows_time(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = _setup(tmp_path, clock, chain)

    funded = _fund(engine, chain, "2026-11-18", 100)

    assert funded["coverage"]["state"] == "FUNDED"
    assert funded["coverage"]["principal_wei"] == "10"
    assert funded["coverage"]["funded_at"].endswith("Z")
    status = engine.status("2026-11-18")
    assert status["coverage"]["state"] == "FUNDED"
    assert status["coverage"]["principal_wei"] == "10"
    assert status["coverage"]["round_nonce"] == funded["round"]["nonce"]
    assert status["coverage"]["chain_id"] == chain.identity()["chain_id"]
    assert status["coverage"]["payee"] == WALLET


@pytest.mark.parametrize("state", ["PENDING", "REJECTED"])
def test_unsigned_pending_or_rejected_deposits_are_never_funded(tmp_path, state):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = _setup(tmp_path, clock, chain)

    quote = engine.place_stake(local_date="2026-11-18", request_id="quote-1")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash="0xtx",
        state=state,
        at=at(2026, 11, 18, 11),
    )

    observed = engine.place_stake(
        local_date="2026-11-18", request_id="observe-1", tx_hash="0xtx"
    )

    assert observed["coverage"]["state"] == state
    assert observed["coverage"]["principal_wei"] == "0"
    assert engine.status("2026-11-18")["coverage"]["state"] == state


def test_wrong_amount_is_explicit_mismatch_with_recorded_void_refund_intent(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = _setup(tmp_path, clock, chain)

    quote = engine.place_stake(local_date="2026-11-18", request_id="quote-1")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=5,
        tx_hash="0xshort",
        state="CONFIRMED",
        at=at(2026, 11, 18, 11),
    )

    observed = engine.place_stake(
        local_date="2026-11-18", request_id="observe-1", tx_hash="0xshort"
    )

    assert observed["coverage"]["state"] == "MISMATCH"
    assert observed["coverage"]["principal_wei"] == "0"
    assert observed["coverage"]["warning"]
    reconciliation = observed["coverage"]["reconciliation"]
    assert reconciliation["reason"] == "FUNDING_MISMATCH"
    assert reconciliation["refund_intent"] == "VOID"
    assert reconciliation["expected_wei"] == "10"
    assert reconciliation["observed_wei"] == "5"
    assert reconciliation["operation_key"].startswith("refund:")
    status = engine.status("2026-11-18")
    assert status["coverage"]["state"] == "MISMATCH"


def test_late_funding_is_labelled_with_actual_time_and_not_admitted(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = _setup(tmp_path, clock, chain)
    quote = engine.place_stake(local_date="2026-11-18", request_id="quote-1")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash="0xlate",
        state="PENDING",
        at=at(2026, 11, 18, 21, 0),
    )
    pending = engine.place_stake(
        local_date="2026-11-18", request_id="pending-1", tx_hash="0xlate"
    )
    assert pending["coverage"]["state"] == "PENDING"
    engine.check_in(local_date="2026-11-18", steps=100, request_id="ci-1")

    funded_at = datetime(2026, 11, 18, 16, 10, tzinfo=UTC)
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash="0xlate",
        state="CONFIRMED",
        at=funded_at,
    )
    clock.set(at(2026, 11, 19, 0, 30))

    status = engine.status("2026-11-18")
    assert status["coverage"]["state"] == "LATE"
    assert status["coverage"]["principal_wei"] == "0"
    assert status["coverage"]["funded_at"] == "2026-11-18T16:10:00.000000Z"
    assert "late" in status["coverage"]["warning"].lower()
    assert status["outcome"] == "HIT"


def test_place_stake_rejects_wrong_day_after_cutoff_and_missing_round(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = _setup(tmp_path, clock, chain)

    with pytest.raises(DomainError) as raised:
        engine.place_stake(local_date="2026-11-17", request_id="r1")
    assert raised.value.code == "NOT_SAME_DAY"

    clock.set(at(2026, 11, 18, 23, 59))
    engine.place_stake(local_date="2026-11-18", request_id="before-cutoff")

    clock.set(at(2026, 11, 19, 0, 0))
    with pytest.raises(DomainError) as raised:
        engine.place_stake(local_date="2026-11-18", request_id="r2")
    assert raised.value.code == "NOT_SAME_DAY"


def test_place_stake_evaluates_preceding_day_before_fixing_multiplier(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 21, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = _setup(tmp_path, clock, chain)
    engine.check_in(local_date="2026-11-18", steps=0, request_id="ci-1")

    clock.set(at(2026, 11, 19, 0, 1))
    quote = engine.place_stake(local_date="2026-11-19", request_id="quote-19")

    assert engine.status("2026-11-18")["outcome"] == "MISS"
    assert quote["quote_wei"] == "20"
    assert quote["round"]["nonce"] != engine.status("2026-11-18")["coverage"]["round_nonce"]
