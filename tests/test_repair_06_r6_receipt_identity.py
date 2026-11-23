"""Repair-06 r6 finding 5: re-mining must leave one coherent receipt identity.

The r5 merge moved only the top-level block fields on a same-transaction
re-mine, leaving the nested receipt describing the orphaned block
(``block_hash != receipt.blockHash``). The exception table row 2 requires the
restored CONFIRMED record to carry the NEW block identity with no orphaned
nested receipt.
"""

from __future__ import annotations

import pytest

from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    chain_env,
    deploy,
    fund_round,
    wait_receipt,
)

ATTEMPTS = 10


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_remine_updates_the_nested_receipt_without_an_orphan(chain_env, attempt):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.5)
    fund_round(port, url, 1, 100)
    snapshot = rpc_call(url, "evm_snapshot", [])
    first = port.settle("r6-receipt-identity", 1, "MISS")
    assert first["state"] == "CONFIRMED", first
    key = "r6-receipt-identity"
    original = dict(port._actions[key])
    assert original["pot_wei"] == "100"
    old_block_hash = original["block_hash"]

    assert rpc_call(url, "evm_revert", [snapshot]) is True
    rpc_call(url, "evm_setNextBlockTimestamp", [int(rpc_call(
        url, "eth_getBlockByNumber", ["latest", False]
    )["timestamp"], 16) + 100])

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
    remined = wait_receipt(url, original["tx_hash"])
    assert remined["blockHash"].lower() != old_block_hash.lower()

    recovered = port.action_status(key)

    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["tx_hash"].lower() == original["tx_hash"].lower()
    assert recovered["block_hash"].lower() != old_block_hash.lower()
    assert recovered["block_hash"].lower() == recovered["receipt"]["blockHash"].lower(), (
        "the nested receipt still describes the orphaned block"
    )
    assert recovered["block_number"] == int(recovered["receipt"]["blockNumber"], 16)
    assert (
        recovered["receipt"]["transactionHash"].lower()
        == original["tx_hash"].lower()
    )
    assert recovered["receipt"]["status"] == "0x1"
    assert recovered["pot_wei"] == "100", "the frozen payload was resampled"
