from __future__ import annotations

import pytest

from behaviour_os.anvil_chain import (
    ANVIL_ACCOUNTS,
    AnvilChainPort,
    deploy_vault,
    load_vault_artifact,
)
from tests.anvil_support import PROJECT_ROOT, anvil_node, foundry_tool, rpc_call


@pytest.fixture(scope="module")
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


@pytest.fixture
def port(chain_env) -> AnvilChainPort:
    url, abi, bytecode = chain_env
    depositor_address, depositor_key = ANVIL_ACCOUNTS[0]
    _, settler_key = ANVIL_ACCOUNTS[1]
    _, deployer_key = ANVIL_ACCOUNTS[3]
    return deploy_vault(
        url,
        depositor=depositor_address,
        payee=depositor_address,
        settler_key=settler_key,
        depositor_key=depositor_key,
        deployer_key=deployer_key,
        abi=abi,
        bytecode=bytecode,
    )


def _balance(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getBalance", [address, "latest"]), 16)


def test_identity_reports_deployed_chain_vault_and_fixed_parties(port, chain_env):
    url, _, _ = chain_env
    identity = port.identity()

    assert identity["chain_id"] == "31337"
    assert identity["vault"].lower() == port.vault.lower()
    assert identity["depositor"].lower() == ANVIL_ACCOUNTS[0][0].lower()
    assert identity["payee"].lower() == ANVIL_ACCOUNTS[0][0].lower()
    assert identity["settler"].lower() == ANVIL_ACCOUNTS[1][0].lower()
    code = rpc_call(url, "eth_getCode", [port.vault, "latest"])
    assert code not in ("0x", "0x0")


def test_prepare_and_observe_deposit_confirms_exact_principal(port):
    intent = port.prepare_deposit(1, 1_234_567_890_123_456_789, port.identity()["depositor"])

    assert intent["kind"] == "UNSIGNED_DEPOSIT"
    assert intent["signed"] is False
    assert intent["to"].lower() == port.vault.lower()
    assert intent["value_wei"] == "1234567890123456789"
    assert intent["data"].startswith("0x")

    tx_hash = port.send_deposit(1, 1_234_567_890_123_456_789)
    observed = port.observe_deposit(1)

    assert observed["state"] == "CONFIRMED"
    assert observed["amount_wei"] == "1234567890123456789"
    assert observed["tx_hash"].lower() == tx_hash.lower()
    assert observed["at"] is not None


def test_hit_settlement_credits_pull_claim_through_the_contract(port, chain_env):
    url, _, _ = chain_env
    port.send_deposit(1, 500)

    result = port.settle("settle:1", 1, "HIT")

    assert result["state"] == "CONFIRMED"
    assert result["outcome"] == "HIT"
    assert result["claim_id"] == "claim:1:refund"
    assert result["claim_amount_wei"] == "500"
    accounting = port.accounting()
    assert accounting["open_principal_wei"] == "0"
    assert accounting["unallocated_pot_wei"] == "0"
    assert accounting["outstanding_claims_wei"] == "500"
    assert accounting["balance_wei"] == "500"
    assert accounting["surplus_wei"] == "0"
    assert port.action_status("settle:1")["state"] == "CONFIRMED"


def test_miss_settlement_credits_pot_without_a_claim(port):
    port.send_deposit(1, 777)

    result = port.settle("settle:1", 1, "MISS")

    assert result["state"] == "CONFIRMED"
    assert "claim_id" not in result
    assert result["pot_wei"] == "777"
    assert port.pot_wei() == "777"
    assert port.accounting()["outstanding_claims_wei"] == "0"


def test_void_settlement_credits_refund_claim(port):
    port.send_deposit(1, 321)

    result = port.settle("settle:1", 1, "VOID")

    assert result["state"] == "CONFIRMED"
    assert result["claim_amount_wei"] == "321"
    assert port.accounting()["unallocated_pot_wei"] == "0"


def test_unknown_round_and_repeated_settlement_fail_without_value_movement(port):
    unknown = port.settle("settle:99", 99, "HIT")
    assert unknown["state"] == "FAILED"
    assert unknown["reason"] == "UNKNOWN_ROUND"

    port.send_deposit(1, 100)
    first = port.settle("settle:1", 1, "MISS")
    assert first["state"] == "CONFIRMED"

    repeated = port.settle("settle:1-again", 1, "MISS")
    assert repeated["state"] == "FAILED"
    assert repeated["reason"] == "ALREADY_SETTLED"
    assert port.pot_wei() == "100"


def test_claim_rejects_a_wrong_payee_before_sending(port):
    port.send_deposit(1, 100)
    settled = port.settle("settle:1", 1, "HIT")

    result = port.claim(
        "claim:wrong", settled["claim_id"], ANVIL_ACCOUNTS[2][0]
    )

    assert result["state"] == "FAILED"
    assert result["reason"] == "WRONG_PAYEE"
    assert port.accounting()["outstanding_claims_wei"] == "100"


def test_claim_moves_exact_wei_to_the_fixed_payee_and_repeats_are_empty(
    port, chain_env
):
    url, _, _ = chain_env
    payee = port.identity()["payee"]
    port.send_deposit(1, 1_000_000_000_000_000_003)
    settled = port.settle("settle:1", 1, "HIT")
    before = _balance(url, payee)

    claimed = port.claim("claim:1", settled["claim_id"], payee)

    assert claimed["state"] == "CONFIRMED"
    assert claimed["amount_wei"] == "1000000000000000003"
    assert _balance(url, payee) - before == 1_000_000_000_000_000_003
    assert port.accounting()["outstanding_claims_wei"] == "0"

    repeated = port.claim("claim:1-again", settled["claim_id"], payee)
    assert repeated["state"] == "FAILED"
    assert repeated["reason"] == "NO_OUTSTANDING_CLAIM"
    assert _balance(url, payee) - before == 1_000_000_000_000_000_003


def test_settlement_verifies_vault_identity_before_sending(chain_env):
    url, abi, _ = chain_env
    broken = AnvilChainPort(
        rpc_url=url,
        vault=ANVIL_ACCOUNTS[2][0],
        depositor_key=ANVIL_ACCOUNTS[0][1],
        settler_key=ANVIL_ACCOUNTS[1][1],
        payee=ANVIL_ACCOUNTS[0][0],
        abi=abi,
    )

    result = broken.settle("settle:1", 1, "HIT")

    assert result["state"] == "FAILED"
    assert result["reason"] == "VAULT_IDENTITY_MISMATCH"


def test_unsolicited_funds_are_surplus_not_entitlement(port):
    port.send_value(1_500)

    accounting = port.accounting()
    assert accounting["surplus_wei"] == "1500"
    assert accounting["unallocated_pot_wei"] == "0"
    assert accounting["outstanding_claims_wei"] == "0"
