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


def _server_env(tmp_path: Path) -> tuple[dict, Path]:
    clock = tmp_path / "clock.txt"
    clock.write_text("2026-11-18T10:00:00+08:00", encoding="utf-8")
    coros = tmp_path / "coros.json"
    coros.write_text("[]", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "BOS_DB": str(tmp_path / "mcp.sqlite3"),
            "BOS_CLOCK_FILE": str(clock),
            "BOS_COROS_FIXTURE": str(coros),
        }
    )
    return env, clock


async def _journey(tmp_path: Path) -> None:
    env, clock = _server_env(tmp_path)
    params = StdioServerParameters(
        command=str(ROOT / ".venv" / "bin" / "python"),
        args=["-m", "behaviour_os"],
        env=env,
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            listed = await session.list_tools()
            assert {tool.name for tool in listed.tools} == {
                "set_target",
                "check_in",
                "check",
                "status",
                "history",
                "place_stake",
                "settle",
                "claim",
            }

            setup = _structured(
                await session.call_tool(
                    "set_target",
                    {
                        "target": 10_000,
                        "base_stake_wei": 100,
                        "request_id": "mcp-setup-1",
                    },
                )
            )
            assert setup["ok"] is True
            assert setup["effective_date"] == "2026-11-18"

            manual = _structured(
                await session.call_tool(
                    "check_in",
                    {
                        "local_date": "2026-11-18",
                        "steps": 10_000,
                        "request_id": "mcp-checkin-1",
                    },
                )
            )
            assert manual["source"] == "MANUAL"
            assert manual["eligible_for_selection"] is True

            today = _structured(await session.call_tool("check", {"refresh": True}))
            assert today["steps"] == 10_000
            assert today["coverage"]["state"] == "UNFUNDED"

            clock.write_text("2026-11-19T00:01:00+08:00", encoding="utf-8")
            frozen = _structured(
                await session.call_tool("status", {"local_date": "2026-11-18"})
            )
            assert frozen["outcome"] == "HIT"
            assert frozen["coverage"]["state"] == "UNFUNDED"
            assert frozen["coverage"]["principal_wei"] == "0"

            replay = _structured(
                await session.call_tool(
                    "set_target",
                    {
                        "target": 10_000,
                        "base_stake_wei": 100,
                        "request_id": "mcp-setup-1",
                    },
                )
            )
            assert replay == setup

            conflict = _structured(
                await session.call_tool(
                    "set_target",
                    {
                        "target": 20_000,
                        "base_stake_wei": 100,
                        "request_id": "mcp-setup-1",
                    },
                )
            )
            assert conflict["ok"] is False
            assert conflict["error"]["code"] == "REQUEST_ID_CONFLICT"

            history = _structured(
                await session.call_tool(
                    "history", {"from_date": "2026-11-18", "to_date": "2026-11-19"}
                )
            )
            assert [record["local_date"] for record in history["records"]] == [
                "2026-11-18",
                "2026-11-19",
            ]
            assert history["records"][0]["outcome"] == "HIT"

            rendered = json.dumps(
                [setup, manual, today, frozen, replay, history], sort_keys=True
            ).lower()
            for forbidden in ("token", "secret", "private_key", "bearer"):
                assert forbidden not in rendered


def _text(result) -> str:
    return " ".join(block.text for block in result.content if block.type == "text")


def _declares_integer(schema: dict) -> bool:
    if schema.get("type") == "integer":
        return True
    return {"type": "integer"} in schema.get("anyOf", [])


async def _coercion_journey(tmp_path: Path) -> None:
    env, _ = _server_env(tmp_path)
    params = StdioServerParameters(
        command=str(ROOT / ".venv" / "bin" / "python"),
        args=["-m", "behaviour_os"],
        env=env,
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            listed = await session.list_tools()
            schemas = {tool.name: tool.input_schema for tool in listed.tools}
            assert _declares_integer(schemas["set_target"]["properties"]["target"])
            assert _declares_integer(schemas["set_target"]["properties"]["base_stake_wei"])
            assert _declares_integer(schemas["check_in"]["properties"]["steps"])
            assert _declares_integer(schemas["history"]["properties"]["page_size"])

            for field, arguments in (
                (
                    "target",
                    {
                        "target": True,
                        "base_stake_wei": 100,
                        "request_id": "coerce-target",
                    },
                ),
                (
                    "base_stake_wei",
                    {
                        "target": 10_000,
                        "base_stake_wei": True,
                        "request_id": "coerce-stake",
                    },
                ),
            ):
                rejected = await session.call_tool("set_target", arguments)
                assert rejected.is_error is True
                assert field in _text(rejected)
                assert "valid integer" in _text(rejected)

            unconfigured = _structured(await session.call_tool("status", {}))
            assert unconfigured["ok"] is False
            assert unconfigured["error"]["code"] == "SETUP_REQUIRED"

            setup = _structured(
                await session.call_tool(
                    "set_target",
                    {
                        "target": 10_000,
                        "base_stake_wei": 100,
                        "request_id": "mcp-setup-coercion",
                    },
                )
            )
            assert setup["ok"] is True

            rejected = await session.call_tool(
                "check_in",
                {
                    "local_date": "2026-11-18",
                    "steps": True,
                    "request_id": "coerce-steps",
                },
            )
            assert rejected.is_error is True
            assert "steps" in _text(rejected)
            assert "valid integer" in _text(rejected)

            rejected = await session.call_tool(
                "history",
                {
                    "from_date": "2026-11-18",
                    "to_date": "2026-11-18",
                    "page_size": True,
                },
            )
            assert rejected.is_error is True
            assert "page_size" in _text(rejected)
            assert "valid integer" in _text(rejected)

            untouched = _structured(await session.call_tool("check", {}))
            assert untouched["steps"] is None
            assert untouched["target"] == 10_000


def test_mcp_rejects_boolean_integers_instead_of_coercing_them(tmp_path):
    asyncio.run(_coercion_journey(tmp_path))


def test_mcp_transport_runs_the_bounded_daily_journey(tmp_path):
    asyncio.run(_journey(tmp_path))
