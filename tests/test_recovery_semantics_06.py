from __future__ import annotations

import asyncio
import json

from behaviour_os.mcp_server import build_server
from behaviour_os.ports import FakeChainPort
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"
DAY1 = "2026-11-18"
DAY2 = "2026-11-19"


def _fund(engine, chain, day: str) -> None:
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


def _close_day(engine, clock, chain, day: str, steps: int) -> None:
    _fund(engine, chain, day)
    engine.check_in(local_date=day, steps=steps, request_id=f"ci-{day}")
    year, month, dom = (int(part) for part in day.split("-"))
    clock.set(at(year, month, dom + 1, 0, 1))
    engine.status(day)


def _round_nonce(engine, day: str) -> int:
    with engine.repo.transaction() as conn:
        row = conn.execute(
            "SELECT round_nonce FROM rounds WHERE local_date = ?", (day,)
        ).fetchone()
    return int(row["round_nonce"])


def test_chain_outcome_conflict_stops_automation_but_keeps_the_frozen_result(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 100)

    chain.settle(
        "external-settlement",
        _round_nonce(engine, DAY1),
        "MISS",
        at=at(2026, 11, 19, 0, 2),
    )

    settled = engine.settle(local_date=DAY1, request_id="settle-1")

    assert settled["settlement"]["state"] == "MISMATCH"
    assert settled["settlement"]["reason"] == "CHAIN_OUTCOME_CONFLICT"
    assert "operator" in settled["next_action"].lower()
    assert settled["claims"] == []

    status = engine.status(DAY1)
    assert status["outcome"] == "HIT"
    assert status["evaluation"]["streak_after"] == 1
    attempts = status["settlement"]["attempts"]

    engine.process_pending_effects()

    assert engine.status(DAY1)["settlement"]["state"] == "MISMATCH"
    assert engine.status(DAY1)["settlement"]["attempts"] == attempts
    assert engine.status(DAY2)["goal"]["principal_wei"] == "10"


def test_reverted_settlement_stays_failed_and_never_becomes_behavioural_void(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 0)
    chain.set_mode(settlement="failed")

    settled = engine.settle(local_date=DAY1, request_id="settle-1")

    assert settled["settlement"]["state"] == "FAILED"
    assert settled["settlement"]["reason"] == "REVERTED"
    status = engine.status(DAY1)
    assert status["outcome"] == "MISS"
    assert status["evaluation"]["miss_flag_after"] is True
    assert status["settlement"]["recovery_state"] == "RETRYABLE"
    assert "retry" in settled["next_action"].lower()
    assert engine.status(DAY2)["goal"]["principal_wei"] == "20"


def test_claim_failure_is_distinct_and_preserves_the_entitlement(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 100)
    engine.settle(local_date=DAY1, request_id="settle-1")
    chain.set_mode(claim="failed")

    first = engine.claim(request_id="claim-1")

    assert first["claims"][0]["state"] == "FAILED"
    assert first["claims"][0]["reason"] == "TRANSFER_REVERTED"
    assert [claim["amount_wei"] for claim in first["outstanding"]] == ["10"]
    assert engine.status(DAY1)["settlement"]["state"] == "CONFIRMED"

    chain.set_mode(claim="confirmed")
    retried = engine.claim(request_id="claim-2")

    assert retried["claims"][0]["state"] == "CONFIRMED"
    assert retried["outstanding"] == []


def _structured(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def test_repeated_mcp_settle_and_claim_requests_do_not_move_value_twice(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 100)

    async def journey() -> None:
        server = build_server(engine)
        first = _structured(
            await server.call_tool(
                "settle", {"local_date": DAY1, "request_id": "settle-a"}
            )
        )
        second = _structured(
            await server.call_tool(
                "settle", {"local_date": DAY1, "request_id": "settle-b"}
            )
        )
        assert first["settlement"]["state"] == "CONFIRMED"
        assert second["settlement"]["state"] == "CONFIRMED"
        assert second["settlement"]["attempts"] == 1
        assert len(second["claims"]) == 1

        claimed_a = _structured(
            await server.call_tool("claim", {"request_id": "claim-a"})
        )
        claimed_b = _structured(
            await server.call_tool("claim", {"request_id": "claim-b"})
        )
        assert claimed_a["outstanding"] == []
        assert claimed_b["outstanding"] == []
        assert len(claimed_a["claims"]) == 1
        assert claimed_a["claims"][0]["state"] == "CONFIRMED"

    asyncio.run(journey())
    with engine.repo.transaction() as conn:
        claim_count = conn.execute("SELECT COUNT(*) AS value FROM claims").fetchone()[
            "value"
        ]
        attempts = conn.execute(
            "SELECT attempts FROM chain_actions WHERE operation_key = ?",
            ("claim:claim:1:refund",),
        ).fetchone()["attempts"]
    assert claim_count == 1
    assert attempts == 1
