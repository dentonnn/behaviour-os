"""REFACTOR-06 finding 4: the reorg horizon advances on wall time.

Receipt RPC outages must not pause the horizon clock: when the bounded recovery
window expires the record is a typed REORG_LOST operator stop even when no
receipt can be read, and it is never automatically rebroadcast.
"""

from __future__ import annotations

import time

import pytest

from behaviour_os import recovery_core as core
from behaviour_os.anvil_chain import AnvilRpcError
from tests.refactor_06_support import reorg_pending_record, static_port


def test_horizon_expires_during_a_receipt_rpc_outage(monkeypatch):
    port = static_port()
    port.reorg_recovery_horizon = 0.0
    pending = reorg_pending_record(pending_since=1.0)
    port._remember(pending)

    def outage(action):
        raise AnvilRpcError("simulated receipt outage")

    monkeypatch.setattr(port, "_receipt_for_action", outage)
    lost = port.action_status(pending["operation_key"])

    assert lost["state"] == "REORG_LOST", lost
    assert lost["reason"] == "REORG_LOST"
    assert lost["pot_wei"] == "100"
    assert lost["tx_hash"] == pending["tx_hash"]


def test_horizon_before_the_deadline_keeps_the_record_pending(monkeypatch):
    port = static_port()
    port.reorg_recovery_horizon = 1000.0
    pending = reorg_pending_record(pending_since=time.time())
    port._remember(pending)

    def outage(action):
        raise AnvilRpcError("simulated receipt outage")

    monkeypatch.setattr(port, "_receipt_for_action", outage)
    waiting = port.action_status(pending["operation_key"])

    assert waiting["state"] == "REORG_PENDING", waiting
    assert waiting["pot_wei"] == "100"


@pytest.mark.parametrize("receipt_check_failed", [True, False])
def test_core_horizon_is_wall_clock_and_outage_agnostic(receipt_check_failed):
    evidence = core.ReorgEvidence(
        stored=reorg_pending_record(pending_since=10.0),
        receipt=None,
        receipt_check_failed=receipt_check_failed,
        now=10.0 + 31.0,
        horizon_seconds=30.0,
        pending_since=10.0,
    )
    decision = core.decide_reorg(evidence)
    assert decision.kind == core.REORG_LOST_STOP
    assert decision.mutation["state"] == "REORG_LOST"
