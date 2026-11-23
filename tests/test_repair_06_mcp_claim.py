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


def _engine_with_pending_claim(tmp_path):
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
        result = {
            "kind": "CLAIM",
            "operation_key": operation_key,
            "claim_id": claim_id,
            "payee": claim["payee"],
            "amount_wei": claim["amount_wei"],
            "state": "PENDING",
            "reason": "AWAITING_CONFIRMATIONS",
            "tx_hash": "0xpendingclaim",
            "nonce": 7,
            "chain_id": "31337",
            "block_number": 3,
            "block_hash": "0xpendingblock",
            "confirmations": 1,
            "receipt": {
                "transactionHash": "0xpendingclaim",
                "blockNumber": "0x3",
                "blockHash": "0xpendingblock",
                "status": "0x1",
                "from": "0x0000000000000000000000000000000000000002",
                "to": "0x0000000000000000000000000000000000000003",
            },
        }
        conn.execute(
            "UPDATE claims SET state = 'PENDING', tx_hash = ?, updated_at = ?"
            " WHERE claim_id = ?",
            ("0xpendingclaim", utc_iso(clock.now()), claim_id),
        )
        conn.execute(
            "UPDATE chain_actions SET state = 'PENDING', tx_hash = ?, attempts = 1,"
            " receipt_json = ?, updated_at = ? WHERE operation_key = ?",
            (
                "0xpendingclaim",
                json.dumps(result, sort_keys=True),
                utc_iso(clock.now()),
                operation_key,
            ),
        )
        return engine, chain, claim_id, operation_key


def _structured(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def test_pending_claim_view_exposes_recovery_evidence(tmp_path):
    engine, chain, claim_id, operation_key = _engine_with_pending_claim(tmp_path)

    status = engine.status(DAY1)
    claim = next(item for item in status["claims"] if item["claim_id"] == claim_id)

    assert claim["state"] == "PENDING"
    assert claim["recovery_state"] == "AWAITING_CONFIRMATIONS"
    assert claim["operation_key"] == operation_key
    assert claim["tx_hash"] == "0xpendingclaim"
    assert claim["attempts"] == 1
    assert claim["nonce"] == 7
    assert claim["chain_id"] == "31337"
    assert claim["block_number"] == 3
    assert claim["block_hash"] == "0xpendingblock"
    assert claim["confirmations"] == 1
    assert claim["receipt"]["transactionHash"] == "0xpendingclaim"
    assert claim["receipt"]["blockHash"] == "0xpendingblock"

    history = engine.history(DAY1, DAY1)
    record_claim = next(
        item for item in history["records"][0]["claims"] if item["claim_id"] == claim_id
    )
    assert record_claim["attempts"] == 1
    assert record_claim["receipt"]["transactionHash"] == "0xpendingclaim"

    rendered = json.dumps(status, sort_keys=True).lower()
    rendered += json.dumps(history, sort_keys=True).lower()
    assert "private_key" not in rendered


def test_mcp_claim_retries_a_stored_pending_claim(tmp_path):
    engine, chain, claim_id, operation_key = _engine_with_pending_claim(tmp_path)

    async def journey() -> dict:
        server = build_server(engine)
        return _structured(
            await server.call_tool("claim", {"request_id": "retry-pending"})
        )

    response = asyncio.run(journey())

    assert response["ok"] is True
    assert response["attempted"], "the PENDING claim was never retried"
    claim = next(item for item in response["claims"] if item["claim_id"] == claim_id)
    assert claim["state"] == "CONFIRMED"
    assert claim["recovery_state"] == "CONFIRMED"
    assert response["outstanding"] == []
    with engine.repo.transaction() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS value FROM claims WHERE claim_id = ?", (claim_id,)
        ).fetchone()["value"]
        action = conn.execute(
            "SELECT state, attempts FROM chain_actions WHERE operation_key = ?",
            (operation_key,),
        ).fetchone()
    assert count == 1
    assert action["state"] == "CONFIRMED"
    assert action["attempts"] == 2
    assert chain._state["actions"][operation_key]["state"] == "CONFIRMED"
