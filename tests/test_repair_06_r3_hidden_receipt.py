from __future__ import annotations

from tests.repair_06_support import (
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
)


def test_hidden_receipt_keeps_claim_uncertain_until_the_original_is_recognised(
    chain_env,
):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    fund_round(port, url, 2, 100)
    settle_round(port, 2, "HIT")
    assert claimable(port) == 200
    operation_key = "claim-hidden-receipt"

    original_call = port.rpc.call
    hidden = {"receipts": True, "logs": True, "broadcasts": 0}

    def unavailable_evidence(method, params=None):
        if method == "eth_sendRawTransaction":
            result = original_call(method, params)
            hidden["broadcasts"] += 1
            return result
        if method == "eth_getTransactionReceipt" and hidden["receipts"]:
            return None
        if method == "eth_getLogs" and hidden["logs"]:
            return []
        return original_call(method, params)

    port.rpc.call = unavailable_evidence
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        assert first["reason"] == "NO_RECEIPT"
        assert first["tx_hash"]
        assert claimable(port) == 100

        # Touching the action while the nonce is consumed but the evidence is
        # still hidden must never degrade it to a retryable FAILED state.
        touched = port.action_status(operation_key)
        assert touched["state"] != "FAILED", touched
        assert touched["tx_hash"].lower() == first["tx_hash"].lower()
        assert claimable(port) == 100
    finally:
        hidden["receipts"] = False
        hidden["logs"] = False

    recovered = port.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["tx_hash"].lower() == first["tx_hash"].lower()
    assert hidden["broadcasts"] == 1
    assert claimable(port) == 100
