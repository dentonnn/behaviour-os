"""REFACTOR-06 findings 2, 3 and 7: write-once is generation-aware, timeouts
never erase preserved reorg state, and one record carries one coherent identity.

All three are properties of the single write funnel; the core implements them
once and every caller delegates.
"""

from __future__ import annotations

from behaviour_os import recovery_core as core
from tests.refactor_06_support import (
    BLOCK_HASH,
    NEW_BLOCK_HASH,
    OLD_BLOCK_HASH,
    ORIGINAL_TX,
    REPLACEMENT_TX,
    confirmed_settle_record,
    reorg_pending_record,
    static_port,
    StaticRecoveryRpc,
)


def test_stale_remine_never_overwrites_a_newer_canonical_confirmation():
    port = static_port()
    newer = confirmed_settle_record(block_number=20, block_hash=NEW_BLOCK_HASH)
    port._remember(newer)
    stale = confirmed_settle_record(block_number=10, block_hash=OLD_BLOCK_HASH)

    applied = port._remember(stale)

    assert applied["state"] == "CONFIRMED"
    assert applied["block_hash"] == NEW_BLOCK_HASH
    assert applied["block_number"] == 20
    assert port._actions[newer["operation_key"]]["block_hash"] == NEW_BLOCK_HASH


def test_delayed_timeout_never_erases_a_preserved_reorg_payload():
    port = static_port()
    pending = reorg_pending_record(pot_wei="100", pending_since=1.0)
    port._remember(pending)
    delayed_timeout = dict(pending)
    delayed_timeout.update(
        {
            "state": "UNCERTAIN",
            "reason": "NO_RECEIPT",
            "reorg_pending_since": None,
            "invalidated_block_hash": None,
            "invalidated_block_number": None,
        }
    )
    delayed_timeout.pop("pot_wei")

    applied = port._remember(delayed_timeout)

    assert applied["state"] == "REORG_PENDING", applied
    assert applied["reason"] == "REORG_PENDING"
    assert applied["pot_wei"] == "100"
    assert applied["tx_hash"] == ORIGINAL_TX
    assert applied["receipt"] == pending["receipt"]


def test_delayed_timeout_never_erases_an_operator_stop():
    port = static_port()
    reverted = reorg_pending_record(pot_wei="100", pending_since=1.0)
    reverted.update(
        {
            "state": "REORG_REVERTED",
            "reason": "REORG_REVERTED",
            "reorg_receipt": {"status": "0x0"},
        }
    )
    port._remember(reverted)
    delayed_timeout = dict(reverted)
    delayed_timeout.update({"state": "FAILED", "reason": "REVERTED"})
    delayed_timeout.pop("pot_wei")

    applied = port._remember(delayed_timeout)

    assert applied["state"] == "REORG_REVERTED", applied
    assert applied["pot_wei"] == "100"
    assert applied["reorg_receipt"] == {"status": "0x0"}


def test_lost_operator_stop_is_not_erased_by_a_later_receipt():
    port = static_port()
    lost = reorg_pending_record(pot_wei="100")
    lost.update({"state": "REORG_LOST", "reason": "REORG_LOST"})
    port._remember(lost)
    later_success = confirmed_settle_record(block_number=99, block_hash=NEW_BLOCK_HASH)

    applied = port._remember(later_success)

    assert applied["state"] == "REORG_LOST", applied
    assert applied["pot_wei"] == "100"


def test_restoring_a_superseded_original_has_one_coherent_identity():
    port = static_port()
    port.rpc = StaticRecoveryRpc(canonical_hash=NEW_BLOCK_HASH)
    preserved = confirmed_settle_record(
        tx_hash=REPLACEMENT_TX,
        block_number=10,
        block_hash=OLD_BLOCK_HASH,
        superseded=[ORIGINAL_TX],
    )
    receipt = {
        "transactionHash": ORIGINAL_TX,
        "blockNumber": "0x20",
        "blockHash": NEW_BLOCK_HASH,
        "status": "0x1",
        "from": None,
        "to": None,
    }

    restored = port._restore_confirmed_payload(preserved, receipt)

    assert restored["tx_hash"].lower() == ORIGINAL_TX.lower()
    assert restored["receipt"]["transactionHash"].lower() == ORIGINAL_TX.lower()
    assert restored["receipt"]["blockHash"].lower() == NEW_BLOCK_HASH.lower()
    assert restored["block_hash"].lower() == NEW_BLOCK_HASH.lower()
    assert restored["block_number"] == 0x20
    assert REPLACEMENT_TX.lower() in {
        value.lower() for value in restored["superseded_tx_hashes"]
    }
    assert ORIGINAL_TX.lower() not in {
        value.lower() for value in restored["superseded_tx_hashes"]
    }
    assert restored["pot_wei"] == "100"


def test_core_write_merges_remine_with_a_coherent_identity():
    existing = confirmed_settle_record(
        tx_hash=REPLACEMENT_TX,
        block_number=10,
        block_hash=OLD_BLOCK_HASH,
        superseded=[ORIGINAL_TX],
    )
    incoming = confirmed_settle_record(
        tx_hash=ORIGINAL_TX,
        block_number=20,
        block_hash=NEW_BLOCK_HASH,
    )
    incoming["_reorg_restore"] = True
    decision = core.decide_write(existing, incoming)

    assert decision.kind == "APPLY"
    assert decision.record["tx_hash"].lower() == ORIGINAL_TX.lower()
    assert decision.record["receipt"]["transactionHash"].lower() == ORIGINAL_TX.lower()
    assert decision.record["block_hash"].lower() == NEW_BLOCK_HASH.lower()
    assert decision.record["pot_wei"] == "100"
    assert "_reorg_restore" not in decision.record


def test_core_write_is_generation_aware_for_remines():
    existing = confirmed_settle_record(block_number=20, block_hash=NEW_BLOCK_HASH)
    stale = confirmed_settle_record(block_number=10, block_hash=OLD_BLOCK_HASH)
    decision = core.decide_write(existing, stale)
    assert decision.kind == core.NOOP
    assert decision.record["block_hash"] == NEW_BLOCK_HASH
