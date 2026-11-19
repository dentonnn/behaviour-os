from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from behaviour_os.engine import Engine
from behaviour_os.errors import DomainError, OperationalBlocker
from behaviour_os.ports import (
    EmptyCorosPort,
    FakeChainPort,
    FileClock,
    FileCorosPort,
    NullNotifier,
    SystemClock,
)


# Strict at the MCP boundary: lax pydantic coercion turns booleans into 0/1 before the
# engine's integer validation can see them, so the schema must refuse them outright.
StrictInt = Annotated[int, Field(strict=True)]


def build_server(engine: Engine) -> MCPServer:
    server = MCPServer("behaviour-os")

    def guarded(action):
        try:
            return action()
        except (DomainError, OperationalBlocker) as exc:
            return {
                "ok": False,
                "error": {"code": exc.code, "message": exc.message},
            }

    @server.tool(structured_output=True)
    def set_target(
        target: StrictInt, request_id: str, base_stake_wei: StrictInt | None = None
    ) -> dict[str, Any]:
        """Configure the daily steps target and integer-wei base stake."""
        return guarded(
            lambda: engine.set_target(
                target=target,
                base_stake_wei=base_stake_wei,
                request_id=request_id,
            )
        )

    @server.tool(structured_output=True)
    def check_in(local_date: str, steps: StrictInt, request_id: str) -> dict[str, Any]:
        """Record a manual fallback steps check-in for today."""
        return guarded(
            lambda: engine.check_in(
                local_date=local_date, steps=steps, request_id=request_id
            )
        )

    @server.tool(structured_output=True)
    def check(refresh: bool = False) -> dict[str, Any]:
        """Show today's steps, source, gap, cutoff and UNFUNDED coverage."""
        return guarded(lambda: engine.check(refresh=refresh))

    @server.tool(structured_output=True)
    def status(local_date: str | None = None) -> dict[str, Any]:
        """Show a day's commitment, outcome, streak and coverage."""
        return guarded(lambda: engine.status(local_date=local_date))

    @server.tool(structured_output=True)
    def history(
        from_date: str,
        to_date: str,
        cursor: str | None = None,
        page_size: StrictInt = 50,
    ) -> dict[str, Any]:
        """Page through commitments, observations and frozen outcomes."""
        return guarded(
            lambda: engine.history(
                from_date=from_date,
                to_date=to_date,
                cursor=cursor,
                page_size=page_size,
            )
        )

    return server


def build_engine_from_environment() -> Engine:
    db_path = Path(
        os.environ.get(
            "BOS_DB",
            str(Path.home() / ".behaviour-os" / "behaviour.sqlite3"),
        )
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)

    clock_path = os.environ.get("BOS_CLOCK_FILE")
    clock = FileClock(clock_path) if clock_path else SystemClock()

    coros_path = os.environ.get("BOS_COROS_FIXTURE")
    coros = FileCorosPort(coros_path) if coros_path else EmptyCorosPort()

    chain_path = os.environ.get("BOS_CHAIN_STATE")
    chain = FakeChainPort(path=chain_path) if chain_path else FakeChainPort()

    return Engine(
        db_path=db_path,
        clock=clock,
        coros=coros,
        chain=chain,
        notifier=NullNotifier(),
    )


def main() -> None:
    build_server(build_engine_from_environment()).run()
