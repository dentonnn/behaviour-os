from __future__ import annotations

from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    CLAIMER,
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
    wait_receipt,
)


def _nonce(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getTransactionCount", [address, "latest"]), 16)


def test_reorg_recovery_recognises_the_remined_identical_transaction(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.5)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    fund_round(port, url, 2, 100)
    settle_round(port, 2, "HIT")
    assert claimable(port) == 200
    operation_key = "claim-remined-original"

    snapshot = rpc_call(url, "evm_snapshot", [])
    first = port.claim(operation_key, "claim:1:refund", PAYEE)
    assert first["state"] == "CONFIRMED", first
    assert claimable(port) == 100
    old_hash = first["block_hash"]
    old_timestamp = int(
        rpc_call(url, "eth_getBlockByNumber", [hex(first["block_number"]), False])[
            "timestamp"
        ],
        16,
    )

    assert rpc_call(url, "evm_revert", [snapshot]) is True
    assert claimable(port) == 200
    rpc_call(url, "evm_setNextBlockTimestamp", [old_timestamp + 100])

    # Re-mine the identical signed transaction (same hash) into a different block.
    submission = port._prepare_and_send(
        port._claimer_key,
        port.vault,
        0,
        first["data"],
        gas=int(first["gas"]),
        nonce=int(first["nonce"]),
        gas_price=int(first["gas_price"]),
    )
    assert submission["tx_hash"].lower() == first["tx_hash"].lower()
    remined = wait_receipt(url, first["tx_hash"])
    assert remined["blockHash"].lower() != old_hash.lower()
    assert claimable(port) == 100

    recovered = port.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["tx_hash"].lower() == first["tx_hash"].lower()
    assert int(recovered["nonce"]) == int(first["nonce"])
    assert claimable(port) == 100
    assert _nonce(url, CLAIMER) == int(first["nonce"]) + 1
