"""REFACTOR-06 finding 5: the MCP claim view must expose operator stops.

The r6 claim query selected only a fixed list of retryable states, so a claim
whose action reached REORG_REVERTED/REORG_LOST (recovery_state OPERATOR_REVIEW)
was hidden and the tool reported "There are no outstanding claims". Views
reflect core states verbatim and never filter them ad hoc.
"""

from __future__ import annotations

import asyncio
import json

from behaviour_os.mcp_server import build_server
from behaviour_os.ports import FakeChainPort
from behaviour_os.timeutil import utc_iso
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"
DAY1 = "2026-11-18"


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


def _engine_with_operator_stop(tmp_path, state: str):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, DAY1, 100)
    settled = engine.settle(local_date=DAY1, request_id="settle-1")
    claim_id = settled["claims"][0]["claim_id"]
    with engine.repo.transaction() as conn:
        claim = conn.execute(
            "SELECT * FROM claims WHERE claim_id = ?", (claim_id,)
        ).fetchone()
        operation_key = claim["operation_key"]
        reason = state
        result = {
            "kind": "CLAIM",
            "operation_key": operation_key,
            "claim_id": claim_id,
            "payee": claim["payee"],
            "amount_wei": claim["amount_wei"],
            "state": state,
            "reason": reason,
            "tx_hash": "0xoperatorstop",
            "nonce": 7,
            "chain_id": "31337",
            "block_number": 3,
            "block_hash": "0xoperatorblock",
            "confirmations": 1,
            "receipt": {
                "transactionHash": "0xoperatorstop",
                "blockNumber": "0x3",
                "blockHash": "0xoperatorblock",
                "status": "0x1",
                "from": "0x0000000000000000000000000000000000000002",
                "to": "0x0000000000000000000000000000000000000003",
            },
        }
        conn.execute(
            "UPDATE claims SET state = ?, tx_hash = ?, updated_at = ?"
            " WHERE claim_id = ?",
            (state, "0xoperatorstop", utc_iso(clock.now()), claim_id),
        )
        conn.execute(
            "UPDATE chain_actions SET state = ?, tx_hash = ?, attempts = 1,"
            " receipt_json = ?, updated_at = ? WHERE operation_key = ?",
            (
                state,
                "0xoperatorstop",
                json.dumps(result, sort_keys=True),
                utc_iso(clock.now()),
                operation_key,
            ),
        )
    return engine, claim_id, operation_key


def _structured(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def test_mcp_claim_exposes_a_reverted_operator_stop(tmp_path):
    engine, claim_id, operation_key = _engine_with_operator_stop(
        tmp_path, "REORG_REVERTED"
    )

    async def journey() -> dict:
        server = build_server(engine)
        return _structured(await server.call_tool("claim", {"request_id": "claim-1"}))

    response = asyncio.run(journey())

    assert response["ok"] is True
    assert response["outstanding"], "the operator stop was hidden as 'no claims'"
    claim = next(item for item in response["outstanding"] if item["claim_id"] == claim_id)
    assert claim["state"] == "REORG_REVERTED"
    assert claim["recovery_state"] == "OPERATOR_REVIEW"
    assert "operator" in response["next_action"].lower()
    rendered = json.dumps(response, sort_keys=True).lower()
    assert "no outstanding claims" not in rendered


def test_mcp_claim_exposes_a_lost_operator_stop(tmp_path):
    engine, claim_id, _operation_key = _engine_with_operator_stop(
        tmp_path, "REORG_LOST"
    )

    async def journey() -> dict:
        server = build_server(engine)
        return _structured(await server.call_tool("claim", {"request_id": "claim-1"}))

    response = asyncio.run(journey())
    claim = next(item for item in response["outstanding"] if item["claim_id"] == claim_id)
    assert claim["recovery_state"] == "OPERATOR_REVIEW"
    assert response["outstanding"]


def test_status_view_reflects_a_reverted_stop_verbatim(tmp_path):
    engine, claim_id, _operation_key = _engine_with_operator_stop(
        tmp_path, "REORG_REVERTED"
    )
    status = engine.status(DAY1)
    claim = next(item for item in status["claims"] if item["claim_id"] == claim_id)
    assert claim["state"] == "REORG_REVERTED"
    assert claim["recovery_state"] == "OPERATOR_REVIEW"
    assert claim["reason"] == "REORG_REVERTED"
