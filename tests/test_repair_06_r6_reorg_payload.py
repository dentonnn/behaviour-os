"""Repair-06 r6 finding 4: an explicit rollback must preserve the first
confirmed payload verbatim and never resample it.

The r5 merge popped the receipt/block fields on rollback and then resampled
``pot_wei``/reward fields when the transaction re-mined. The exception table
requires REORG_PENDING to carry the FULL original confirmed payload (pots,
receipt, hash) verbatim; a status-1 re-mine restores CONFIRMED from that
payload with only the block identity moving. If the transaction never returns,
the record becomes a typed REORG_LOST operator-review stop with no automated
rebroadcast.
"""

from __future__ import annotations

import pytest

from tests.anvil_support import rpc_call
from tests.repair_06_r6_support import ReorgRpc
from tests.repair_06_support import chain_env, deploy, fund_round, settle_round

ATTEMPTS = 10
REPLACEMENT_BLOCK_HASH = "0x" + "d4" * 32


def _confirmed_settlement(url, abi, bytecode):
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "MISS")
    key = "setup-settle-1"
    original = dict(port._actions[key])
    assert original["state"] == "CONFIRMED"
    assert original["pot_wei"] == "100"
    live_receipt = rpc_call(url, "eth_getTransactionReceipt", [original["tx_hash"]])
    reorg = ReorgRpc(
        port,
        block_number=original["block_number"],
        block_hash=original["block_hash"],
        live_receipt=live_receipt,
    ).install()
    return port, key, original, reorg


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_reorg_pending_preserves_payload_and_remine_never_resamples(chain_env, attempt):
    url, abi, bytecode = chain_env
    port, key, original, reorg = _confirmed_settlement(url, abi, bytecode)
    try:
        reorg.reorg("missing")
        pending = port.action_status(key)

        assert pending["state"] == "REORG_PENDING", pending
        assert pending["reason"] == "REORG_PENDING", pending
        assert pending["tx_hash"].lower() == original["tx_hash"].lower()
        assert pending["receipt"] == original["receipt"]
        assert pending["block_hash"] == original["block_hash"]
        assert pending["block_number"] == original["block_number"]
        assert pending["pot_wei"] == "100"
        assert (
            pending["invalidated_block_hash"].lower()
            == original["block_hash"].lower()
        )
        assert not pending.get("resubmit_ready")
        assert reorg.broadcasts == 0, pending

        # The live chain effect moved on while the record was pending. A
        # re-mine must restore the frozen payload, never resample this value.
        port.pot_wei = lambda: "107"
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        restored = port.action_status(key)
    finally:
        reorg.restore()

    assert restored["state"] == "CONFIRMED", restored
    assert restored["tx_hash"].lower() == original["tx_hash"].lower()
    assert restored["pot_wei"] == "100", "the confirmed payload was resampled"
    assert restored["block_hash"].lower() == REPLACEMENT_BLOCK_HASH.lower()
    assert (
        restored["receipt"]["blockHash"].lower()
        == REPLACEMENT_BLOCK_HASH.lower()
    )
    assert restored["receipt"]["status"] == "0x1"
    assert reorg.broadcasts == 0, restored


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_reorg_pending_times_out_to_reorg_lost_without_rebroadcast(chain_env, attempt):
    url, abi, bytecode = chain_env
    port, key, original, reorg = _confirmed_settlement(url, abi, bytecode)
    try:
        reorg.reorg("missing")
        pending = port.action_status(key)
        assert pending["state"] == "REORG_PENDING", pending

        port.reorg_recovery_horizon = 0.0
        lost = port.action_status(key)
    finally:
        reorg.restore()

    assert lost["state"] == "REORG_LOST", lost
    assert lost["reason"] == "REORG_LOST", lost
    assert lost["tx_hash"].lower() == original["tx_hash"].lower()
    assert lost["receipt"] == original["receipt"]
    assert lost["pot_wei"] == "100"
    assert reorg.broadcasts == 0, "a lost reorg was automatically rebroadcast"
