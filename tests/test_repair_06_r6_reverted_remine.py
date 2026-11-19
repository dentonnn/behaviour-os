"""Repair-06 r6 finding 2: a reverted re-mine must not retain an orphaned
success.

The canonical receipt for the same transaction is status ``0x0`` but the stored
record is still reported CONFIRMED with its old ``0x1`` receipt. The binding
exception table requires REORG_REVERTED: a typed operator-review stop that
preserves the original confirmed payload for inspection and never retries.
"""

from __future__ import annotations

import pytest

from tests.anvil_support import rpc_call
from tests.repair_06_r6_support import ReorgRpc
from tests.repair_06_support import chain_env, deploy, fund_round, settle_round

ATTEMPTS = 10
NEW_BLOCK_HASH = "0x" + "c0" * 32


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_reverted_remine_is_a_preserved_operator_review_stop(chain_env, attempt):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    confirmed = settle_round(port, 1, "MISS")
    assert confirmed["state"] == "CONFIRMED"
    key = "setup-settle-1"
    original = dict(port._actions[key])
    assert original["pot_wei"] == "100"
    assert original["receipt"]["status"] == "0x1"
    live_receipt = rpc_call(url, "eth_getTransactionReceipt", [original["tx_hash"]])

    reorg = ReorgRpc(
        port,
        block_number=original["block_number"],
        block_hash=original["block_hash"],
        live_receipt=live_receipt,
    ).install()
    try:
        reorg.remine(status="0x0", block_hash=NEW_BLOCK_HASH)
        reverted = port.action_status(key)
        after = port.action_status(key)
    finally:
        reorg.restore()

    assert reverted["state"] == "REORG_REVERTED", reverted
    assert reverted["reason"] == "REORG_REVERTED", reverted
    # The original confirmed payload is preserved for inspection.
    assert reverted["tx_hash"].lower() == original["tx_hash"].lower()
    assert reverted["receipt"] == original["receipt"]
    assert reverted["pot_wei"] == "100"
    # The reverted re-mine is recorded as evidence, not as a new success.
    assert reverted["reorg_receipt"]["status"] == "0x0"
    assert reverted["reorg_receipt"]["blockHash"].lower() == NEW_BLOCK_HASH.lower()
    # No automated retry: the operator-review stop is returned again, and no
    # transaction was broadcast.
    assert after["state"] == "REORG_REVERTED", after
    assert reverted["state"] != "CONFIRMED"
    assert reorg.broadcasts == 0, reverted
