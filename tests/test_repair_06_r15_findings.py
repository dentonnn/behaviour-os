"""REPAIR-06 r15: the claim replay must derive guidance and outstanding (D34).

The r15 review found the claim replay lagging the settle replay's D34 overlay:

F1: after a settlement receives an operator-review annotation, a same-ID claim
replay still says "All claims are confirmed." The replay must derive guidance
from the CURRENT annotation state, so the annotated referenced record surfaces
operator review.

F2: the claim replay's `outstanding` list is built from the cached response, so
it retains claims confirmed after the recorded response and omits newly created
claims. It must be recomputed as a derived view from current state, while the
recorded outcome payload stays verbatim and no write occurs.
"""

from __future__ import annotations

import copy
import json
import time

import pytest

from behaviour_os.anvil_chain import (
    ANVIL_ACCOUNTS,
    deploy_vault,
    load_vault_artifact,
)
from behaviour_os.timeutil import utc_iso
from tests.anvil_support import PROJECT_ROOT, anvil_node, foundry_tool, rpc_call
from tests.support import FakeCorosPort, MutableClock, at, make_engine

DAY1 = "2030-01-01"
DAY2 = "2030-01-02"
ANNOTATION = {
    "kind": "MISMATCH_STOP",
    "state": "MISMATCH",
    "reason": "WRONG_CHAIN_ID",
}


@pytest.fixture
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


def _deploy(url, abi, bytecode, *, confirmations: int):
    depositor, depositor_key = ANVIL_ACCOUNTS[0]
    _, settler_key = ANVIL_ACCOUNTS[1]
    _, deployer_key = ANVIL_ACCOUNTS[3]
    return deploy_vault(
        url,
        depositor=depositor,
        payee=depositor,
        settler_key=settler_key,
        depositor_key=depositor_key,
        deployer_key=deployer_key,
        abi=abi,
        bytecode=bytecode,
        confirmations=confirmations,
        receipt_timeout=0.5,
        confirmation_timeout=0.2,
    )


def _fund(engine, port, day: str) -> None:
    quote = engine.place_stake(local_date=day, request_id=f"quote-{day}")
    tx_hash = port.send_deposit(quote["round"]["nonce"], int(quote["quote_wei"]))
    deadline = time.time() + 5
    while (
        port.rpc.call("eth_getTransactionReceipt", [tx_hash]) is None
        and time.time() < deadline
    ):
        time.sleep(0.02)
    if port.confirmations > 1:
        rpc_call(port.rpc.url, "evm_mine", [])
    confirmed = engine.place_stake(
        local_date=day, request_id=f"confirm-{day}", tx_hash=tx_hash
    )
    assert confirmed["coverage"]["state"] == "FUNDED"


def _close_and_settle(engine, port, clock, day: str, next_day) -> dict:
    _fund(engine, port, day)
    engine.check_in(local_date=day, steps=100, request_id=f"ci-{day}")
    clock.set(next_day)
    engine.status(day)
    return engine.settle(local_date=day, request_id=f"settle-{day}")


def _annotate_durably(engine, operation_key: str) -> None:
    with engine.repo.transaction() as conn:
        row = conn.execute(
            "SELECT receipt_json, state FROM chain_actions WHERE operation_key = ?",
            (operation_key,),
        ).fetchone()
        assert row is not None, operation_key
        stored = json.loads(row["receipt_json"]) if row["receipt_json"] else {}
        stored["state"] = row["state"]
        stored["operator_review"] = dict(ANNOTATION)
        conn.execute(
            "UPDATE chain_actions SET receipt_json = ?, updated_at = ?"
            " WHERE operation_key = ?",
            (
                json.dumps(stored, sort_keys=True),
                utc_iso(engine._now()),
                operation_key,
            ),
        )


def _snapshot(port) -> dict:
    return copy.deepcopy(port._actions)


def _verbatim(response: dict) -> dict:
    clone = copy.deepcopy(response)
    clone.pop("next_action", None)
    clone.pop("outstanding", None)
    for item in clone.get("claims", []):
        if isinstance(item, dict):
            item.pop("recovery_state", None)
            item.pop("operator_review", None)
    return clone


# --- F1: an annotated referenced record surfaces in the claim replay --------


def test_claim_replay_guidance_surfaces_an_annotated_settlement(chain_env, tmp_path):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode, confirmations=1)
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    settled = _close_and_settle(engine, port, clock, DAY1, at(2030, 1, 2, 0, 1))
    assert settled["claims"][0]["state"] == "OUTSTANDING", settled["claims"]

    recorded = engine.claim(request_id="claim-1")
    assert recorded["claims"][0]["state"] == "CONFIRMED", recorded["claims"]

    _annotate_durably(engine, f"settle:{DAY1}")
    before = _snapshot(port)

    replay = engine.claim(request_id="claim-1")

    assert _verbatim(replay) == _verbatim(recorded), (recorded, replay)
    assert "Operator review required" in replay["next_action"], replay
    assert "All claims are confirmed." not in replay["next_action"], replay
    assert _snapshot(port) == before, "the replay sent a second consequence"


# --- F2: outstanding is a derived view of current state ---------------------


def test_claim_replay_outstanding_recomputes_from_current_state(chain_env, tmp_path):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode, confirmations=2)
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    settled = _close_and_settle(engine, port, clock, DAY1, at(2030, 1, 2, 0, 1))
    assert settled["settlement"]["state"] in ("PENDING", "UNCERTAIN"), settled
    rpc_call(url, "evm_mine", [])
    engine.process_pending_effects()
    day1_claim_id = engine.status(DAY1)["claims"][0]["claim_id"]

    recorded = engine.claim(request_id="claim-1")
    cached = next(
        item for item in recorded["claims"] if item["claim_id"] == day1_claim_id
    )
    assert cached["state"] in ("PENDING", "SUBMITTED", "UNCERTAIN"), recorded
    assert any(
        item["claim_id"] == day1_claim_id for item in recorded["outstanding"]
    ), recorded

    rpc_call(url, "evm_mine", [])
    engine.process_pending_effects()
    assert engine.status(DAY1)["claims"][0]["state"] == "CONFIRMED"

    before_first_replay = _snapshot(port)
    first_replay = engine.claim(request_id="claim-1")

    assert _verbatim(first_replay) == _verbatim(recorded), (recorded, first_replay)
    assert all(
        item["claim_id"] != day1_claim_id for item in first_replay["outstanding"]
    ), first_replay["outstanding"]
    assert _snapshot(port) == before_first_replay, "the replay sent a second consequence"

    settled2 = _close_and_settle(engine, port, clock, DAY2, at(2030, 1, 3, 0, 1))
    assert settled2["settlement"]["state"] in ("PENDING", "UNCERTAIN"), settled2
    rpc_call(url, "evm_mine", [])
    engine.process_pending_effects()
    day2_claim_id = engine.status(DAY2)["claims"][0]["claim_id"]
    assert day2_claim_id != day1_claim_id

    before_second_replay = _snapshot(port)
    second_replay = engine.claim(request_id="claim-1")

    assert _verbatim(second_replay) == _verbatim(recorded), (recorded, second_replay)
    outstanding_ids = {item["claim_id"] for item in second_replay["outstanding"]}
    assert day2_claim_id in outstanding_ids, second_replay["outstanding"]
    assert day1_claim_id not in outstanding_ids, second_replay["outstanding"]
    assert _snapshot(port) == before_second_replay, "the replay sent a second consequence"
