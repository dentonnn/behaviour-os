from __future__ import annotations

import threading

from behaviour_os.anvil_chain import AnvilChainPort
from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
)


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def _claim_ready(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        receipt_timeout=0.2,
        replacement_after=0.0,
    )
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    fund_round(port, url, 2, 100)
    settle_round(port, 2, "HIT")
    assert claimable(port) == 200
    return url, abi, port


def _mine_at_last_lookup(port, url, state):
    def mine_then_report_not_in_flight(tx_hash):
        if not state["mined"]:
            state["mined"] = True
            rpc_call(url, "evm_mine", [])
        return False

    port._transaction_in_flight = mine_then_report_not_in_flight


def test_original_mined_before_replacement_is_reconciled_not_retryable_failed(chain_env):
    url, _abi, port = _claim_ready(chain_env)
    operation_key = "claim-decision-window-replacement"
    _set_automine(url, False)
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        assert first["tx_hash"]
        original_hash = first["tx_hash"]

        state = {"mined": False}
        _mine_at_last_lookup(port, url, state)
        recovered = port.action_status(operation_key)
    finally:
        _set_automine(url, True)

    assert state["mined"] is True
    assert recovered["state"] != "FAILED", recovered
    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["tx_hash"].lower() == original_hash.lower()
    assert claimable(port) == 100, "one 100-wei claim withdrew twice"


def test_original_mined_before_identical_rebroadcast_is_reconciled(chain_env):
    url, _abi, port = _claim_ready(chain_env)
    operation_key = "claim-decision-window-rebroadcast"
    _set_automine(url, False)
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        original_hash = first["tx_hash"]

        signed_but_unregistered = dict(port._actions[operation_key])
        signed_but_unregistered["state"] = "SUBMITTED"
        port._remember(signed_but_unregistered)

        state = {"mined": False}
        _mine_at_last_lookup(port, url, state)
        recovered = port.action_status(operation_key)
    finally:
        _set_automine(url, True)

    assert state["mined"] is True
    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["tx_hash"].lower() == original_hash.lower()
    assert claimable(port) == 100


def test_concurrent_decision_window_touches_finalize_only_once(chain_env):
    url, _abi, port = _claim_ready(chain_env)
    operation_key = "claim-decision-window-concurrent"
    _set_automine(url, False)
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        original_hash = first["tx_hash"]

        state = {"mined": False}
        state_lock = threading.Lock()

        def mine_once_then_report_not_in_flight(tx_hash):
            with state_lock:
                if not state["mined"]:
                    state["mined"] = True
                    rpc_call(url, "evm_mine", [])
            return False

        port._transaction_in_flight = mine_once_then_report_not_in_flight

        original_call = port.rpc.call
        broadcasts = {"count": 0}
        count_lock = threading.Lock()

        def counting_call(method, params=None):
            result = original_call(method, params)
            if method == "eth_sendRawTransaction":
                with count_lock:
                    broadcasts["count"] += 1
            return result

        port.rpc.call = counting_call

        results: list[dict] = []
        errors: list[BaseException] = []
        barrier = threading.Barrier(2)

        def worker() -> None:
            try:
                barrier.wait(10)
                results.append(port.action_status(operation_key))
            except BaseException as exc:  # noqa: BLE001 - surfaced after join
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        assert errors == []
        assert all(not thread.is_alive() for thread in threads)
    finally:
        _set_automine(url, True)

    assert [result["state"] for result in results] == ["CONFIRMED", "CONFIRMED"]
    assert {result["tx_hash"].lower() for result in results} == {original_hash.lower()}
    assert broadcasts["count"] == 0, "recovery broadcast while the original was mined"
    assert claimable(port) == 100


def test_non_sharing_decision_reference_still_double_withdraws(chain_env):
    """The split reference: without the in-region re-read, a retry double-sends."""

    class StaleDecisionPort(AnvilChainPort):
        def _refresh_decision_inputs(self, action):
            stored = action.get("nonce")
            stale = int(stored) if stored is not None else None
            return None, stale, stale

        def _reconcile_send_failure(self, action, exc):
            return self._remember(self._send_failure(action, exc))

        def _send_failure(self, result, exc):
            updated = super()._send_failure(result, exc)
            if updated.get("reason") == "NONCE_CONSUMED":
                updated.update({"state": "FAILED", "reason": "NONCE_CONSUMED"})
            return updated

    url, abi, bytecode = chain_env
    port = deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        receipt_timeout=0.2,
        replacement_after=0.0,
        port_class=StaleDecisionPort,
    )
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    fund_round(port, url, 2, 100)
    settle_round(port, 2, "HIT")
    assert claimable(port) == 200
    operation_key = "claim-stale-decision-reference"

    _set_automine(url, False)
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        state = {"mined": False}
        _mine_at_last_lookup(port, url, state)
        stale = port.action_status(operation_key)
        assert state["mined"] is True
        assert stale["state"] == "FAILED", stale
    finally:
        _set_automine(url, True)

    retried = port.claim(operation_key, "claim:1:refund", PAYEE)
    assert retried["state"] == "CONFIRMED", retried
    assert claimable(port) == 0, "the split reference failed to reproduce the double send"
