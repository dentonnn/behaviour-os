"""REPAIR-06 r14: the complete guidance surface, durable recover, replay per D34.

F1: a fresh settle whose outstanding claims carry an operator-review annotation
still says "Settlement is confirmed"; every MCP tool and the scheduler/reminder
seam must derive guidance from the current annotation state.

F2: recover returns generic reconciliation guidance when the adapter cache is
missing, hiding an annotation that is still persisted in SQLite (the durable
source of record).

F3 (D34): a same-ID settle/claim replay returns the recorded OUTCOME verbatim,
but guidance and recovery_state are derived from the CURRENT record state, so a
later annotation surfaces in the replay without any second consequence.
"""

from __future__ import annotations

import asyncio
import copy
import json

from behaviour_os.mcp_server import build_server
from behaviour_os.ports import FakeChainPort
from behaviour_os.scheduler import Scheduler
from behaviour_os.timeutil import utc_iso
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"
DAY1 = "2026-11-18"
DAY2 = "2026-11-19"
ANNOTATION = {
    "kind": "MISMATCH_STOP",
    "state": "MISMATCH",
    "reason": "WRONG_CHAIN_ID",
}


class RecordingNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, message: str) -> None:
        self.messages.append(message)


def _structured(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def _call(engine, tool: str, arguments: dict) -> dict:
    async def journey() -> dict:
        server = build_server(engine)
        return _structured(await server.call_tool(tool, arguments))

    return asyncio.run(journey())


def _close_and_settle(engine, clock, chain, day: str, steps: int) -> dict:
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
    return engine.settle(local_date=day, request_id=f"settle-{day}")


def _annotate_chain(chain, operation_key: str) -> None:
    chain._reload()
    chain._state["actions"][operation_key]["operator_review"] = dict(ANNOTATION)
    chain._save()


def _annotate_durably(engine, operation_key: str) -> None:
    """Persist an annotation in SQLite, the durable source of record."""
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


# --- F1: an annotated referenced claim must surface in settle guidance ------


def test_settle_guidance_surfaces_an_annotated_outstanding_claim(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    settled = _close_and_settle(engine, clock, chain, DAY1, 100)
    claim = settled["claims"][0]
    assert claim["state"] == "OUTSTANDING", claim

    _annotate_durably(engine, claim["operation_key"])

    response = _call(
        engine, "settle", {"local_date": DAY1, "request_id": "fresh-settle"}
    )
    rendered_claim = next(
        item
        for item in response["claims"]
        if item["claim_id"] == claim["claim_id"]
    )

    assert rendered_claim["state"] == "OUTSTANDING", rendered_claim
    assert rendered_claim["recovery_state"] == "OPERATOR_REVIEW", rendered_claim
    assert rendered_claim["operator_review"] == ANNOTATION, rendered_claim
    assert "Operator review required" in response["next_action"], response
    assert "Settlement is confirmed" not in response["next_action"], response


# --- F1: every remaining MCP surface and the scheduler seam -----------------


def _engine_clean(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    engine = make_engine(tmp_path, clock)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    return engine, clock


def _synthetic_annotation(engine) -> None:
    with engine.repo.transaction() as conn:
        conn.execute(
            "INSERT INTO chain_actions"
            " (operation_key, local_date, kind, intent_json, state, attempts,"
            "  receipt_json, updated_at)"
            " VALUES ('synthetic:annotation', ?, 'SETTLE', '{}', 'CONFIRMED', 1, ?, ?)",
            (
                DAY1,
                json.dumps(
                    {"state": "CONFIRMED", "operator_review": ANNOTATION},
                    sort_keys=True,
                ),
                utc_iso(engine._now()),
            ),
        )


def test_every_mcp_tool_surfaces_a_persisted_annotation(tmp_path):
    engine, _ = _engine_clean(tmp_path)
    _synthetic_annotation(engine)

    responses = {
        "set_target": _call(
            engine,
            "set_target",
            {"target": 200, "base_stake_wei": 10, "request_id": "st-2"},
        ),
        "check_in": _call(
            engine,
            "check_in",
            {"local_date": DAY1, "steps": 50, "request_id": "ci"},
        ),
        "check": _call(engine, "check", {}),
        "place_stake": _call(
            engine, "place_stake", {"local_date": DAY1, "request_id": "ps"}
        ),
        "claim": _call(engine, "claim", {"request_id": "cl"}),
    }
    for tool, response in responses.items():
        assert "Operator review required" in response["next_action"], (
            tool,
            response,
        )


def test_every_mcp_tool_stays_clean_without_an_annotation(tmp_path):
    engine, _ = _engine_clean(tmp_path)

    responses = {
        "set_target": _call(
            engine,
            "set_target",
            {"target": 200, "base_stake_wei": 10, "request_id": "st-2"},
        ),
        "check_in": _call(
            engine,
            "check_in",
            {"local_date": DAY1, "steps": 50, "request_id": "ci"},
        ),
        "check": _call(engine, "check", {}),
        "place_stake": _call(
            engine, "place_stake", {"local_date": DAY1, "request_id": "ps"}
        ),
        "claim": _call(engine, "claim", {"request_id": "cl"}),
    }
    for tool, response in responses.items():
        assert "Operator review required" not in response["next_action"], (
            tool,
            response,
        )


def test_scheduler_tick_and_reminder_surface_a_sticky_annotation(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    notifier = RecordingNotifier()
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain, notifier=notifier)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_and_settle(engine, clock, chain, DAY1, 100)
    _annotate_durably(engine, f"settle:{DAY1}")

    clock.set(at(2026, 11, 19, 20, 5))
    tick = Scheduler(engine).tick()

    assert "Operator review required" in tick["next_action"], tick
    assert len(notifier.messages) == 1, notifier.messages
    assert "Operator review required" in notifier.messages[0], notifier.messages


def test_scheduler_tick_and_reminder_stay_clean_without_an_annotation(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 20, 5))
    notifier = RecordingNotifier()
    engine = make_engine(tmp_path, clock, notifier=notifier)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")

    tick = Scheduler(engine).tick()

    assert "Operator review required" not in tick["next_action"], tick
    assert len(notifier.messages) == 1, notifier.messages
    assert "Operator review required" not in notifier.messages[0], notifier.messages


# --- F2: recover reads durable annotations even without the adapter cache ---


def test_recover_surfaces_a_persisted_annotation_when_the_cache_is_missing(
    tmp_path,
):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_and_settle(engine, clock, chain, DAY1, 100)
    _annotate_chain(chain, f"settle:{DAY1}")
    engine.recover()

    chain._reload()
    chain._state["actions"].clear()
    chain._save()

    recovered = engine.recover()

    assert "Operator review required" in recovered["next_action"], recovered
    assert (
        recovered["next_action"]
        != "Recovery reconciled chain actions and elapsed dates."
    ), recovered
    assert "Operator review required" in engine.status(DAY1)["next_action"]


# --- F3 (D34): replay outcome verbatim, derived fields current --------------


def test_settle_replay_keeps_the_outcome_and_surfaces_a_later_annotation(
    tmp_path,
):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    recorded = _close_and_settle(engine, clock, chain, DAY1, 100)

    _annotate_chain(chain, f"settle:{DAY1}")
    engine.recover()
    chain_before = copy.deepcopy(chain._state["actions"])
    attempts_before = engine.status(DAY1)["settlement"]["attempts"]

    replay = engine.settle(local_date=DAY1, request_id=f"settle-{DAY1}")

    assert replay["outcome"] == recorded["outcome"], (recorded, replay)
    assert replay["settlement"]["state"] == "CONFIRMED", replay["settlement"]
    assert replay["settlement"]["tx_hash"] == recorded["settlement"]["tx_hash"]
    assert replay["settlement"]["recovery_state"] == "OPERATOR_REVIEW", replay
    assert replay["settlement"]["operator_review"] == ANNOTATION, replay
    assert "Operator review required" in replay["next_action"], replay
    assert "Settlement is confirmed" not in replay["next_action"], replay
    assert chain._state["actions"] == chain_before, "the replay sent a second consequence"
    assert engine.status(DAY1)["settlement"]["attempts"] == attempts_before


def test_claim_replay_keeps_the_outcome_and_surfaces_a_later_annotation(
    tmp_path,
):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    settled = _close_and_settle(engine, clock, chain, DAY1, 100)
    claim_id = settled["claims"][0]["claim_id"]
    recorded = engine.claim(request_id="claim-1")
    operation_key = next(
        item["operation_key"]
        for item in recorded["claims"]
        if item["claim_id"] == claim_id
    )

    _annotate_chain(chain, operation_key)
    engine.recover()
    chain_before = copy.deepcopy(chain._state["actions"])

    replay = engine.claim(request_id="claim-1")
    replayed_claim = next(
        item for item in replay["claims"] if item["claim_id"] == claim_id
    )

    assert replayed_claim["state"] == "CONFIRMED", replayed_claim
    assert replayed_claim["tx_hash"] == recorded["claims"][0]["tx_hash"]
    assert replayed_claim["recovery_state"] == "OPERATOR_REVIEW", replayed_claim
    assert replayed_claim["operator_review"] == ANNOTATION, replayed_claim
    outstanding = next(
        item for item in replay["outstanding"] if item["claim_id"] == claim_id
    )
    assert outstanding["recovery_state"] == "OPERATOR_REVIEW", outstanding
    assert "Operator review required" in replay["next_action"], replay
    assert replay["next_action"] != "All claims are confirmed."
    assert chain._state["actions"] == chain_before, "the replay sent a second consequence"
