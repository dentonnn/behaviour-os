from __future__ import annotations

from behaviour_os.anvil_chain import AnvilRpcError
from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    CLAIMER,
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
)


def _nonce(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getTransactionCount", [address, "latest"]), 16)


def test_proxy_503_after_successful_claim_is_uncertain_not_retryable_failed(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.5)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    fund_round(port, url, 2, 100)
    settle_round(port, 2, "HIT")
    assert claimable(port) == 200
    before = _nonce(url, CLAIMER)
    operation_key = "claim-ambiguous-send"

    original_call = port.rpc.call
    counts = {"broadcasts": 0}

    def proxy_503(method, params=None):
        if method == "eth_sendRawTransaction":
            # The localhost proxy forwarded the transaction and it was mined,
            # then the proxy answered with an ambiguous transport failure.
            original_call(method, params)
            counts["broadcasts"] += 1
            raise AnvilRpcError(
                "eth_sendRawTransaction failed: HTTP Error 503: Service Unavailable"
            )
        return original_call(method, params)

    port.rpc.call = proxy_503
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        assert first["tx_hash"]
        assert claimable(port) == 100
    finally:
        port.rpc.call = original_call

    retried = port.claim(operation_key, "claim:1:refund", PAYEE)

    assert retried["state"] == "CONFIRMED", retried
    assert retried["tx_hash"].lower() == first["tx_hash"].lower()
    assert counts["broadcasts"] == 1
    assert claimable(port) == 100
    assert _nonce(url, CLAIMER) == before + 1
