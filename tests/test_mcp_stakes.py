from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]


def _structured(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def _text(result) -> str:
    return " ".join(block.text for block in result.content if block.type == "text")


def _env(tmp_path: Path) -> tuple[dict, Path, Path]:
    clock = tmp_path / "clock.txt"
    clock.write_text("2026-11-18T10:00:00+08:00", encoding="utf-8")
    coros = tmp_path / "coros.json"
    coros.write_text("[]", encoding="utf-8")
    chain = tmp_path / "chain.json"
    chain.write_text("{}", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "BOS_DB": str(tmp_path / "mcp-stakes.sqlite3"),
            "BOS_CLOCK_FILE": str(clock),
            "BOS_COROS_FIXTURE": str(coros),
            "BOS_CHAIN_STATE": str(chain),
        }
    )
    return env, clock, chain


def _params(env: dict) -> StdioServerParameters:
    return StdioServerParameters(
        command=str(ROOT / ".venv" / "bin" / "python"),
        args=["-m", "behaviour_os"],
        env=env,
        cwd=str(ROOT),
    )


def _deposit(
    chain_path: Path,
    nonce: int,
    amount: int,
    tx_hash: str,
    state: str = "CONFIRMED",
    at: str = "2026-11-18T03:00:00.000000Z",
) -> None:
    data = json.loads(chain_path.read_text(encoding="utf-8") or "{}")
    data.setdefault("deposits", {})[str(nonce)] = {
        "round_nonce": nonce,
        "amount_wei": str(amount),
        "tx_hash": tx_hash,
        "state": state,
        "at": at,
    }
    chain_path.write_text(json.dumps(data), encoding="utf-8")


def _set_modes(chain_path: Path, settlement: str | None = None, claim: str | None = None) -> None:
    data = json.loads(chain_path.read_text(encoding="utf-8") or "{}")
    if settlement is not None:
        data["settlement_mode"] = settlement
    if claim is not None:
        data["claim_mode"] = claim
    chain_path.write_text(json.dumps(data), encoding="utf-8")


async def _journey(tmp_path: Path) -> None:
    env, clock, chain_path = _env(tmp_path)
    async with stdio_client(_params(env)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            assert {"place_stake", "settle", "claim"} <= names
            assert not ({"sign_transaction", "transfer", "withdraw"} & names)
            schemas = {tool.name: tool.input_schema for tool in listed.tools}
            assert "outcome" not in schemas["settle"]["properties"]
            assert "payee" not in schemas["claim"]["properties"]
            assert "recipient" not in schemas["claim"]["properties"]

            setup = _structured(
                await session.call_tool(
                    "set_target",
                    {"target": 100, "base_stake_wei": 100, "request_id": "setup"},
                )
            )
            assert setup["ok"] is True

            quote = _structured(
                await session.call_tool(
                    "place_stake", {"local_date": "2026-11-18", "request_id": "q1"}
                )
            )
            assert quote["quote_wei"] == "100"
            assert quote["intent"]["signed"] is False
            assert quote["coverage"]["state"] == "UNFUNDED"
            _deposit(chain_path, quote["round"]["nonce"], 100, "0xdep18")

            funded = _structured(
                await session.call_tool(
                    "place_stake",
                    {
                        "local_date": "2026-11-18",
                        "request_id": "q2",
                        "tx_hash": "0xdep18",
                    },
                )
            )
            assert funded["coverage"]["state"] == "FUNDED"
            assert funded["coverage"]["principal_wei"] == "100"
            assert funded["coverage"]["funded_at"] == "2026-11-18T03:00:00.000000Z"

            await session.call_tool(
                "check_in",
                {"local_date": "2026-11-18", "steps": 150, "request_id": "ci"},
            )
            clock.write_text("2026-11-19T00:01:00+08:00", encoding="utf-8")

            open_day = _structured(
                await session.call_tool(
                    "settle", {"local_date": "2026-11-19", "request_id": "early"}
                )
            )
            assert open_day["ok"] is False
            assert open_day["error"]["code"] == "DAY_NOT_CLOSED"

            chosen_outcome = await session.call_tool(
                "settle",
                {
                    "local_date": "2026-11-18",
                    "request_id": "chosen",
                    "outcome": "MISS",
                },
            )
            assert chosen_outcome.is_error is True
            assert "outcome" in _text(chosen_outcome)

            settled = _structured(
                await session.call_tool(
                    "settle", {"local_date": "2026-11-18", "request_id": "s1"}
                )
            )
            assert settled["outcome"] == "HIT"
            assert settled["settlement"]["state"] == "CONFIRMED"
            assert settled["claims"][0]["state"] == "OUTSTANDING"

            arbitrary_payee = await session.call_tool(
                "claim",
                {"request_id": "c-x", "payee": "0xAttacker"},
            )
            assert arbitrary_payee.is_error is True
            assert "payee" in _text(arbitrary_payee)

            claimed = _structured(
                await session.call_tool("claim", {"request_id": "c1"})
            )
            assert claimed["claims"][0]["state"] == "CONFIRMED"
            assert claimed["outstanding"] == []

            rendered = json.dumps(
                [setup, quote, funded, settled, claimed], sort_keys=True
            ).lower()
            for forbidden in ("token", "secret", "private_key", "bearer"):
                assert forbidden not in rendered


async def _uncertain_and_failed(tmp_path: Path) -> None:
    env, clock, chain_path = _env(tmp_path)
    async with stdio_client(_params(env)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool(
                "set_target",
                {"target": 100, "base_stake_wei": 100, "request_id": "setup"},
            )
            quote = _structured(
                await session.call_tool(
                    "place_stake", {"local_date": "2026-11-18", "request_id": "q1"}
                )
            )
            _deposit(chain_path, quote["round"]["nonce"], 100, "0xdep18")
            await session.call_tool(
                "place_stake",
                {
                    "local_date": "2026-11-18",
                    "request_id": "q2",
                    "tx_hash": "0xdep18",
                },
            )
            await session.call_tool(
                "check_in",
                {"local_date": "2026-11-18", "steps": 150, "request_id": "ci"},
            )
            clock.write_text("2026-11-19T00:01:00+08:00", encoding="utf-8")
            queued = _structured(
                await session.call_tool("status", {"local_date": "2026-11-18"})
            )
            assert queued["settlement"]["state"] == "QUEUED"

            _set_modes(chain_path, settlement="submitted")
            submitted = _structured(
                await session.call_tool(
                    "settle", {"local_date": "2026-11-18", "request_id": "s0"}
                )
            )
            assert submitted["settlement"]["state"] == "SUBMITTED"

            _set_modes(chain_path, settlement="uncertain")
            uncertain = _structured(
                await session.call_tool(
                    "settle", {"local_date": "2026-11-18", "request_id": "s1"}
                )
            )
            assert uncertain["settlement"]["state"] == "UNCERTAIN"
            assert uncertain["claims"] == []

            _set_modes(chain_path, settlement="confirmed")
            retried = _structured(
                await session.call_tool(
                    "settle", {"local_date": "2026-11-18", "request_id": "s2"}
                )
            )
            assert retried["settlement"]["state"] == "CONFIRMED"
            assert retried["claims"][0]["state"] == "OUTSTANDING"

            _set_modes(chain_path, claim="failed")
            failed = _structured(
                await session.call_tool("claim", {"request_id": "c1"})
            )
            assert failed["claims"][0]["state"] == "FAILED"
            assert failed["outstanding"][0]["claim_id"] == failed["claims"][0]["claim_id"]

            _set_modes(chain_path, claim="confirmed")
            recovered = _structured(
                await session.call_tool("claim", {"request_id": "c2"})
            )
            assert recovered["claims"][0]["state"] == "CONFIRMED"

            clock.write_text("2026-11-20T00:01:00+08:00", encoding="utf-8")
            unfunded = _structured(
                await session.call_tool(
                    "settle", {"local_date": "2026-11-19", "request_id": "s3"}
                )
            )
            assert unfunded["ok"] is False
            assert unfunded["error"]["code"] == "NO_FUNDED_ROUND"


def test_mcp_stake_settle_claim_command_restrictions(tmp_path):
    asyncio.run(_journey(tmp_path))


def test_mcp_exposes_uncertain_settlement_and_failed_claim_states(tmp_path):
    asyncio.run(_uncertain_and_failed(tmp_path))
