"""Repair-06 r6 finding 6: hashless records with available receipts are
reachable clause-8 cells, not impossible ones.

Event-fetch outages can leave a persisted record without a transaction hash
even though the underlying transaction mined and produced an event. The matrix
skip rule excluded every such cell (present/hidden receipt, consumed nonce).
These twelve cells (settlement/reward x present/hidden x three identity states)
must be reachable and reconcile by event.
"""

from __future__ import annotations

import pytest

from tests.test_repair_06_r4_input_matrix import (
    ScenarioRpc,
    _make_port,
    _skip_reason,
)

SURFACES = ("SETTLE", "REWARD")
RECEIPTS = ("PRESENT_1", "HIDDEN")
IDENTITIES = ("ALL", "VAULT_UNAVAILABLE", "LIVE_CHANGED")
CELLS = [
    (surface, receipt, identity)
    for surface in SURFACES
    for receipt in RECEIPTS
    for identity in IDENTITIES
]


@pytest.mark.parametrize("surface,receipt,identity", CELLS)
def test_hashless_with_receipt_is_a_reachable_clause8_cell(surface, receipt, identity):
    reason = _skip_reason(
        surface, receipt, "NO_HASH", "CONSUMED_BY_ORIGINAL", identity
    )
    assert reason is None, reason

    port = _make_port()
    scenario = ScenarioRpc(
        port, surface, receipt, "NO_HASH", "CONSUMED_BY_ORIGINAL", identity
    )
    port.rpc = scenario
    record = scenario.action_record()
    port._remember(record)
    operation_key = record["operation_key"]

    if receipt == "HIDDEN":
        hidden = port.action_status(operation_key)
        assert hidden["state"] != "FAILED", hidden
        scenario.hidden = False

    recovered = port.action_status(operation_key)

    if identity == "VAULT_UNAVAILABLE":
        assert recovered["state"] == "UNCERTAIN", recovered
        assert recovered["reason"] == "IDENTITY_UNAVAILABLE", recovered
    elif identity == "LIVE_CHANGED":
        assert recovered["state"] == "MISMATCH", recovered
        assert recovered["reason"] == "WRONG_CHAIN_ID", recovered
    else:
        assert recovered["state"] == "CONFIRMED", recovered
        assert recovered["reason"] == "RECONCILED_EXISTING", recovered
        assert recovered.get("tx_hash")
