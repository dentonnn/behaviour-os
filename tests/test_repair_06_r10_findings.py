"""REPAIR-06 r10: the two residuals of the r9 fixes, RED before the r10 fix.

F1: a drift detected against a *stored* confirmation is a typed identity stop,
but the write-once funnel discarded the mutation and ``action_status`` returned
the orphaned CONFIRMED with the stop invisible. The stop must persist as an
operator-review annotation while the preserved CONFIRMED payload is untouched.

F2: the reorg-restore bound check read the live chain *before* the vault's
immutable ``chainId()``. A switch between those two reads left every compared
value consistent with the earlier read, so recovery stored CONFIRMED. The one
bound-identity snapshot primitive re-reads the live identity after the vault
read, so that ordering window is a typed identity stop.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from eth_utils import keccak

from behaviour_os import recovery_core as core
from behaviour_os.mcp_server import build_server
from behaviour_os.ports import FakeChainPort
from tests.refactor_06_support import (
    CHAIN_ID,
    NEW_BLOCK_HASH,
    OLD_BLOCK_HASH,
    ORIGINAL_TX,
    StaticRecoveryRpc,
    confirmed_settle_record,
    static_port,
)
from tests.support import MutableClock, at, make_engine

SURFACES = ("SETTLE", "CLAIM", "REWARD")
SWITCHED_CHAIN_ID = 31338
WALLET = "0xDenton0000000000000000000000000000000001"
DAY1 = "2026-11-18"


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


def _shape(record: dict, variant: int) -> dict:
    """Ten stored-record shapes for the same residual."""
    shaped = dict(record)
    shaped["receipt"] = dict(record.get("receipt") or {})
    if variant == 0:
        return shaped
    if variant == 1:
        shaped["receipt"]["blockHash"] = record["block_hash"].upper()
        return shaped
    if variant == 2:
        shaped.pop("receipt", None)
        return shaped
    if variant == 3:
        shaped["superseded_tx_hashes"] = ["0x" + "09" * 32]
        return shaped
    if variant == 4:
        shaped["chain_id"] = int(record["chain_id"])
        return shaped
    if variant == 5:
        shaped["block_hash"] = record["block_hash"].upper()
        return shaped
    if variant == 6:
        shaped["confirmations"] = 7
        return shaped
    if variant == 7:
        shaped["reason"] = None
        return shaped
    if variant == 8:
        shaped["operator_review"] = None
        return shaped
    shaped["confirmed_at"] = "2031-01-02T00:00:00+00:00"
    return shaped


def _remine_receipt(block_hash: str = NEW_BLOCK_HASH) -> dict:
    return {
        "transactionHash": ORIGINAL_TX,
        "blockNumber": "0x40",
        "blockHash": block_hash,
        "status": "0x1",
        "from": None,
        "to": None,
    }


class _MidGatherSwitchRpc:
    """Switch the live chain identity while the reorg evidence is gathered."""

    def __init__(
        self,
        *,
        receipt: dict,
        trigger_method: str,
        switch_before: bool,
        switch_to: int = SWITCHED_CHAIN_ID,
    ) -> None:
        self.delegate = StaticRecoveryRpc(
            canonical_hash=NEW_BLOCK_HASH, chain_id=CHAIN_ID
        )
        self.receipt = dict(receipt)
        self.trigger_method = trigger_method
        self.switch_before = switch_before
        self.switch_to = switch_to
        self.live_chain_id = CHAIN_ID
        self.switched = False

    def _switch(self) -> None:
        self.live_chain_id = self.switch_to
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


class _VaultReadSwitchRpc:
    """Switch the live chain *between* the live read and the vault chainId() read.

    The vault's immutable ``chainId()`` still answers with the earlier chain, so
    the old live-before-vault ordering compared four consistent values. Only a
    re-read of the live identity after the vault call can see the drift.
    """

    def __init__(
        self,
        *,
        receipt: dict,
        switch_on_vault_read: int = 2,
        switch_to: int = SWITCHED_CHAIN_ID,
    ) -> None:
        self.delegate = StaticRecoveryRpc(
            canonical_hash=NEW_BLOCK_HASH, chain_id=CHAIN_ID
        )
        self.receipt = dict(receipt)
        self.switch_on_vault_read = switch_on_vault_read
        self.switch_to = switch_to
        self.live_chain_id = CHAIN_ID
        self.vault_reads = 0

    def call(self, method: str, params=None):
        if method == "eth_chainId":
            return hex(self.live_chain_id)
        if method == "eth_getTransactionReceipt":
            return dict(self.receipt)
        if method == "eth_call":
            data = str((params or [{}])[0].get("data", ""))
            chain_id_selector = "0x" + keccak(text="chainId()")[:4].hex()
            if data[:10] == chain_id_selector:
                self.vault_reads += 1
                if self.vault_reads == self.switch_on_vault_read:
                    self.live_chain_id = self.switch_to
                # The vault is immutable and keeps answering the old chain.
                return self.delegate.call(method, params)
        return self.delegate.call(method, params)


def _assert_stop_is_visible(record: dict, surface: str) -> None:
    assert record["state"] == "CONFIRMED", record
    assert record["block_hash"].lower() == OLD_BLOCK_HASH.lower(), record
    assert record["block_number"] == 0x40, record
    assert record["tx_hash"].lower() == ORIGINAL_TX.lower(), record
    annotation = record.get("operator_review")
    assert annotation is not None, "the detected identity stop evaporated"
    assert annotation["kind"] == "MISMATCH_STOP", annotation
    assert annotation["reason"] == "WRONG_CHAIN_ID", annotation


# --- finding 1: the detected stop is discarded for stored confirmations -----


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("variant", range(10))
def test_discarded_identity_stop_scenario(surface, variant):
    """Reorg + re-mine + mid-gather switch: the stop must be visible."""
    port = static_port()
    key = f"r10-f1-{surface.lower()}-{variant}"
    stored = _shape(
        _record(
            surface,
            operation_key=key,
            block_number=0x40,
            block_hash=OLD_BLOCK_HASH,
        ),
        variant,
    )
    port._remember(stored)
    port.rpc = _MidGatherSwitchRpc(
        receipt=_remine_receipt(),
        trigger_method="eth_blockNumber" if variant % 2 == 0 else "eth_getBlockByNumber",
        switch_before=variant < 5,
    )

    restored = port.action_status(key)

    _assert_stop_is_visible(restored, surface)
    assert port._actions[key].get("operator_review") == restored["operator_review"]


@pytest.mark.parametrize("surface", SURFACES)
def test_core_annotates_a_stored_confirmation_without_overwriting_it(surface):
    existing = _record(
        surface,
        operation_key=f"r10-core-{surface.lower()}",
        block_number=0x40,
        block_hash=OLD_BLOCK_HASH,
    )
    incoming = dict(existing)
    incoming.update({"state": "MISMATCH", "reason": "WRONG_CHAIN_ID"})

    decision = core.decide_write(existing, incoming)

    assert decision.kind == "APPLY"
    _assert_stop_is_visible(decision.record, surface)
    assert decision.record["receipt"] == existing["receipt"]


@pytest.mark.parametrize("surface", SURFACES)
def test_annotation_never_evaporates_when_identity_returns(surface):
    port = static_port()
    key = f"r10-sticky-{surface.lower()}"
    stored = _record(
        surface,
        operation_key=key,
        block_number=0x40,
        block_hash=OLD_BLOCK_HASH,
    )
    port._remember(stored)
    port.rpc = _MidGatherSwitchRpc(
        receipt=_remine_receipt(),
        trigger_method="eth_blockNumber",
        switch_before=True,
    )
    annotated = port.action_status(key)
    assert annotated.get("operator_review") is not None

    # A later legitimate restore of the same payload must keep the annotation.
    port.rpc = _VaultReadSwitchRpc(
        receipt=_remine_receipt(), switch_on_vault_read=99
    )
    again = port.action_status(key)

    assert again["state"] == "CONFIRMED"
    assert again.get("operator_review") == annotated["operator_review"]


# --- finding 2: the live-before-vault read-ordering window ------------------


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("variant", range(10))
def test_live_before_vault_ordering_window(surface, variant):
    """A switch right before the vault read must not restore CONFIRMED."""
    port = static_port()
    key = f"r10-f2-{surface.lower()}-{variant}"
    stored = _shape(
        _record(
            surface,
            operation_key=key,
            block_number=0x40,
            block_hash=OLD_BLOCK_HASH,
        ),
        variant,
    )
    port._remember(stored)
    port.rpc = _VaultReadSwitchRpc(
        receipt=_remine_receipt(),
        switch_on_vault_read=2,
        switch_to=SWITCHED_CHAIN_ID + (variant % 2),
    )

    restored = port.action_status(key)

    _assert_stop_is_visible(restored, surface)


def test_bound_identity_snapshot_sees_a_switch_between_live_and_vault():
    port = static_port()
    port.rpc = _VaultReadSwitchRpc(
        receipt=_remine_receipt(), switch_on_vault_read=1
    )

    snapshot = port.bound_identity_snapshot()

    assert snapshot.problem == "MISMATCH", snapshot
    assert snapshot.reason == "WRONG_CHAIN_ID", snapshot


def test_bound_identity_snapshot_is_consistent_on_a_quiet_chain():
    port = static_port()
    port.rpc = StaticRecoveryRpc(canonical_hash=NEW_BLOCK_HASH, chain_id=CHAIN_ID)

    snapshot = port.bound_identity_snapshot()

    assert snapshot.problem is None, snapshot
    assert snapshot.chain_id == CHAIN_ID, snapshot


# --- MCP views report the persisted annotation ------------------------------


def _close_day(engine, clock, chain, day: str, steps: int) -> None:
    quote = engine.place_stake(local_date=day, request_id=f"quote-{day}")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash=f"0xdep-{day}",
        state="CONFIRMED",
        at=at(*[int(part) for part in day.split("-")], 12),
    )
    engine.place_stake(
        local_date=day, request_id=f"confirm-{day}", tx_hash=f"0xdep-{day}"
    )
    engine.check_in(local_date=day, steps=steps, request_id=f"ci-{day}")
    year, month, dom = (int(part) for part in day.split("-"))
    clock.set(at(year, month, dom + 1, 0, 1))
    engine.status(day)


def test_mcp_settlement_view_reports_the_persisted_operator_review(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 100)
    engine.settle(local_date=DAY1, request_id="settle-1")

    key = f"settle:{DAY1}"
    annotation = {
        "kind": "MISMATCH_STOP",
        "state": "MISMATCH",
        "reason": "WRONG_CHAIN_ID",
    }
    chain._reload()
    chain._state["actions"][key]["operator_review"] = annotation
    chain._save()

    engine.recover()

    async def journey() -> dict:
        server = build_server(engine)
        result = await server.call_tool("status", {"local_date": DAY1})
        if result.structured_content is not None:
            return result.structured_content
        return json.loads(result.content[0].text)

    settlement = asyncio.run(journey())["settlement"]
    assert settlement["state"] == "CONFIRMED", settlement
    assert settlement["recovery_state"] == "OPERATOR_REVIEW", settlement
    assert settlement["operator_review"] == annotation, settlement


def test_mcp_reward_view_reports_the_persisted_operator_review(tmp_path):
    from tests.test_reward_milestone import _day, _pot_scenario

    engine, chain, clock, milestone_index = _pot_scenario(tmp_path, 10)
    engine.process_pending_effects()
    day = _day(milestone_index)
    allocation = engine.status(day)["reward"]["allocation"]
    assert allocation is not None
    key = allocation["operation_key"]
    annotation = {
        "kind": "MISMATCH_STOP",
        "state": "MISMATCH",
        "reason": "WRONG_CHAIN_ID",
    }
    chain._reload()
    chain._state["actions"][key]["operator_review"] = annotation
    chain._save()

    engine.recover()

    reward = engine.status(day)["reward"]["allocation"]
    assert reward["state"] == "CONFIRMED", reward
    assert reward["operator_review"] == annotation, reward
