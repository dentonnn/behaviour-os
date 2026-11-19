"""Repair-06 r6 finding 3: a stale rollback must never downgrade a newer
canonical confirmation.

``_is_reorg_rollback`` checked only the transaction hash, not which generation
of the block was invalidated, so a delayed rollback of the *previous* block
overwrote a newer confirmation of the same transaction. The exception table
makes that a NO-OP: the newer canonical state wins.
"""

from __future__ import annotations

import pytest

from tests.anvil_support import rpc_call
from tests.repair_06_r6_support import ReorgRpc
from tests.repair_06_support import chain_env, deploy, fund_round, settle_round

ATTEMPTS = 10
REPLACEMENT_BLOCK_HASH = "0x" + "b7" * 32


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_stale_rollback_after_a_newer_confirmation_is_a_noop(chain_env, attempt):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    confirmed = settle_round(port, 1, "MISS")
    key = "setup-settle-1"
    original = dict(port._actions[key])
    live_receipt = rpc_call(url, "eth_getTransactionReceipt", [original["tx_hash"]])

    reorg = ReorgRpc(
        port,
        block_number=original["block_number"],
        block_hash=original["block_hash"],
        live_receipt=live_receipt,
    ).install()
    try:
        # A rollback of the first confirmed block arrives and is stored.
        reorg.reorg("missing")
        pending = port.action_status(key)
        assert pending["state"] != "CONFIRMED", pending
        stale = dict(port._actions[key])

        # Before the stale event is applied again, the same transaction is
        # re-mined into a newer canonical block and confirmed.
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        newer = port.action_status(key)
        assert newer["state"] == "CONFIRMED", newer
        assert newer["block_hash"].lower() == REPLACEMENT_BLOCK_HASH.lower()

        # The delayed rollback of the older generation now arrives.
        applied = port._remember(dict(stale))
    finally:
        reorg.restore()

    assert applied["state"] == "CONFIRMED", applied
    assert applied["block_hash"].lower() == REPLACEMENT_BLOCK_HASH.lower()
    stored = port._actions[key]
    assert stored["state"] == "CONFIRMED", stored
    assert stored["block_hash"].lower() == REPLACEMENT_BLOCK_HASH.lower()
    assert reorg.broadcasts == 0, stored
