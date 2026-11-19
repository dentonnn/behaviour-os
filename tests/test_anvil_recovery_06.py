from __future__ import annotations

import json
import time

import pytest
from eth_account import Account

from behaviour_os.anvil_chain import (
    ANVIL_ACCOUNTS,
    AnvilChainPort,
    AnvilRpcError,
    deploy_vault,
    load_vault_artifact,
)
from tests.anvil_support import PROJECT_ROOT, anvil_node, foundry_tool, rpc_call
from tests.repair_06_support import wait_receipt
from tests.support import FakeCorosPort, MutableClock, at, make_engine

DAY1 = "2030-01-01"
DAY2 = "2030-01-02"


@pytest.fixture
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


def _deploy(
    url,
    abi,
    bytecode,
    *,
    confirmations: int = 1,
    settler_key: str | None = None,
    state_path=None,
    receipt_timeout: float = 2.0,
    confirmation_timeout: float = 2.0,
    replacement_after: float = 30.0,
) -> AnvilChainPort:
    depositor, depositor_key = ANVIL_ACCOUNTS[0]
    _, default_settler_key = ANVIL_ACCOUNTS[1]
    _, deployer_key = ANVIL_ACCOUNTS[3]
    return deploy_vault(
        url,
        depositor=depositor,
        payee=depositor,
        settler_key=settler_key or default_settler_key,
        depositor_key=depositor_key,
        deployer_key=deployer_key,
        abi=abi,
        bytecode=bytecode,
        state_path=state_path,
        confirmations=confirmations,
        receipt_timeout=receipt_timeout,
        confirmation_timeout=confirmation_timeout,
        replacement_after=replacement_after,
    )


def _restart_port(url, port: AnvilChainPort, settler_key: str, state_path, abi, **kwargs):
    return AnvilChainPort(
        rpc_url=url,
        vault=port.vault,
        depositor_key=ANVIL_ACCOUNTS[0][1],
        settler_key=settler_key,
        payee=ANVIL_ACCOUNTS[0][0],
        abi=abi,
        state_path=state_path,
        **kwargs,
    )


def _fund(engine, port, day: str) -> None:
    quote = engine.place_stake(local_date=day, request_id=f"quote-{day}")
    tx_hash = port.send_deposit(quote["round"]["nonce"], int(quote["quote_wei"]))
    deadline = time.time() + 5
    while (
        port.rpc.call("eth_getTransactionReceipt", [tx_hash]) is None
        and time.time() < deadline
    ):
        time.sleep(0.02)
    if getattr(port, "confirmations", 1) > 1:
        port.rpc.call("evm_mine", [])
    confirmed = engine.place_stake(
        local_date=day, request_id=f"confirm-{day}", tx_hash=tx_hash
    )
    assert confirmed["coverage"]["state"] == "FUNDED"


def _close_day(engine, port, clock, day: str, steps: int) -> None:
    _fund(engine, port, day)
    engine.check_in(local_date=day, steps=steps, request_id=f"ci-{day}")
    clock.set(at(2030, 1, 2, 0, 1))
    engine.status(day)


def _nonce(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getTransactionCount", [address, "latest"]), 16)


def _settler_nonce(url: str) -> int:
    return _nonce(url, ANVIL_ACCOUNTS[1][0])


def _round_nonce(engine, day: str) -> int:
    with engine.repo.transaction() as conn:
        row = conn.execute(
            "SELECT round_nonce FROM rounds WHERE local_date = ?", (day,)
        ).fetchone()
    return int(row["round_nonce"])


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def test_two_canonical_confirmations_events_and_exact_accounting(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    settler_key = ANVIL_ACCOUNTS[1][1]
    port = _deploy(
        url,
        abi,
        bytecode,
        confirmations=2,
        receipt_timeout=0.3,
        confirmation_timeout=0.3,
    )
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, port, clock, DAY1, 100)

    pending = engine.settle(local_date=DAY1, request_id="settle-1")

    assert pending["settlement"]["state"] in ("PENDING", "UNCERTAIN")
    assert pending["settlement"]["reason"] == "AWAITING_CONFIRMATIONS"
    assert pending["settlement"]["confirmations"] == 1
    assert pending["settlement"]["tx_hash"]
    assert pending["settlement"]["block_hash"]
    assert pending["settlement"]["nonce"] is not None
    assert pending["claims"] == []

    rpc_call(url, "evm_mine", [])
    engine.process_pending_effects()

    resumed = engine.status(DAY1)
    settlement = resumed["settlement"]
    assert settlement["state"] == "CONFIRMED"
    assert settlement["recovery_state"] == "CONFIRMED"
    assert settlement["confirmations"] == 2
    assert settlement["receipt"]["blockHash"] == settlement["block_hash"]
    assert (
        settlement["receipt"]["transactionHash"].lower()
        == settlement["tx_hash"].lower()
    )
    assert settlement["attempts"] >= 1
    assert [claim["amount_wei"] for claim in resumed["claims"]] == ["10"]
    assert [claim["state"] for claim in resumed["claims"]] == ["PENDING"]

    rpc_call(url, "evm_mine", [])
    engine.process_pending_effects()

    resumed = engine.status(DAY1)
    assert [claim["state"] for claim in resumed["claims"]] == ["CONFIRMED"]

    accounting = port.accounting()
    assert accounting["open_principal_wei"] == "0"
    assert accounting["unallocated_pot_wei"] == "0"
    assert accounting["outstanding_claims_wei"] == "0"
    assert accounting["balance_wei"] == "0"
    assert accounting["surplus_wei"] == "0"
    assert accounting["backed_wei"] == "0"

    rendered = json.dumps(engine.status(DAY1), sort_keys=True).lower()
    rendered += json.dumps(engine.history(DAY1, DAY1), sort_keys=True).lower()
    assert "private_key" not in rendered
    assert settler_key.removeprefix("0x").lower() not in rendered


def test_post_broadcast_timeout_is_uncertain_and_restart_resumes_the_same_tx(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    settler_key = ANVIL_ACCOUNTS[1][1]
    state_path = tmp_path / "chain-state.json"
    port = _deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        state_path=state_path,
        receipt_timeout=0.2,
    )
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, port, clock, DAY1, 100)
    nonce_before = _settler_nonce(url)

    _set_automine(url, False)
    try:
        uncertain = engine.settle(local_date=DAY1, request_id="settle-1")
    finally:
        _set_automine(url, True)
    tx_hash = uncertain["settlement"]["tx_hash"]
    sender_nonce = uncertain["settlement"]["nonce"]
    assert uncertain["settlement"]["state"] == "UNCERTAIN"
    assert uncertain["settlement"]["reason"] in ("NO_RECEIPT", "RPC_UNAVAILABLE")
    assert tx_hash
    assert uncertain["claims"] == []

    restarted_port = _restart_port(
        url,
        port,
        settler_key,
        state_path,
        abi,
        confirmations=1,
        receipt_timeout=2.0,
    )
    restarted = make_engine(tmp_path, clock, chain=restarted_port, coros=FakeCorosPort())
    rpc_call(url, "evm_mine", [])
    restarted.recover()

    status = restarted.status(DAY1)
    assert status["settlement"]["state"] == "CONFIRMED"
    assert status["settlement"]["tx_hash"].lower() == tx_hash.lower()
    assert status["settlement"]["nonce"] == sender_nonce
    assert len(status["claims"]) == 1
    assert _settler_nonce(url) == nonce_before + 1


def test_dropped_transaction_is_replaced_with_the_same_intent_and_nonce(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    settler_key = ANVIL_ACCOUNTS[1][1]
    state_path = tmp_path / "chain-state.json"
    port = _deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        state_path=state_path,
        receipt_timeout=0.15,
        replacement_after=0.1,
    )
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, port, clock, DAY1, 0)
    nonce_before = _settler_nonce(url)

    _set_automine(url, False)
    try:
        first = engine.settle(local_date=DAY1, request_id="settle-1")
        first_tx = first["settlement"]["tx_hash"]
        first_nonce = first["settlement"]["nonce"]
        assert first["settlement"]["state"] == "UNCERTAIN"
        rpc_call(url, "anvil_dropTransaction", [first_tx])
        time.sleep(0.2)
        replaced = engine.settle(local_date=DAY1, request_id="settle-2")
    finally:
        _set_automine(url, True)

    replacement = replaced["settlement"]
    assert replacement["state"] == "UNCERTAIN"
    assert replacement["tx_hash"] != first_tx
    assert replacement["nonce"] == first_nonce
    assert replacement["round_nonce"] == first["settlement"]["round_nonce"]
    assert replacement["outcome"] == first["settlement"]["outcome"]

    rpc_call(url, "evm_mine", [])
    engine.recover()

    status = engine.status(DAY1)
    assert status["settlement"]["state"] == "CONFIRMED"
    assert len(status["claims"]) == 0
    assert port.pot_wei() == "10"
    assert _settler_nonce(url) == nonce_before + 1
    accounting = port.accounting()
    assert accounting["unallocated_pot_wei"] == "10"
    assert accounting["outstanding_claims_wei"] == "0"
    assert accounting["backed_wei"] == "10"


def test_gas_unfunded_settlement_stays_failed_without_changing_behaviour(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    unfunded = Account.create()
    port = _deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        settler_key=unfunded.key.to_0x_hex(),
    )
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, port, clock, DAY1, 100)

    settled = engine.settle(local_date=DAY1, request_id="settle-1")

    assert settled["settlement"]["state"] == "FAILED"
    assert settled["settlement"]["reason"] == "GAS_UNFUNDED"
    assert settled["settlement"]["recovery_state"] == "RETRYABLE"
    assert "fund" in settled["next_action"].lower()
    status = engine.status(DAY1)
    assert status["outcome"] == "HIT"
    assert status["evaluation"]["streak_after"] == 1
    assert status["claims"] == []
    assert engine.status(DAY2)["goal"]["principal_wei"] == "10"


def test_onchain_outcome_mismatch_stops_automated_reconciliation(chain_env, tmp_path):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode, confirmations=1)
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, port, clock, DAY1, 0)
    round_nonce = _round_nonce(engine, DAY1)
    external = port.settle("external-settlement", round_nonce, "HIT")
    assert external["state"] == "CONFIRMED"

    settled = engine.settle(local_date=DAY1, request_id="settle-1")

    assert settled["settlement"]["state"] == "MISMATCH"
    assert settled["settlement"]["reason"] == "ONCHAIN_OUTCOME_MISMATCH"
    assert settled["settlement"]["chain_outcome"] == "HIT"
    assert "operator" in settled["next_action"].lower()
    assert engine.status(DAY1)["outcome"] == "MISS"
    attempts = engine.status(DAY1)["settlement"]["attempts"]
    engine.process_pending_effects()
    assert engine.status(DAY1)["settlement"]["state"] == "MISMATCH"
    assert engine.status(DAY1)["settlement"]["attempts"] == attempts


def test_local_reorg_rolls_back_projection_and_reconciles_the_same_intent(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode, confirmations=1)
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, port, clock, DAY1, 100)

    snapshot = rpc_call(url, "evm_snapshot", [])
    first = engine.settle(local_date=DAY1, request_id="settle-1")
    assert first["settlement"]["state"] == "CONFIRMED"
    original = dict(port._actions[first["operation_key"]])
    old_hash = first["settlement"]["block_hash"]
    old_number = first["settlement"]["block_number"]
    old_timestamp = int(
        rpc_call(url, "eth_getBlockByNumber", [hex(old_number), False])["timestamp"],
        16,
    )

    assert rpc_call(url, "evm_revert", [snapshot]) is True
    rpc_call(url, "evm_setNextBlockTimestamp", [old_timestamp + 100])

    # A reorged-out confirmation waits for the same transaction; recovery
    # restores CONFIRMED with the new block identity when it re-mines.
    submission = port._prepare_and_send(
        port._settler_key,
        port.vault,
        0,
        original["data"],
        gas=int(original["gas"]),
        nonce=int(original["nonce"]),
        gas_price=int(original["gas_price"]),
    )
    assert submission["tx_hash"].lower() == original["tx_hash"].lower()
    wait_receipt(url, original["tx_hash"])
    engine.recover()

    status = engine.status(DAY1)
    assert status["settlement"]["state"] == "CONFIRMED"
    assert status["settlement"]["block_hash"] != old_hash
    assert status["outcome"] == "HIT"
    assert status["evaluation"]["streak_after"] == 1
    assert len(status["claims"]) == 1
    accounting = port.accounting()
    assert accounting["open_principal_wei"] == "0"
    assert accounting["unallocated_pot_wei"] == "0"
    assert accounting["outstanding_claims_wei"] == "0"
    assert accounting["backed_wei"] == "0"
    assert accounting["balance_wei"] == "0"


def test_simulated_rpc_failure_after_broadcast_is_uncertain_then_reconciled(
    chain_env, tmp_path, monkeypatch
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, port, clock, DAY1, 100)

    original_call = port.rpc.call
    failing = {"value": True}

    def flaky_call(method, params=None):
        if failing["value"] and method == "eth_getTransactionReceipt":
            raise AnvilRpcError("simulated receipt RPC outage")
        return original_call(method, params)

    monkeypatch.setattr(port.rpc, "call", flaky_call)
    uncertain = engine.settle(local_date=DAY1, request_id="settle-1")

    assert uncertain["settlement"]["state"] == "UNCERTAIN"
    assert uncertain["settlement"]["reason"] == "RPC_UNAVAILABLE"
    assert uncertain["settlement"]["tx_hash"]
    assert uncertain["claims"] == []
    assert engine.status(DAY1)["outcome"] == "HIT"

    failing["value"] = False
    engine.recover()

    status = engine.status(DAY1)
    assert status["settlement"]["state"] == "CONFIRMED"
    assert len(status["claims"]) == 1
    assert status["evaluation"]["streak_after"] == 1
