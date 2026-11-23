from __future__ import annotations

import json
from pathlib import Path

import pytest

from behaviour_os.anvil_chain import AnvilChainPort
from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    CLAIMER,
    PAYEE,
    SETTLER_KEY,
    ProcessDeath,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
)


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def _nonce(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getTransactionCount", [address, "latest"]), 16)


def _saved_action(state_path: Path, operation_key: str):
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    return payload.get("actions", {}).get(operation_key)


def _claim_ready(chain_env, tmp_path, *, replacement_after: float = 30.0):
    url, abi, bytecode = chain_env
    state_path = tmp_path / "chain-state.json"
    port = deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        state_path=state_path,
        receipt_timeout=0.2,
        replacement_after=replacement_after,
    )
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    return url, abi, port, state_path


def _restart(url, abi, port, state_path, **kwargs) -> AnvilChainPort:
    return AnvilChainPort(
        rpc_url=url,
        vault=port.vault,
        depositor_key=port._depositor_key,
        settler_key=SETTLER_KEY,
        payee=PAYEE,
        abi=abi,
        state_path=state_path,
        **kwargs,
    )


def test_crash_before_broadcast_leaves_durable_evidence_and_recovers(chain_env, tmp_path):
    url, abi, port, state_path = _claim_ready(
        chain_env, tmp_path, replacement_after=0.0
    )
    operation_key = "claim-before-broadcast"
    before = _nonce(url, CLAIMER)
    original_call = port.rpc.call

    def dying_call(method, params=None):
        if method == "eth_sendRawTransaction":
            raise ProcessDeath("crash before broadcast")
        return original_call(method, params)

    port.rpc.call = dying_call
    with pytest.raises(ProcessDeath):
        port.claim(operation_key, "claim:1:refund", PAYEE)

    saved = _saved_action(state_path, operation_key)
    assert saved is not None, "the signed submission evidence was never persisted"
    assert saved["state"] in ("SUBMITTED", "PENDING")
    assert saved["tx_hash"]
    assert saved["nonce"] == before

    restarted = _restart(
        url,
        abi,
        port,
        state_path,
        confirmations=1,
        receipt_timeout=1.0,
        replacement_after=0.0,
    )
    recovered = restarted.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED"
    assert recovered["tx_hash"].lower() == saved["tx_hash"].lower()
    assert recovered["nonce"] == saved["nonce"]
    assert claimable(restarted) == 0
    assert _nonce(url, CLAIMER) == before + 1


def test_crash_after_broadcast_before_registration_recovers_the_same_tx(
    chain_env, tmp_path
):
    url, abi, port, state_path = _claim_ready(chain_env, tmp_path)
    operation_key = "claim-after-broadcast"
    before = _nonce(url, CLAIMER)
    original_remember = port._remember

    def dying_remember(result):
        if result.get("operation_key") == operation_key and result.get(
            "state"
        ) == "PENDING":
            raise ProcessDeath("crash after broadcast before registration")
        return original_remember(result)

    _set_automine(url, False)
    try:
        port._remember = dying_remember
        with pytest.raises(ProcessDeath):
            port.claim(operation_key, "claim:1:refund", PAYEE)
    finally:
        _set_automine(url, True)

    saved = _saved_action(state_path, operation_key)
    assert saved is not None, "the submission evidence was lost at the broadcast boundary"
    assert saved["state"] == "SUBMITTED"
    assert saved["tx_hash"]
    assert saved["nonce"] == before

    rpc_call(url, "evm_mine", [])
    restarted = _restart(
        url,
        abi,
        port,
        state_path,
        confirmations=1,
        receipt_timeout=1.0,
    )
    recovered = restarted.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED"
    assert recovered["tx_hash"].lower() == saved["tx_hash"].lower()
    assert recovered["nonce"] == before
    assert claimable(restarted) == 0
    assert _nonce(url, CLAIMER) == before + 1


def test_crash_after_registration_before_receipt_recovers_the_same_tx(
    chain_env, tmp_path
):
    url, abi, port, state_path = _claim_ready(chain_env, tmp_path)
    operation_key = "claim-before-receipt"
    before = _nonce(url, CLAIMER)

    def dying_wait(*args, **kwargs):
        raise ProcessDeath("crash after registration before receipt")

    _set_automine(url, False)
    try:
        port._wait_receipt = dying_wait
        with pytest.raises(ProcessDeath):
            port.claim(operation_key, "claim:1:refund", PAYEE)
    finally:
        _set_automine(url, True)

    saved = _saved_action(state_path, operation_key)
    assert saved is not None
    assert saved["state"] == "PENDING"
    assert saved["tx_hash"]
    assert saved["nonce"] == before

    rpc_call(url, "evm_mine", [])
    restarted = _restart(
        url,
        abi,
        port,
        state_path,
        confirmations=1,
        receipt_timeout=1.0,
    )
    recovered = restarted.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED"
    assert recovered["tx_hash"].lower() == saved["tx_hash"].lower()
    assert recovered["nonce"] == before
    assert claimable(restarted) == 0
    assert _nonce(url, CLAIMER) == before + 1
