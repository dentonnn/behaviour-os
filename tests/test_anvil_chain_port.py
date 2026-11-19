from __future__ import annotations

import time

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
        confirmations=1,
    )


def _balance(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getBalance", [address, "latest"]), 16)


def _nonce(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getTransactionCount", [address, "latest"]), 16)


def _await_receipt(url: str, tx_hash: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        receipt = rpc_call(url, "eth_getTransactionReceipt", [tx_hash])
        if receipt is not None:
            assert int(receipt["status"], 16) == 1, (
                f"transaction {tx_hash} was mined but reverted"
            )
            return receipt
        time.sleep(0.02)
    pytest.fail(f"transaction {tx_hash} was not mined within {timeout:.1f}s")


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


def test_prepare_and_observe_deposit_confirms_exact_principal(port, chain_env):
    url, _, _ = chain_env
    intent = port.prepare_deposit(1, 1_234_567_890_123_456_789, port.identity()["depositor"])

    assert intent["kind"] == "UNSIGNED_DEPOSIT"
    assert intent["signed"] is False
    assert intent["to"].lower() == port.vault.lower()
    assert intent["value_wei"] == "1234567890123456789"
    assert intent["data"].startswith("0x")

    tx_hash = port.send_deposit(1, 1_234_567_890_123_456_789)
    _await_receipt(url, tx_hash)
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


def test_unknown_round_fails_and_repeated_settlement_returns_first_result(port):
    unknown = port.settle("settle:99", 99, "HIT")
    assert unknown["state"] == "FAILED"
    assert unknown["reason"] == "UNKNOWN_ROUND"

    port.send_deposit(1, 100)
    first = port.settle("settle:1", 1, "MISS")
    assert first["state"] == "CONFIRMED"

    repeated = port.settle("settle:1-again", 1, "MISS")
    assert repeated == first
    assert repeated["state"] == "CONFIRMED"
    assert repeated["tx_hash"] == first["tx_hash"]
    assert port.pot_wei() == "100"


def test_fresh_port_reconciles_an_existing_settlement_from_chain(port, chain_env):
    url, _, _ = chain_env
    port.send_deposit(1, 100)
    first = port.settle("settle:1", 1, "MISS")
    assert first["state"] == "CONFIRMED"

    fresh = AnvilChainPort(
        rpc_url=url,
        vault=port.vault,
        depositor_key=ANVIL_ACCOUNTS[0][1],
        settler_key=ANVIL_ACCOUNTS[1][1],
        payee=ANVIL_ACCOUNTS[0][0],
        abi=port.abi,
        confirmations=1,
    )
    repeated = fresh.settle("settle:fresh", 1, "MISS")
    assert repeated["state"] == "CONFIRMED"
    assert repeated["reason"] == "RECONCILED_EXISTING"
    assert repeated["tx_hash"] == first["tx_hash"]


def test_claim_rejects_a_wrong_payee_before_sending(port):
    port.send_deposit(1, 100)
    settled = port.settle("settle:1", 1, "HIT")

    result = port.claim(
        "claim:wrong", settled["claim_id"], ANVIL_ACCOUNTS[2][0]
    )

    assert result["state"] == "FAILED"
    assert result["reason"] == "WRONG_PAYEE"
    assert port.accounting()["outstanding_claims_wei"] == "100"


def test_claim_moves_exact_wei_to_the_fixed_payee_and_replays_confirm(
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
    assert repeated == claimed
    assert repeated["state"] == "CONFIRMED"
    assert repeated["tx_hash"] == claimed["tx_hash"]
    assert _balance(url, payee) - before == 1_000_000_000_000_000_003

    fresh = AnvilChainPort(
        rpc_url=url,
        vault=port.vault,
        depositor_key=ANVIL_ACCOUNTS[0][1],
        settler_key=ANVIL_ACCOUNTS[1][1],
        payee=ANVIL_ACCOUNTS[0][0],
        abi=port.abi,
    )
    empty = fresh.claim("claim:fresh", settled["claim_id"], payee)
    assert empty["state"] == "FAILED"
    assert empty["reason"] == "NO_OUTSTANDING_CLAIM"
    assert _balance(url, payee) - before == 1_000_000_000_000_000_003


def test_replayed_claim_operation_key_returns_first_confirmation_and_keeps_round_isolation(
    port, chain_env
):
    url, _, _ = chain_env
    payee = port.identity()["payee"]

    deposit1 = port.send_deposit(1, 100)
    _await_receipt(url, deposit1)
    deposit2 = port.send_deposit(2, 100)
    _await_receipt(url, deposit2)

    settled1 = port.settle("settle:1", 1, "HIT")
    settled2 = port.settle("settle:2", 2, "HIT")
    assert settled1["state"] == "CONFIRMED"
    assert settled2["state"] == "CONFIRMED"
    assert port.accounting()["outstanding_claims_wei"] == "200"

    before = _balance(url, payee)
    first = port.claim("claim-op:1", settled1["claim_id"], payee)
    replay = port.claim("claim-op:1", settled1["claim_id"], payee)

    assert first["state"] == "CONFIRMED"
    assert replay == first
    assert replay["tx_hash"] == first["tx_hash"]
    assert _balance(url, payee) - before == 100
    assert port.accounting()["outstanding_claims_wei"] == "100"

    second = port.claim("claim-op:2", settled2["claim_id"], payee)
    assert second["state"] == "CONFIRMED"
    assert _balance(url, payee) - before == 200
    assert port.accounting()["outstanding_claims_wei"] == "0"


def test_replayed_settle_operation_key_returns_first_confirmation(port, chain_env):
    url, _, _ = chain_env
    deposit = port.send_deposit(1, 100)
    _await_receipt(url, deposit)

    first = port.settle("settle:1", 1, "MISS")
    replay = port.settle("settle:1", 1, "MISS")

    assert first["state"] == "CONFIRMED"
    assert replay == first
    assert replay["tx_hash"] == first["tx_hash"]
    assert port.pot_wei() == "100"
    assert port.accounting()["outstanding_claims_wei"] == "0"


def test_in_flight_claim_replay_returns_the_same_transaction_without_sending_again(
    port, chain_env
):
    url, _, _ = chain_env
    payee = port.identity()["payee"]

    _await_receipt(url, port.send_deposit(1, 100))
    _await_receipt(url, port.send_deposit(2, 100))
    settled1 = port.settle("settle:1", 1, "HIT")
    settled2 = port.settle("settle:2", 2, "HIT")
    assert settled1["state"] == "CONFIRMED"
    assert settled2["state"] == "CONFIRMED"
    assert port.accounting()["outstanding_claims_wei"] == "200"

    claimer = ANVIL_ACCOUNTS[2][0]
    nonce_before = _nonce(url, claimer)
    balance_before = _balance(url, payee)
    rpc_call(url, "evm_setAutomine", [False])
    try:
        first = port.claim("claim-op:in-flight", settled1["claim_id"], payee)
        replay = port.claim("claim-op:in-flight", settled1["claim_id"], payee)
        assert first["state"] == "UNCERTAIN"
        assert first["reason"] == "NO_RECEIPT"
        assert first["tx_hash"]
        assert replay["state"] == "UNCERTAIN"
        assert replay["tx_hash"] == first["tx_hash"], (
            "replaying an unmined claim sent another transaction"
        )
    finally:
        rpc_call(url, "evm_setAutomine", [True])
    rpc_call(url, "evm_mine", [])

    _await_receipt(url, first["tx_hash"])
    assert _nonce(url, claimer) == nonce_before + 1
    assert _balance(url, payee) - balance_before == 100
    assert port.accounting()["outstanding_claims_wei"] == "100"

    second = port.claim("claim-op:2", settled2["claim_id"], payee)
    assert second["state"] == "CONFIRMED"
    assert _balance(url, payee) - balance_before == 200
    assert port.accounting()["outstanding_claims_wei"] == "0"


def test_in_flight_settle_replay_returns_the_same_transaction_without_sending_again(
    port, chain_env
):
    url, _, _ = chain_env
    _await_receipt(url, port.send_deposit(1, 100))

    settler = ANVIL_ACCOUNTS[1][0]
    nonce_before = _nonce(url, settler)
    rpc_call(url, "evm_setAutomine", [False])
    try:
        first = port.settle("settle:in-flight", 1, "HIT")
        replay = port.settle("settle:in-flight", 1, "HIT")
        assert first["state"] == "UNCERTAIN"
        assert first["reason"] == "NO_RECEIPT"
        assert first["tx_hash"]
        assert replay["state"] == "UNCERTAIN"
        assert replay["tx_hash"] == first["tx_hash"], (
            "replaying an unmined settlement sent another transaction"
        )
    finally:
        rpc_call(url, "evm_setAutomine", [True])
    rpc_call(url, "evm_mine", [])

    _await_receipt(url, first["tx_hash"])
    assert _nonce(url, settler) == nonce_before + 1
    assert port.accounting()["outstanding_claims_wei"] == "100"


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


def test_reward_allocation_is_bounded_replay_safe_and_claimable(port, chain_env):
    url, _, _ = chain_env
    payee = port.identity()["payee"]
    _await_receipt(url, port.send_deposit(1, 5))
    settled = port.settle("settle:1", 1, "MISS")
    assert settled["state"] == "CONFIRMED"
    assert port.pot_wei() == "5"

    first = port.allocate_reward("reward:first", 1, 2)
    assert first["state"] == "CONFIRMED"
    assert first["claim_id"] == "claim:reward:1:2"
    assert first["claim_amount_wei"] == "2"
    assert first["pot_wei"] == "3"
    assert port.accounting()["outstanding_claims_wei"] == "2"

    replay = port.allocate_reward("reward:first", 1, 2)
    assert replay == first
    assert port.pot_wei() == "3"

    overdraw = port.allocate_reward("reward:second", 2, 4)
    assert overdraw["state"] == "FAILED"
    assert overdraw["reason"] == "REWARD_EXCEEDS_POT"
    assert port.pot_wei() == "3"
    assert port.accounting()["outstanding_claims_wei"] == "2"

    before = _balance(url, payee)
    claimed = port.claim("claim:reward", first["claim_id"], payee)
    assert claimed["state"] == "CONFIRMED"
    assert claimed["amount_wei"] == "2"
    assert _balance(url, payee) - before == 2
    assert port.accounting()["outstanding_claims_wei"] == "0"
    assert port.accounting()["unallocated_pot_wei"] == "3"


def test_reward_replay_under_a_second_operation_key_returns_the_first_result(
    port, chain_env
):
    url, _, _ = chain_env
    _await_receipt(url, port.send_deposit(1, 5))
    settled = port.settle("settle:1", 1, "MISS")
    assert settled["state"] == "CONFIRMED"
    assert port.pot_wei() == "5"

    first = port.allocate_reward("reward:first", 1, 2)
    assert first["state"] == "CONFIRMED"
    assert first["tx_hash"]

    replay = port.allocate_reward("reward:second-key", 1, 2)
    assert replay == first
    assert replay["tx_hash"] == first["tx_hash"]
    assert port.pot_wei() == "3"
    assert port.accounting()["outstanding_claims_wei"] == "2"


def test_in_flight_reward_replay_under_a_second_key_does_not_send_again(
    port, chain_env
):
    url, _, _ = chain_env
    _await_receipt(url, port.send_deposit(1, 5))
    settled = port.settle("settle:1", 1, "MISS")
    assert settled["state"] == "CONFIRMED"

    settler = ANVIL_ACCOUNTS[1][0]
    nonce_before = _nonce(url, settler)
    rpc_call(url, "evm_setAutomine", [False])
    try:
        first = port.allocate_reward("reward:first", 1, 2)
        replay = port.allocate_reward("reward:second-key", 1, 2)
        assert first["state"] == "UNCERTAIN"
        assert first["tx_hash"]
        assert replay["state"] == "UNCERTAIN"
        assert replay["tx_hash"] == first["tx_hash"], (
            "replaying an unmined reward ID under another key sent another "
            "transaction"
        )
    finally:
        rpc_call(url, "evm_setAutomine", [True])
    rpc_call(url, "evm_mine", [])

    _await_receipt(url, first["tx_hash"])
    assert _nonce(url, settler) == nonce_before + 1
    assert port.pot_wei() == "3"


def test_unsolicited_funds_are_surplus_not_entitlement(port):
    port.send_value(1_500)

    accounting = port.accounting()
    assert accounting["surplus_wei"] == "1500"
    assert accounting["unallocated_pot_wei"] == "0"
    assert accounting["outstanding_claims_wei"] == "0"


def test_in_flight_settle_replay_under_a_second_key_does_not_send_again(
    port, chain_env
):
    url, _, _ = chain_env
    _await_receipt(url, port.send_deposit(1, 5))

    settler = ANVIL_ACCOUNTS[1][0]
    nonce_before = _nonce(url, settler)
    rpc_call(url, "evm_setAutomine", [False])
    try:
        first = port.settle("settle:first", 1, "MISS")
        replay = port.settle("settle:second-key", 1, "MISS")
        assert first["state"] == "UNCERTAIN"
        assert first["tx_hash"]
        assert replay["state"] == "UNCERTAIN"
        assert replay["tx_hash"] == first["tx_hash"], (
            "replaying an unmined round nonce under another key sent another "
            "transaction"
        )
    finally:
        rpc_call(url, "evm_setAutomine", [True])
    rpc_call(url, "evm_mine", [])

    _await_receipt(url, first["tx_hash"])
    assert _nonce(url, settler) == nonce_before + 1
    assert port.pot_wei() == "5"


def test_in_flight_claim_replay_under_a_second_key_does_not_send_again(
    port, chain_env
):
    url, _, _ = chain_env
    payee = port.identity()["payee"]
    _await_receipt(url, port.send_deposit(1, 5))
    settled = port.settle("settle:1", 1, "HIT")
    assert settled["state"] == "CONFIRMED"

    claimer = ANVIL_ACCOUNTS[2][0]
    nonce_before = _nonce(url, claimer)
    rpc_call(url, "evm_setAutomine", [False])
    try:
        first = port.claim("claim:first", settled["claim_id"], payee)
        replay = port.claim("claim:second-key", settled["claim_id"], payee)
        assert first["state"] == "UNCERTAIN"
        assert first["tx_hash"]
        assert replay["state"] == "UNCERTAIN"
        assert replay["tx_hash"] == first["tx_hash"], (
            "replaying an unmined claim ID under another key sent another "
            "transaction"
        )
    finally:
        rpc_call(url, "evm_setAutomine", [True])
    rpc_call(url, "evm_mine", [])

    _await_receipt(url, first["tx_hash"])
    assert _nonce(url, claimer) == nonce_before + 1
    assert port.accounting()["outstanding_claims_wei"] == "0"
