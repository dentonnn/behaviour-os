from __future__ import annotations

from datetime import datetime

import pytest

from behaviour_os.anvil_chain import (
    ANVIL_ACCOUNTS,
    deploy_vault,
    load_vault_artifact,
)
from behaviour_os.errors import DomainError
from tests.anvil_support import PROJECT_ROOT, anvil_node, foundry_tool, rpc_call
from tests.support import FakeCorosPort, MutableClock, at, make_engine

DAY1 = "2030-01-01"
DAY2 = "2030-01-02"
DAY3 = "2030-01-03"


@pytest.fixture
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


@pytest.fixture
def engine_and_port(chain_env, tmp_path):
    url, abi, bytecode = chain_env
    depositor, depositor_key = ANVIL_ACCOUNTS[0]
    _, settler_key = ANVIL_ACCOUNTS[1]
    _, deployer_key = ANVIL_ACCOUNTS[3]
    port = deploy_vault(
        url,
        depositor=depositor,
        payee=depositor,
        settler_key=settler_key,
        depositor_key=depositor_key,
        deployer_key=deployer_key,
        abi=abi,
        bytecode=bytecode,
        confirmations=1,
    )
    clock = MutableClock(at(2030, 1, 1, 10, 0))
    engine = make_engine(tmp_path, clock, chain=port, coros=FakeCorosPort())
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    return url, engine, port, clock


def _set_chain_time(url: str, instant: datetime) -> None:
    rpc_call(url, "evm_setNextBlockTimestamp", [int(instant.timestamp())])


def _balance(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getBalance", [address, "latest"]), 16)


def _fund(engine, port, url, day: str, instant: datetime, request_prefix: str) -> dict:
    quote = engine.place_stake(local_date=day, request_id=f"{request_prefix}-quote")
    assert quote["intent"]["signed"] is False
    _set_chain_time(url, instant)
    tx_hash = port.send_deposit(quote["round"]["nonce"], int(quote["quote_wei"]))
    confirmed = engine.place_stake(
        local_date=day, request_id=f"{request_prefix}-confirm", tx_hash=tx_hash
    )
    assert confirmed["coverage"]["state"] == "FUNDED"
    return quote


def _close_day(engine, clock, day: str, next_day: datetime) -> None:
    clock.set(next_day)
    engine.status(day)


def test_engine_walkthrough_hit_claim_miss_pot_void_claim(engine_and_port):
    url, engine, port, clock = engine_and_port
    payee = port.identity()["payee"]
    assert port.identity()["chain_id"] == "31337"

    # Day 1: deposit, HIT, pull-claim and withdrawal to the fixed wallet.
    quote1 = _fund(engine, port, url, DAY1, at(2030, 1, 1, 12), "d1")
    assert quote1["quote_wei"] == "10"
    engine.check_in(local_date=DAY1, steps=100, request_id="ci-1")
    _close_day(engine, clock, DAY1, at(2030, 1, 2, 0, 1))

    settled1 = engine.settle(local_date=DAY1, request_id="settle-1")
    assert settled1["outcome"] == "HIT"
    assert settled1["settlement"]["state"] == "CONFIRMED"
    assert [claim["state"] for claim in settled1["claims"]] == ["OUTSTANDING"]
    accounting = port.accounting()
    assert accounting["open_principal_wei"] == "0"
    assert accounting["outstanding_claims_wei"] == "10"
    assert accounting["balance_wei"] == "10"

    claim_before = _balance(url, payee)
    claimed1 = engine.claim(request_id="claim-1")
    assert claimed1["outstanding"] == []
    assert _balance(url, payee) - claim_before == 10
    assert port.accounting()["outstanding_claims_wei"] == "0"

    # Day 2: next stake is still base (a HIT cleared doubling), MISS credits pot.
    quote2 = _fund(engine, port, url, DAY2, at(2030, 1, 2, 12), "d2")
    assert quote2["quote_wei"] == "10"
    engine.check_in(local_date=DAY2, steps=0, request_id="ci-2")
    _close_day(engine, clock, DAY2, at(2030, 1, 3, 0, 1))

    settled2 = engine.settle(local_date=DAY2, request_id="settle-2")
    assert settled2["outcome"] == "MISS"
    assert settled2["claims"] == []
    accounting = port.accounting()
    assert accounting["unallocated_pot_wei"] == "10"
    assert accounting["outstanding_claims_wei"] == "0"
    assert accounting["balance_wei"] == "10"

    # Day 3: doubling applies, no observation means VOID and a full refund claim.
    quote3 = _fund(engine, port, url, DAY3, at(2030, 1, 3, 12), "d3")
    assert quote3["quote_wei"] == "20"
    _close_day(engine, clock, DAY3, at(2030, 1, 4, 0, 1))

    settled3 = engine.settle(local_date=DAY3, request_id="settle-3")
    assert settled3["outcome"] == "VOID"
    assert settled3["claims"][0]["amount_wei"] == "20"
    accounting = port.accounting()
    assert accounting["unallocated_pot_wei"] == "10"
    assert accounting["outstanding_claims_wei"] == "20"
    assert accounting["balance_wei"] == "30"
    assert accounting["surplus_wei"] == "0"

    claim_before = _balance(url, payee)
    claimed3 = engine.claim(request_id="claim-3")
    assert claimed3["outstanding"] == []
    assert _balance(url, payee) - claim_before == 20
    accounting = port.accounting()
    assert accounting["unallocated_pot_wei"] == "10"
    assert accounting["outstanding_claims_wei"] == "0"
    assert accounting["balance_wei"] == "10"
    assert accounting["balance_wei"] == accounting["unallocated_pot_wei"]


def test_engine_rejects_deposit_that_does_not_match_the_quote(engine_and_port):
    url, engine, port, clock = engine_and_port

    quote = engine.place_stake(local_date=DAY1, request_id="quote")
    _set_chain_time(url, at(2030, 1, 1, 12))
    tx_hash = port.send_deposit(quote["round"]["nonce"], 5)
    confirmed = engine.place_stake(
        local_date=DAY1, request_id="confirm", tx_hash=tx_hash
    )

    assert confirmed["coverage"]["state"] == "MISMATCH"
    assert confirmed["coverage"]["reconciliation"]["expected_wei"] == "10"
    assert confirmed["coverage"]["reconciliation"]["observed_wei"] == "5"

    clock.set(at(2030, 1, 2, 0, 1))
    with pytest.raises(DomainError) as raised:
        engine.settle(local_date=DAY1, request_id="settle")
    assert raised.value.code == "FUNDING_MISMATCH"
    assert port.accounting()["open_principal_wei"] == "5"


def _structured(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    import json

    return json.loads(result.content[0].text)


def test_mcp_tool_boundary_walkthrough_through_anvil(engine_and_port):
    import asyncio

    from behaviour_os.mcp_server import build_server

    url, engine, port, clock = engine_and_port
    payee = port.identity()["payee"]

    async def journey() -> None:
        server = build_server(engine)
        quote = _structured(
            await server.call_tool(
                "place_stake", {"local_date": DAY1, "request_id": "mcp-quote"}
            )
        )
        assert quote["intent"]["signed"] is False
        _set_chain_time(url, at(2030, 1, 1, 12))
        tx_hash = port.send_deposit(quote["round"]["nonce"], int(quote["quote_wei"]))
        funded = _structured(
            await server.call_tool(
                "place_stake",
                {
                    "local_date": DAY1,
                    "request_id": "mcp-confirm",
                    "tx_hash": tx_hash,
                },
            )
        )
        assert funded["coverage"]["state"] == "FUNDED"

        await server.call_tool(
            "check_in", {"local_date": DAY1, "steps": 250, "request_id": "mcp-ci"}
        )
        clock.set(at(2030, 1, 2, 0, 1))
        settled = _structured(
            await server.call_tool("settle", {"local_date": DAY1, "request_id": "mcp-s"})
        )
        assert settled["outcome"] == "HIT"
        assert settled["claims"][0]["state"] == "OUTSTANDING"

        claim_before = _balance(url, payee)
        claimed = _structured(
            await server.call_tool("claim", {"request_id": "mcp-c"})
        )
        assert claimed["outstanding"] == []
        assert _balance(url, payee) - claim_before == 10

    asyncio.run(journey())
