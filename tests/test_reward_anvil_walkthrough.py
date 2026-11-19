from __future__ import annotations

import threading
import time

import pytest

from behaviour_os.anvil_chain import (
    ANVIL_ACCOUNTS,
    deploy_vault,
    load_vault_artifact,
)
from tests.anvil_support import PROJECT_ROOT, anvil_node, foundry_tool, rpc_call
from tests.support import FakeCorosPort, MutableClock, at, make_engine

DAY = 1


def _date(index: int) -> str:
    return f"2030-01-{index + 1:02d}"


@pytest.fixture
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


@pytest.fixture
def engine_and_port(chain_env, tmp_path):
    url, abi, bytecode = chain_env
    depositor, depositor_key = ANVIL_ACCOUNTS[0]
    _, settler_key = ANVIL_ACCOUNTS[1]
    _, deployer_key = ANVIL_ACCOUNTS[3]
    port = deploy_vault(
        url,
        depositor=depositor,
        payee=depositor,
        settler_key=settler_key,
        depositor_key=depositor_key,
        deployer_key=deployer_key,
        abi=abi,
        bytecode=bytecode,
        state_path=tmp_path / "chain-state.json",
        confirmations=1,
    )
    clock = MutableClock(at(2030, 1, DAY, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    return url, engine, port, clock


def _set_chain_time(url: str, day: int, hour: int) -> None:
    instant = at(2030, 1, day, hour, 0)
    rpc_call(url, "evm_setNextBlockTimestamp", [int(instant.timestamp())])


def _await_receipt(url: str, tx_hash: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        receipt = rpc_call(url, "eth_getTransactionReceipt", [tx_hash])
        if receipt is not None:
            assert int(receipt["status"], 16) == 1, (
                f"transaction {tx_hash} was mined but reverted"
            )
            return receipt
        time.sleep(0.02)
    pytest.fail(f"transaction {tx_hash} was not mined within {timeout:.1f}s")


def _open_day(engine, port, url, clock, day: int, steps: int | None):
    clock.set(at(2030, 1, day, 10, 0))
    quote = engine.place_stake(local_date=_date(day - 1), request_id=f"quote-{day}")
    _set_chain_time(url, day, 12)
    tx_hash = port.send_deposit(
        quote["round"]["nonce"], int(quote["quote_wei"])
    )
    _await_receipt(url, tx_hash)
    confirmed = engine.place_stake(
        local_date=_date(day - 1),
        request_id=f"confirm-{day}",
        tx_hash=tx_hash,
    )
    assert confirmed["coverage"]["state"] == "FUNDED"
    if steps is not None:
        engine.check_in(
            local_date=_date(day - 1), steps=steps, request_id=f"checkin-{day}"
        )
    return quote, tx_hash


def _close_day(engine, clock, day: int):
    clock.set(at(2030, 1, day + 1, 0, 1))
    engine.status(_date(day - 1))
    return engine.settle(local_date=_date(day - 1), request_id=f"settle-{day}")


def _balance(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getBalance", [address, "latest"]), 16)


def test_seven_day_reward_allocates_half_pot_and_claims_to_the_fixed_wallet(
    engine_and_port,
):
    url, engine, port, clock = engine_and_port
    payee = port.identity()["payee"]
    assert payee.lower() == ANVIL_ACCOUNTS[0][0].lower()

    first_quote, _ = _open_day(engine, port, url, clock, 1, steps=0)
    assert first_quote["quote_wei"] == "10"
    _close_day(engine, clock, 1)
    assert port.accounting()["unallocated_pot_wei"] == "10"

    for day in range(2, 9):
        _open_day(engine, port, url, clock, day, steps=100)
        _close_day(engine, clock, day)

    status = engine.status(_date(7))
    assert status["evaluation"]["streak_after"] == 7
    allocation = status["reward"]["allocation"]
    assert allocation["allocation_id"] == "reward:first-7-day"
    assert allocation["rule_version"] == "reward-rule-v1"
    assert allocation["pot_at_allocation_wei"] == "10"
    assert allocation["amount_wei"] == "5"

    bystander = ANVIL_ACCOUNTS[3][0]
    bystander_before = _balance(url, bystander)
    payee_before = _balance(url, payee)

    processed = engine.process_pending_effects()
    assert any(item["kind"] == "REWARD" for item in processed)

    status = engine.status(_date(7))
    allocation = status["reward"]["allocation"]
    assert allocation["state"] == "CONFIRMED"
    assert allocation["claim_id"] == "claim:reward:1:5"
    reward_claims = [
        claim for claim in status["claims"] if claim["kind"] == "REWARD"
    ]
    refund_claims = [
        claim for claim in status["claims"] if claim["kind"] == "REFUND"
    ]
    assert [claim["amount_wei"] for claim in reward_claims] == ["5"]
    assert [claim["state"] for claim in reward_claims] == ["CONFIRMED"]
    assert all(
        claim["claim_id"] != allocation["claim_id"] for claim in refund_claims
    )
    accounting = port.accounting()
    assert accounting["unallocated_pot_wei"] == "5"
    assert accounting["outstanding_claims_wei"] == "0"
    assert accounting["open_principal_wei"] == "0"
    assert accounting["surplus_wei"] == "0"
    assert accounting["balance_wei"] == "5"

    assert _balance(url, payee) - payee_before == 85
    assert _balance(url, bystander) == bystander_before
    claimed = engine.claim(request_id="claim-reward")
    assert claimed["outstanding"] == []
    assert _balance(url, payee) - payee_before == 85
    assert port.accounting()["outstanding_claims_wei"] == "0"
    assert port.accounting()["unallocated_pot_wei"] == "5"
    assert port.accounting()["balance_wei"] == "5"
    assert port.accounting()["surplus_wei"] == "0"

    engine.process_pending_effects()
    engine.recover()
    assert port.accounting()["unallocated_pot_wei"] == "5"
    assert port.accounting()["outstanding_claims_wei"] == "0"
    assert port.accounting()["balance_wei"] == "5"


def test_walkthrough_awaits_the_deposit_receipt_before_asserting_funding(
    engine_and_port,
):
    url, engine, port, clock = engine_and_port
    rpc_call(url, "evm_setAutomine", [False])

    def mine_after_delay() -> None:
        time.sleep(0.2)
        rpc_call(url, "evm_mine", [])

    miner = threading.Thread(target=mine_after_delay)
    miner.start()
    try:
        _open_day(engine, port, url, clock, 1, steps=0)
    finally:
        rpc_call(url, "evm_setAutomine", [True])
        miner.join(timeout=10)
    assert not miner.is_alive(), "delayed miner did not finish within 10s"
