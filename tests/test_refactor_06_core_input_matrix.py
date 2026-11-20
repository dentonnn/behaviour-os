"""REFACTOR-06 finding 6 (matrix conversion): the 324-cell recovery decision
matrix executes against the decision core directly.

The existing integration matrix still proves the port surface. This module adds
the decision-layer execution: every reachable cell is built as a complete
evidence snapshot and one typed core decision is asserted, with no anvil.
"""

from __future__ import annotations

import itertools

import pytest

from behaviour_os import recovery_core as core
from tests.test_repair_06_r4_input_matrix import (
    ALL_CELLS,
    IDENTITIES,
    NONCES,
    RECEIPTS,
    SURFACES,
    TXIDS,
    _skip_reason,
)

EVENT_TX = "0x" + "e1" * 32
ACTIVE_ABSENT_TX = "0x" + "a2" * 32
CHAIN_ID = 31337


def _effect_exists(surface, receipt, txid, nonce) -> bool:
    if surface == "CLAIM":
        # Claims have no event-based entitlement reconstruction.
        return receipt in ("PRESENT_1", "HIDDEN")
    return receipt in ("PRESENT_1", "HIDDEN") or (
        receipt == "ABSENT" and (nonce == "CONSUMED_BY_ORIGINAL" or txid == "NO_HASH")
    )


def _stored_record(surface, receipt, txid, nonce) -> dict:
    record = {
        "kind": surface,
        "operation_key": f"core-cell-{surface}-{receipt}-{txid}-{nonce}",
        "state": "UNCERTAIN",
        "reason": "NO_RECEIPT",
        "chain_id": str(CHAIN_ID),
        "nonce": 10,
        "gas_price": 1,
        "gas": 250_000,
        "data": "0x",
        "submitted_at": 0.0,
    }
    if surface == "SETTLE":
        record.update({"round_nonce": 1, "outcome": "HIT"})
    elif surface == "CLAIM":
        record.update({"claim_id": "claim:1:refund", "amount_wei": "100"})
    else:
        record.update({"reward_id": 1, "amount_wei": "100"})
    if txid == "ACTIVE":
        record["tx_hash"] = EVENT_TX
    elif txid == "SUPERSEDED":
        record["tx_hash"] = ACTIVE_ABSENT_TX
        record["superseded_tx_hashes"] = [EVENT_TX]
    if txid != "NO_HASH" and receipt == "ABSENT" and nonce == "FREE":
        record["resubmit_ready"] = True
    return record


def _identity_problem(identity) -> str | None:
    if identity == "VAULT_UNAVAILABLE":
        return "IDENTITY_UNAVAILABLE"
    if identity == "LIVE_CHANGED":
        return "MISMATCH"
    return None


def _receipt_evidence(receipt, effect_exists):
    if receipt == "PRESENT_1":
        status = 1
    elif receipt == "PRESENT_0":
        status = 0
    elif receipt == "HIDDEN":
        return None
    elif effect_exists:
        # Event reconciliation is the receipt the caller would gather.
        status = 1
    else:
        return None
    return core.ReceiptEvidence(
        present=True,
        tx_hash=EVENT_TX,
        status=status,
        block_number=64,
        block_hash="0x" + "b1" * 32,
        confirmations=10,
        canonical=True,
    )


def _evidence(surface, receipt, txid, nonce, identity):
    effect_exists = _effect_exists(surface, receipt, txid, nonce)
    stored = _stored_record(surface, receipt, txid, nonce)
    latest = 11 if nonce != "FREE" else 10
    return (
        core.ActionEvidence(
            stored=stored,
            receipt=_receipt_evidence(receipt, effect_exists),
            required_confirmations=1,
            identity_problem=_identity_problem(identity),
            latest_nonce=latest,
            stored_nonce=10,
            decision_nonce=latest,
            decision_nonce_available=True,
            now=10_000.0,
            replacement_after=0.0,
            effect_reconstructable=effect_exists,
        ),
        effect_exists,
    )


@pytest.mark.parametrize("surface,receipt,txid,nonce,identity", ALL_CELLS)
def test_core_executes_the_recovery_input_matrix_cell(
    surface, receipt, txid, nonce, identity
):
    reason = _skip_reason(surface, receipt, txid, nonce, identity)
    if reason is not None:
        pytest.skip(reason)

    evidence, effect_exists = _evidence(surface, receipt, txid, nonce, identity)
    decision = core.decide_action(evidence)

    if receipt == "HIDDEN":
        assert decision.kind in (core.RECONCILE, core.PENDING, core.UNCERTAIN)
        return

    if receipt == "PRESENT_0":
        assert decision.kind == core.FAILED
        assert decision.reason == (
            "TRANSFER_REVERTED" if surface == "CLAIM" else "REVERTED"
        )
        return

    if effect_exists:
        if identity == "VAULT_UNAVAILABLE":
            assert decision.kind == core.UNCERTAIN
            assert decision.reason == "IDENTITY_UNAVAILABLE"
        elif identity == "LIVE_CHANGED":
            assert decision.kind == core.MISMATCH_STOP
            assert decision.reason == "WRONG_CHAIN_ID"
        else:
            assert decision.kind == core.CONFIRM, (surface, receipt, txid, nonce)
        return

    if txid == "NO_HASH" and surface == "CLAIM":
        assert decision.kind == core.FAILED
        assert decision.reason == "NO_SUBMISSION_EVIDENCE"
        return

    if receipt == "ABSENT" and nonce == "CONSUMED_BY_ORIGINAL":
        assert decision.kind == core.RECONCILE
        return

    if receipt == "ABSENT" and nonce == "CONSUMED_BY_OTHER":
        assert decision.kind == core.RECONCILE
        return

    if receipt == "ABSENT" and nonce == "FREE":
        if identity == "ALL":
            assert decision.kind == core.REPLACE
        else:
            send = core.decide_send_identity(
                core.SendIdentityEvidence(
                    live_chain_id=(
                        31338 if identity == "LIVE_CHANGED" else CHAIN_ID
                    ),
                    vault_chain_id=(
                        None if identity == "VAULT_UNAVAILABLE" else CHAIN_ID
                    ),
                    expected_chain_id=str(CHAIN_ID),
                )
            )
            assert send[0] in ("UNCERTAIN", "MISMATCH")
            assert send[1] in ("IDENTITY_UNAVAILABLE", "WRONG_CHAIN_ID")
        return

    assert decision.kind in (core.FAILED, core.RECONCILE), (
        surface,
        receipt,
        txid,
        nonce,
        identity,
        decision,
    )


def test_core_matrix_accounting_reconciles_the_whole_corpus():
    from tests.test_refactor_06_core_matrix import (
        DELAYS,
        IDENTITIES as TEMPORAL_IDENTITIES,
        RECEIPT_ARRIVALS,
    )

    reachable = [cell for cell in ALL_CELLS if _skip_reason(*cell) is None]
    skipped = [cell for cell in ALL_CELLS if _skip_reason(*cell) is not None]
    temporal = list(
        itertools.product(DELAYS, RECEIPT_ARRIVALS, TEMPORAL_IDENTITIES)
    )
    hashless_receipt_cells = [
        cell
        for cell in ALL_CELLS
        if cell[2] == "NO_HASH"
        and cell[1] in ("PRESENT_1", "HIDDEN")
        and cell[3] == "CONSUMED_BY_ORIGINAL"
        and cell[0] in ("SETTLE", "REWARD")
    ]
    property_checks = 3

    assert len(ALL_CELLS) == 324
    assert len(reachable) == 129
    assert len(skipped) == 195
    assert len(hashless_receipt_cells) == 12
    assert set(hashless_receipt_cells).issubset(set(reachable))
    assert len(temporal) == 45

    enumerated_corpus = len(ALL_CELLS) + len(temporal) + property_checks
    reconciled = (
        len(reachable) + len(skipped) + len(temporal) + property_checks
    )
    assert reconciled == enumerated_corpus
    assert reconciled == 372
    assert len(reachable) + len(skipped) == len(ALL_CELLS)


HASHLESS_RECEIPT_CELLS = [
    (surface, receipt, "NO_HASH", "CONSUMED_BY_ORIGINAL", identity)
    for surface in ("SETTLE", "REWARD")
    for receipt in ("PRESENT_1", "HIDDEN")
    for identity in IDENTITIES
]


@pytest.mark.parametrize(
    "surface,receipt,txid,nonce,identity", HASHLESS_RECEIPT_CELLS
)
def test_hashless_receipt_cells_are_reachable_and_execute(
    surface, receipt, txid, nonce, identity
):
    assert _skip_reason(surface, receipt, txid, nonce, identity) is None

    evidence, effect_exists = _evidence(surface, receipt, txid, nonce, identity)
    decision = core.decide_action(evidence)

    if receipt == "HIDDEN":
        assert decision.kind in (core.RECONCILE, core.PENDING, core.UNCERTAIN)
        return
    if identity == "VAULT_UNAVAILABLE":
        assert decision.kind == core.UNCERTAIN
        assert decision.reason == "IDENTITY_UNAVAILABLE"
        return
    if identity == "LIVE_CHANGED":
        assert decision.kind == core.MISMATCH_STOP
        assert decision.reason == "WRONG_CHAIN_ID"
        return
    assert effect_exists is True
    assert decision.kind == core.CONFIRM
