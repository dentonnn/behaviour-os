"""REPAIR-06 r11: three surface-closure findings, RED against the r10 build.

F1: a chain switch *after* a genuine reorg/re-mine restore leaves CONFIRMED
unannotated, and later ``action_status`` calls honour the canonical-block early
return without reading identity. Identity must be verified before that return,
on every subsequent reconciliation.

F2: an annotated confirmation is still presented as clean by the claim
guidance/outstanding view and the reward allocation view omits the derived
``recovery_state``.

F3: ``bound_identity_snapshot`` calls the send-identity helper directly; the
identity decision must route through the single ``decide_action`` entry point.
"""

from __future__ import annotations

import asyncio
import json

import pytest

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
ANNOTATION = {
    "kind": "MISMATCH_STOP",
    "state": "MISMATCH",
    "reason": "WRONG_CHAIN_ID",
}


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


def _remine_receipt() -> dict:
    return {
        "transactionHash": ORIGINAL_TX,
        "blockNumber": "0x40",
        "blockHash": NEW_BLOCK_HASH,
        "status": "0x1",
        "from": None,
        "to": None,
    }


class _LateSwitchRpc:
    """A quiet chain during restore; switch only after the final live read."""

    def __init__(self, receipt: dict) -> None:
        self.delegate = StaticRecoveryRpc(
            canonical_hash=NEW_BLOCK_HASH, chain_id=CHAIN_ID
        )
        self.receipt = dict(receipt)
        self.live_chain_id = CHAIN_ID

    def switch(self) -> None:
        self.live_chain_id = SWITCHED_CHAIN_ID

    def call(self, method: str, params=None):
        if method == "eth_chainId":
            return hex(self.live_chain_id)
        if method == "eth_getTransactionReceipt":
            return dict(self.receipt)
        return self.delegate.call(method, params)


def _restored_after_late_switch(surface: str, operation_key: str):
    port = static_port()
    port.rpc = _LateSwitchRpc(_remine_receipt())
    port._remember(
        _record(
            surface,
            operation_key=operation_key,
            block_number=0x40,
            block_hash=OLD_BLOCK_HASH,
        )
    )
    restored = port.action_status(operation_key)
    assert restored["state"] == "CONFIRMED", restored
    assert restored["block_hash"].lower() == NEW_BLOCK_HASH.lower(), restored
    assert restored.get("operator_review") is None, restored
    port.rpc.switch()
    return port


# --- finding 1: late identity drift on later reconciliations ---------------


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("subsequent", (1, 2, 3))
def test_late_identity_drift_is_detected_on_a_later_reconciliation(
    surface, subsequent
):
    key = f"r11-f1-{surface.lower()}-{subsequent}"
    port = _restored_after_late_switch(surface, key)

    reconciled = None
    for _ in range(subsequent):
        reconciled = port.action_status(key)
        assert reconciled["state"] == "CONFIRMED", reconciled
        annotation = reconciled.get("operator_review")
        assert annotation is not None, "the late identity drift was never seen"
        assert annotation["kind"] == "MISMATCH_STOP", annotation
        assert annotation["reason"] == "WRONG_CHAIN_ID", annotation
        assert reconciled["block_hash"].lower() == NEW_BLOCK_HASH.lower()
        assert port._actions[key]["operator_review"] == annotation


@pytest.mark.parametrize("surface", SURFACES)
def test_late_identity_annotation_stays_sticky_when_identity_returns(surface):
    key = f"r11-f1-sticky-{surface.lower()}"
    port = _restored_after_late_switch(surface, key)
    annotated = port.action_status(key)
    assert annotated.get("operator_review") is not None

    port.rpc.live_chain_id = CHAIN_ID
    again = port.action_status(key)

    assert again["state"] == "CONFIRMED", again
    assert again.get("operator_review") == annotated["operator_review"]


# --- finding 2: annotated confirmations presented as clean -----------------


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


def _structured(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def test_claim_view_and_guidance_show_a_confirmed_annotation_as_operator_review(
    tmp_path,
):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 100)
    settled = engine.settle(local_date=DAY1, request_id="settle-1")
    claim_id = settled["claims"][0]["claim_id"]
    confirmed = engine.claim(request_id="claim-1")
    claim = next(item for item in confirmed["claims"] if item["claim_id"] == claim_id)
    key = claim["operation_key"]
    assert claim["state"] == "CONFIRMED", claim

    chain._reload()
    chain._state["actions"][key]["operator_review"] = dict(ANNOTATION)
    chain._save()
    engine.recover()

    async def journey() -> dict:
        server = build_server(engine)
        return _structured(
            await server.call_tool("claim", {"request_id": "after-annotation"})
        )

    response = asyncio.run(journey())
    annotated = next(
        item for item in response["claims"] if item["claim_id"] == claim_id
    )

    assert annotated["state"] == "CONFIRMED", annotated
    assert annotated["recovery_state"] == "OPERATOR_REVIEW", annotated
    assert annotated["operator_review"] == ANNOTATION, annotated
    outstanding = next(
        item for item in response["outstanding"] if item["claim_id"] == claim_id
    )
    assert outstanding["recovery_state"] == "OPERATOR_REVIEW", outstanding
    assert "Operator review required" in response["next_action"], response
    assert response["next_action"] != "All claims are confirmed."


def test_reward_allocation_view_carries_the_derived_recovery_state(tmp_path):
    from tests.test_reward_milestone import _day, _pot_scenario

    engine, chain, clock, milestone_index = _pot_scenario(tmp_path, 10)
    engine.process_pending_effects()
    day = _day(milestone_index)
    allocation = engine.status(day)["reward"]["allocation"]
    assert allocation is not None
    key = allocation["operation_key"]
    chain._reload()
    chain._state["actions"][key]["operator_review"] = dict(ANNOTATION)
    chain._save()

    engine.recover()

    reward = engine.status(day)["reward"]["allocation"]
    assert reward["state"] == "CONFIRMED", reward
    assert reward["operator_review"] == ANNOTATION, reward
    assert reward["recovery_state"] == "OPERATOR_REVIEW", reward


# --- finding 3: the identity primitive bypasses decide_action --------------


def test_bound_identity_snapshot_routes_through_decide_action(monkeypatch):
    port = static_port()
    port.rpc = StaticRecoveryRpc(canonical_hash=NEW_BLOCK_HASH, chain_id=CHAIN_ID)
    calls = []
    original = core.decide_action

    def spy(evidence):
        calls.append(evidence)
        return original(evidence)

    monkeypatch.setattr(core, "decide_action", spy)

    snapshot = port.bound_identity_snapshot()

    assert snapshot.problem is None, snapshot
    assert len(calls) == 1, "the identity decision never reached decide_action"
    assert calls[0].send_identity is not None, calls[0]
