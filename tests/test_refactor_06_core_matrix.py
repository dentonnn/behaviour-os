"""REFACTOR-06 finding 6: the matrix gains a temporal dimension.

The r6 matrix varied receipt/identity/nonce state but held time fixed, so real
receipts delayed across a reorg (and delayed timeouts arriving after preserved
state) were unrepresented. These cells execute against the decision core
directly: fast, deterministic and free of anvil timing.
"""

from __future__ import annotations

import itertools

import pytest

from behaviour_os import recovery_core as core
from tests.refactor_06_support import (
    BLOCK_HASH,
    NEW_BLOCK_HASH,
    OLD_BLOCK_HASH,
    ORIGINAL_TX,
    confirmed_settle_record,
    reorg_pending_record,
)

HORIZON = 30.0
PENDING_SINCE = 100.0


def _receipt(*, status=1, block_hash=NEW_BLOCK_HASH, block_number=20, depth=2):
    return core.ReceiptEvidence(
        present=True,
        tx_hash=ORIGINAL_TX,
        status=status,
        block_number=block_number,
        block_hash=block_hash,
        confirmations=depth,
        canonical=True,
    )


def _reorg_evidence(*, now, receipt=None, receipt_check_failed=False, identity=None):
    return core.ReorgEvidence(
        stored=reorg_pending_record(pending_since=PENDING_SINCE),
        receipt=receipt,
        receipt_check_failed=receipt_check_failed,
        required_confirmations=1,
        identity_problem=identity,
        now=now,
        horizon_seconds=HORIZON,
        pending_since=PENDING_SINCE,
    )


DELAYS = (
    ("BEFORE_HORIZON", PENDING_SINCE + 5.0),
    ("AT_HORIZON", PENDING_SINCE + HORIZON),
    ("AFTER_HORIZON", PENDING_SINCE + HORIZON + 5.0),
)
RECEIPT_ARRIVALS = (
    ("STILL_HIDDEN", None, False),
    ("OUTAGE", None, True),
    ("REMINED", _receipt(), False),
    ("REVERTED", _receipt(status=0), False),
    ("SHALLOW", _receipt(depth=0), False),
)
IDENTITIES = (None, "IDENTITY_UNAVAILABLE", "MISMATCH")


@pytest.mark.parametrize(
    "delay,arrival,identity",
    list(itertools.product(DELAYS, RECEIPT_ARRIVALS, IDENTITIES)),
)
def test_temporal_reorg_matrix(delay, arrival, identity):
    _delay_name, now = delay
    arrival_name, receipt, check_failed = arrival
    decision = core.decide_reorg(
        _reorg_evidence(
            now=now,
            receipt=receipt,
            receipt_check_failed=check_failed,
            identity=identity,
        )
    )

    if arrival_name == "REVERTED":
        assert decision.kind == core.REORG_REVERTED_STOP
        assert decision.mutation["reason"] == "REORG_REVERTED"
        return
    if arrival_name in ("STILL_HIDDEN", "OUTAGE"):
        if now >= PENDING_SINCE + HORIZON:
            assert decision.kind == core.REORG_LOST_STOP
            assert decision.mutation["reason"] == "REORG_LOST"
        else:
            assert decision.kind == core.REORG_PENDING
        return
    if identity == "IDENTITY_UNAVAILABLE":
        assert decision.kind == core.UNCERTAIN
        assert decision.reason == "IDENTITY_UNAVAILABLE"
        return
    if identity == "MISMATCH":
        assert decision.kind == core.MISMATCH_STOP
        assert decision.reason == "WRONG_CHAIN_ID"
        return
    if arrival_name == "SHALLOW":
        assert decision.kind == core.REORG_PENDING
        assert decision.reason == "AWAITING_CONFIRMATIONS"
        return
    assert decision.kind == core.CONFIRM
    assert decision.mutation["pot_wei"] == "100"


def test_delayed_timeout_cells_never_downgrade_preserved_state():
    timeout = {
        "state": "UNCERTAIN",
        "reason": "NO_RECEIPT",
        "tx_hash": ORIGINAL_TX,
    }
    for pending_state in ("REORG_PENDING", "REORG_REVERTED", "REORG_LOST"):
        stored = reorg_pending_record(pot_wei="100")
        if pending_state != "REORG_PENDING":
            stored["state"] = pending_state
            stored["reason"] = pending_state
        decision = core.decide_write(stored, timeout)
        assert decision.kind == core.NOOP
        assert decision.record["state"] == pending_state
        assert decision.record["pot_wei"] == "100"


def test_stale_reorg_generations_are_noops_in_both_directions():
    newer = confirmed_settle_record(block_number=30, block_hash=NEW_BLOCK_HASH)
    stale_remine = confirmed_settle_record(block_number=10, block_hash=OLD_BLOCK_HASH)
    assert core.decide_write(newer, stale_remine).kind == core.NOOP

    stale_event = reorg_pending_record(block_number=30, block_hash=NEW_BLOCK_HASH)
    stale_event["invalidated_block_hash"] = OLD_BLOCK_HASH
    stale_event["invalidated_block_number"] = 10
    assert core.decide_write(newer, stale_event).kind == core.NOOP


def test_temporal_total_is_45_reachable_cells():
    assert len(list(itertools.product(DELAYS, RECEIPT_ARRIVALS, IDENTITIES))) == 45


def test_failed_records_are_retryable_or_typed_terminal():
    retryable = core.decide_action(
        core.ActionEvidence(
            stored={"kind": "SETTLE", "state": "FAILED", "reason": "REVERTED"}
        )
    )
    assert retryable.kind == core.RETRY
    terminal = core.decide_action(
        core.ActionEvidence(
            stored={
                "kind": "SETTLE",
                "state": "FAILED",
                "reason": "NO_SUBMISSION_EVIDENCE",
            }
        )
    )
    assert terminal.kind == core.FAILED
    assert terminal.reason == "NO_SUBMISSION_EVIDENCE"
