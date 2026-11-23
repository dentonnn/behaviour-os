"""REPAIR-06 r9: the two convergence blockers, RED against the r8 core.

F1: a delayed writer that gathered on an older fork may not replace a newer
confirmation merely because the transaction hash is unchanged. The write funnel
compares full block identity (number AND hash).

F2: the reorg-restore gather binds the verified chain identity to the evidence
it gathers. A chain switch between the gather start and the decision is a typed
identity stop, never CONFIRMED.
"""

from __future__ import annotations

import threading

import pytest

from behaviour_os import recovery_core as core
from tests.refactor_06_support import (
    CHAIN_ID,
    NEW_BLOCK_HASH,
    OLD_BLOCK_HASH,
    ORIGINAL_TX,
    StaticRecoveryRpc,
    confirmed_settle_record,
    reorg_pending_record,
    static_port,
)

SURFACES = ("SETTLE", "CLAIM", "REWARD")
SWITCHED_CHAIN_ID = 31338


def _record(
    surface: str,
    *,
    operation_key: str,
    block_number: int,
    block_hash: str,
    tx_hash: str = ORIGINAL_TX,
) -> dict:
    record = confirmed_settle_record(
        operation_key=operation_key,
        tx_hash=tx_hash,
        block_number=block_number,
        block_hash=block_hash,
    )
    record["kind"] = surface
    if surface == "CLAIM":
        record["claim_id"] = "claim:1:refund"
        record["amount_wei"] = "100"
    elif surface == "REWARD":
        record["reward_id"] = 1
        record["amount_wei"] = "60"
        record["pot_wei"] = "60"
    return record


def _stale_variant(record: dict, variant: int) -> dict:
    """Ten shapes of the same delayed writer's frozen record."""
    stale = dict(record)
    stale["receipt"] = dict(record.get("receipt") or {})
    if variant == 0:
        return stale
    if variant == 1:
        stale["receipt"]["blockHash"] = record["block_hash"].upper()
        return stale
    if variant == 2:
        stale.pop("receipt", None)
        return stale
    if variant == 3:
        stale.pop("superseded_tx_hashes", None)
        return stale
    if variant == 4:
        stale["superseded_tx_hashes"] = []
        return stale
    if variant == 5:
        stale["block_hash"] = record["block_hash"].upper()
        return stale
    if variant == 6:
        stale["chain_id"] = int(record["chain_id"])
        return stale
    if variant == 7:
        stale["confirmations"] = 7
        return stale
    if variant == 8:
        stale["reason"] = None
        return stale
    stale["confirmed_at"] = "2031-01-02T00:00:00+00:00"
    return stale


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("variant", range(10))
def test_delayed_same_tx_writer_from_an_older_fork_is_a_noop(surface, variant):
    """The reviewer's writer A/B schedule, in ten record shapes per surface.

    Writer A gathers fork A and pauses before applying. Writer B stores the
    canonical fork B at the same height and with the same transaction hash.
    Releasing A must not replace B: the stale write is a funnel NOOP.
    """
    port = static_port()
    key = f"r9-{surface.lower()}-{variant}"
    canonical = _record(
        surface,
        operation_key=key,
        block_number=20,
        block_hash=NEW_BLOCK_HASH,
    )
    stale = _stale_variant(
        _record(
            surface,
            operation_key=key,
            block_number=20,
            block_hash=OLD_BLOCK_HASH,
        ),
        variant,
    )

    gathered = threading.Event()
    release = threading.Event()
    results: list[dict] = []

    def writer_a() -> None:
        gathered.set()
        assert release.wait(5), "writer B never released the paused writer A"
        results.append(port._remember(stale))

    thread = threading.Thread(target=writer_a)
    thread.start()
    assert gathered.wait(5), "writer A never paused"
    port._remember(canonical)
    release.set()
    thread.join(5)

    assert not thread.is_alive()
    assert results, "writer A never applied its gathered record"
    applied = results[0]
    assert applied["tx_hash"].lower() == ORIGINAL_TX.lower()
    assert applied["block_hash"].lower() == NEW_BLOCK_HASH.lower()
    assert applied["block_number"] == 20
    assert port._actions[key]["block_hash"].lower() == NEW_BLOCK_HASH.lower()
    assert port._actions[key]["block_number"] == 20


@pytest.mark.parametrize("surface", SURFACES)
def test_stale_restore_of_an_older_block_cannot_roll_back_the_stored_block(surface):
    port = static_port()
    key = f"r9-restore-{surface.lower()}"
    canonical = _record(
        surface,
        operation_key=key,
        block_number=20,
        block_hash=NEW_BLOCK_HASH,
    )
    port._remember(canonical)
    stale_restore = _record(
        surface,
        operation_key=key,
        block_number=20,
        block_hash=OLD_BLOCK_HASH,
    )
    stale_restore["_reorg_restore"] = True
    stale_restore["_reorg_restore_origin"] = OLD_BLOCK_HASH
    stale_restore["invalidated_block_hash"] = OLD_BLOCK_HASH

    applied = port._remember(stale_restore)

    assert applied["block_hash"].lower() == NEW_BLOCK_HASH.lower()
    assert applied["block_number"] == 20
    assert port._actions[key]["block_hash"].lower() == NEW_BLOCK_HASH.lower()


@pytest.mark.parametrize("surface", SURFACES)
def test_core_orders_same_tx_writes_by_full_block_identity(surface):
    existing = _record(
        surface,
        operation_key=f"r9-core-{surface.lower()}",
        block_number=20,
        block_hash=NEW_BLOCK_HASH,
    )
    stale = _record(
        surface,
        operation_key=f"r9-core-{surface.lower()}",
        block_number=20,
        block_hash=OLD_BLOCK_HASH,
    )

    decision = core.decide_write(existing, stale)

    assert decision.kind == core.NOOP
    assert decision.record["block_hash"].lower() == NEW_BLOCK_HASH.lower()
    assert decision.record["block_number"] == 20
    assert decision.record["tx_hash"].lower() == ORIGINAL_TX.lower()


class _MidGatherSwitchRpc:
    """Switch the live chain identity while the reorg evidence is gathered."""

    def __init__(
        self,
        *,
        receipt: dict,
        trigger_method: str,
        switch_before: bool,
        canonical_hash: str = NEW_BLOCK_HASH,
    ) -> None:
        self.delegate = StaticRecoveryRpc(
            canonical_hash=canonical_hash, chain_id=CHAIN_ID
        )
        self.receipt = dict(receipt)
        self.trigger_method = trigger_method
        self.switch_before = switch_before
        self.live_chain_id = CHAIN_ID
        self.switched = False

    def _switch(self) -> None:
        self.live_chain_id = SWITCHED_CHAIN_ID
        self.switched = True

    def call(self, method: str, params=None):
        if not self.switched and method == self.trigger_method:
            if self.switch_before:
                self._switch()
        if method == "eth_chainId":
            return hex(self.live_chain_id)
        if method == "eth_getTransactionReceipt":
            return dict(self.receipt)
        result = self.delegate.call(method, params)
        if not self.switched and method == self.trigger_method:
            self._switch()
        return result


def _remine_receipt(surface: str) -> dict:
    return {
        "transactionHash": ORIGINAL_TX,
        "blockNumber": "0x40",
        "blockHash": NEW_BLOCK_HASH,
        "status": "0x1",
        "from": None,
        "to": None,
    }


def _pending(surface: str) -> dict:
    record = reorg_pending_record(
        operation_key=f"r9-f2-{surface.lower()}",
        block_number=0x40,
        block_hash=OLD_BLOCK_HASH,
    )
    record["kind"] = surface
    if surface == "CLAIM":
        record["claim_id"] = "claim:1:refund"
        record["amount_wei"] = "100"
    elif surface == "REWARD":
        record["reward_id"] = 1
        record["amount_wei"] = "60"
        record["pot_wei"] = "60"
    return record


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("trigger_method", ("eth_blockNumber", "eth_getBlockByNumber"))
@pytest.mark.parametrize("switch_before", (True, False))
def test_reorg_restore_fails_closed_when_identity_drifts_mid_gather(
    surface, trigger_method, switch_before
):
    port = static_port()
    port.rpc = _MidGatherSwitchRpc(
        receipt=_remine_receipt(surface),
        trigger_method=trigger_method,
        switch_before=switch_before,
    )
    record = _pending(surface)

    _decision, restored = port._decide_reorg_record(
        record, receipt=_remine_receipt(surface)
    )

    assert restored["state"] != "CONFIRMED", restored
    assert restored.get("state") == "MISMATCH", restored
    assert restored.get("reason") == "WRONG_CHAIN_ID", restored
    assert str(restored.get("chain_id")) == str(CHAIN_ID), restored


@pytest.mark.parametrize("surface", SURFACES)
def test_reorg_pending_status_stops_when_identity_drifts_mid_gather(surface):
    port = static_port()
    port.rpc = _MidGatherSwitchRpc(
        receipt=_remine_receipt(surface),
        trigger_method="eth_blockNumber",
        switch_before=True,
    )
    record = _pending(surface)
    port._remember(record)

    restored = port.action_status(record["operation_key"])

    assert restored["state"] == "MISMATCH", restored
    assert restored["reason"] == "WRONG_CHAIN_ID", restored
    assert str(restored["chain_id"]) == str(CHAIN_ID), restored
    assert restored["pot_wei"] == record["pot_wei"]
