from __future__ import annotations

import asyncio
import json

import anyio
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from behaviour_os.coros_adapter import CorosAdapter, CredentialStore
from behaviour_os.engine import Engine
from behaviour_os.mcp_server import build_server
from behaviour_os.ports import FakeChainPort, NullNotifier
from tests.support import MutableClock, at
from tests.test_coros_adapter import (
    AlwaysUnauthorizedTransport,
    RecordingAuthenticator,
    RecordingTransport,
)


def _engine(tmp_path, clock, transport, authenticator=None) -> Engine:
    adapter = CorosAdapter(
        transport=transport,
        credentials=CredentialStore("access-1", "refresh-1"),
        authenticator=authenticator or RecordingAuthenticator(),
        clock=clock,
        sleep=lambda _seconds: None,
    )
    return Engine(
        db_path=tmp_path / "mcp-coros.sqlite3",
        clock=clock,
        coros=adapter,
        chain=FakeChainPort(),
        notifier=NullNotifier(),
    )


async def _journey(engine: Engine, clock: MutableClock) -> None:
    server = build_server(engine)
    lowlevel = server._lowlevel_server
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                lowlevel.run,
                server_read,
                server_write,
                lowlevel.create_initialization_options(),
            )
            async with ClientSession(client_read, client_write) as session:
                await session.initialize()

                await session.call_tool(
                    "set_target",
                    {"target": 10_000, "base_stake_wei": 100, "request_id": "setup"},
                )

                checked = (
                    await session.call_tool("check", {"refresh": True})
                ).structured_content

                assert checked["steps"] == 0
                assert checked["source"] == "COROS"
                assert checked["freshness_status"] == "UNVERIFIED"
                assert checked["connectivity"]["state"] == "CONNECTED"
                assert checked["connectivity"]["last_successful_fetch_at"] is not None
                assert "cannot determine MISS" in checked["precedence"]["explanation"]

                clock.set(at(2026, 3, 16, 0, 1))
                frozen = (
                    await session.call_tool(
                        "status", {"local_date": "2026-03-15"}
                    )
                ).structured_content

                assert frozen["outcome"] == "VOID"
                assert (
                    frozen["evaluation"]["absence_reason"]
                    == "COROS_FRESHNESS_UNVERIFIED"
                )

                rendered = json.dumps([checked, frozen], sort_keys=True).lower()
                for forbidden in (
                    "access-1",
                    "refresh-1",
                    "token",
                    "bearer",
                    "calorie",
                    "exercise",
                    "stress",
                ):
                    assert forbidden not in rendered

            tg.cancel_scope.cancel()


def test_mcp_check_reports_freshness_gated_coros_progress(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    engine = _engine(tmp_path, clock, RecordingTransport())

    asyncio.run(_journey(engine, clock))


async def _disconnected_journey(engine: Engine) -> None:
    server = build_server(engine)
    lowlevel = server._lowlevel_server
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                lowlevel.run,
                server_read,
                server_write,
                lowlevel.create_initialization_options(),
            )
            async with ClientSession(client_read, client_write) as session:
                await session.initialize()
                await session.call_tool(
                    "set_target",
                    {"target": 10_000, "base_stake_wei": 100, "request_id": "setup"},
                )
                checked = (
                    await session.call_tool("check", {"refresh": True})
                ).structured_content

                assert checked["steps"] is None
                assert checked["gap"] is None
                assert checked["connectivity"]["state"] == "DISCONNECTED"
                assert checked["connectivity"]["reason"] == "REFRESH_FAILED"
                assert (
                    "opencode mcp auth coros"
                    in checked["connectivity"]["reconnect"]
                )

            tg.cancel_scope.cancel()


def test_mcp_check_surfaces_disconnection_without_inventing_zero(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    engine = _engine(
        tmp_path,
        clock,
        AlwaysUnauthorizedTransport(),
        RecordingAuthenticator(fail=True),
    )

    asyncio.run(_disconnected_journey(engine))
