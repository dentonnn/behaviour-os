"""REPAIR-06 r12: the last two completeness seams, RED against the r11 build.

F1: the settlement guidance still derives from the stored state alone, so an
annotated ``OPERATOR_REVIEW`` settlement is presented as clean and the surface
says settlement is confirmed.

F2: the identity RPC-failure branch returns ``UNCERTAIN/RPC_UNAVAILABLE``
before ``decide_action``; every identity result class must enter the one
decision entry point.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from behaviour_os import recovery_core as core
from behaviour_os.anvil_chain import AnvilRpcError
from behaviour_os.mcp_server import build_server
from behaviour_os.ports import FakeChainPort
from tests.refactor_06_support import (
    CHAIN_ID,
    StaticRecoveryRpc,
    static_port,
)
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"
DAY1 = "2026-11-18"
SWITCHED_CHAIN_ID = 31338
ANNOTATION = {
    "kind": "MISMATCH_STOP",
    "state": "MISMATCH",
    "reason": "WRONG_CHAIN_ID",
}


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


# --- finding 1: annotated settle guidance ----------------------------------


def test_settle_guidance_derives_from_the_annotation(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 100)
    settled = engine.settle(local_date=DAY1, request_id="settle-1")
    key = settled["settlement"]["operation_key"]

    chain._reload()
    chain._state["actions"][key]["operator_review"] = dict(ANNOTATION)
    chain._save()
    engine.recover()

    async def journey() -> dict:
        server = build_server(engine)
        return _structured(
            await server.call_tool(
                "settle", {"local_date": DAY1, "request_id": "after-annotation"}
            )
        )

    response = asyncio.run(journey())
    settlement = response["settlement"]

    assert settlement["state"] == "CONFIRMED", settlement
    assert settlement["recovery_state"] == "OPERATOR_REVIEW", settlement
    assert settlement["operator_review"] == ANNOTATION, settlement
    assert "Operator review required" in response["next_action"], response
    assert "Settlement is confirmed" not in response["next_action"], response


# --- finding 2: every identity result class enters decide_action -----------


class _IdentityOutageRpc(StaticRecoveryRpc):
    """The live chain-id read fails; the vault identity read still answers."""

    def call(self, method: str, params=None):
        if method == "eth_chainId":
            raise AnvilRpcError("simulated live chain-id outage")
        return super().call(method, params)


@pytest.mark.parametrize(
    "rpc,expected_chain_id,problem,reason",
    (
        (
            StaticRecoveryRpc(chain_id=CHAIN_ID),
            None,
            None,
            None,
        ),
        (
            StaticRecoveryRpc(chain_id=CHAIN_ID),
            SWITCHED_CHAIN_ID,
            "MISMATCH",
            "WRONG_CHAIN_ID",
        ),
        (
            _IdentityOutageRpc(chain_id=CHAIN_ID),
            None,
            "UNCERTAIN",
            "RPC_UNAVAILABLE",
        ),
    ),
    ids=("success", "drift", "outage"),
)
def test_every_identity_result_class_routes_through_decide_action(
    monkeypatch, rpc, expected_chain_id, problem, reason
):
    port = static_port()
    port.rpc = rpc
    calls = []
    original = core.decide_action

    def spy(evidence):
        calls.append(evidence)
        return original(evidence)

    monkeypatch.setattr(core, "decide_action", spy)

    snapshot = port.bound_identity_snapshot(expected_chain_id=expected_chain_id)

    assert snapshot.problem == problem, snapshot
    assert snapshot.reason == reason, snapshot
    assert len(calls) == 1, "this identity result class bypassed decide_action"
    assert calls[0].send_identity is not None, calls[0]
