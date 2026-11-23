from __future__ import annotations

from behaviour_os.anvil_chain import AnvilRpcError
from tests.repair_06_support import (
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    reconnect,
    settle_round,
)


def test_hashless_settlement_reconciles_from_events_when_access_returns(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settled = settle_round(port, 1, "HIT")
    assert settled["state"] == "CONFIRMED"
    operation_key = "settle-hashless-rpc-outage"
    # A fresh port carries no local action for the settled round, so this
    # exercises clause 8 (event reconstruction), not the write-once replay of
    # an already-confirmed record.
    recovery = reconnect(port, url, abi, confirmations=1, receipt_timeout=0.2)

    original_find_event = recovery._find_event

    def unavailable(*_args, **_kwargs):
        raise AnvilRpcError("simulated event-fetch outage")

    recovery._find_event = unavailable
    try:
        first = recovery.settle(operation_key, 1, "HIT")
        assert first["state"] == "UNCERTAIN", first
        assert first["reason"] == "RPC_UNAVAILABLE"
        assert not first.get("tx_hash")

        still_down = recovery.action_status(operation_key)
        assert still_down["state"] == "UNCERTAIN", still_down
        assert still_down.get("reason") == "RPC_UNAVAILABLE"
    finally:
        recovery._find_event = original_find_event

    recovered = recovery.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["reason"] == "RECONCILED_EXISTING"
    assert recovered.get("tx_hash")


def test_hashless_reward_reconciles_from_events_when_access_returns(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "MISS")
    external = reconnect(port, url, abi, confirmations=1, receipt_timeout=0.2)
    allocated = external.allocate_reward("external-reward", 1, 40)
    assert allocated["state"] == "CONFIRMED"
    operation_key = "reward-hashless-rpc-outage"

    original_find_event = port._find_event

    def unavailable(*_args, **_kwargs):
        raise AnvilRpcError("simulated event-fetch outage")

    port._find_event = unavailable
    try:
        first = port.allocate_reward(operation_key, 1, 40)
        assert first["state"] == "UNCERTAIN", first
        assert first["reason"] == "RPC_UNAVAILABLE"
        assert not first.get("tx_hash")
    finally:
        port._find_event = original_find_event

    recovered = port.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["reason"] == "RECONCILED_EXISTING"
    assert recovered.get("tx_hash")
    assert claimable(port) == 40


def test_hashless_claim_without_submission_evidence_becomes_retryable(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    operation_key = "claim-hashless-before-broadcast"

    original_call = port.rpc.call

    def failing_nonce_query(method, params=None):
        if method == "eth_getTransactionCount":
            raise AnvilRpcError("simulated pre-broadcast nonce outage")
        return original_call(method, params)

    port.rpc.call = failing_nonce_query
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        assert not first.get("tx_hash")
    finally:
        port.rpc.call = original_call

    recovered = port.action_status(operation_key)

    assert recovered["state"] == "FAILED", recovered
    assert recovered["reason"] == "NO_SUBMISSION_EVIDENCE"

    retried = port.claim(operation_key, "claim:1:refund", PAYEE)
    assert retried["state"] == "CONFIRMED", retried
    assert claimable(port) == 0
