from __future__ import annotations

from behaviour_os.anvil_chain import AnvilRpcError
from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    chain_env,
    claimable,
    deploy,
    fund_round,
    reconnect,
    settle_round,
)


def _external_settled_round(url, abi, bytecode):
    external = deploy(url, abi, bytecode, confirmations=1)
    fund_round(external, url, 1, 100)
    settled = settle_round(external, 1, "HIT")
    return external, settled


def test_existing_settlement_reconciliation_never_bypasses_canonical_confirmation(
    chain_env,
):
    url, abi, bytecode = chain_env
    external, settled = _external_settled_round(url, abi, bytecode)
    strict = reconnect(
        external,
        url,
        abi,
        confirmations=2,
        receipt_timeout=0.2,
        confirmation_timeout=0.2,
    )

    reconciled = strict.settle("reconcile-existing", 1, "HIT")

    assert reconciled["state"] != "CONFIRMED"
    assert reconciled["state"] == "PENDING"
    assert reconciled["reason"] == "AWAITING_CONFIRMATIONS"
    assert reconciled["confirmations"] == 1
    assert reconciled["block_hash"] == settled["block_hash"]

    rpc_call(url, "evm_mine", [])
    resumed = strict.settle("reconcile-existing", 1, "HIT")

    assert resumed["state"] == "CONFIRMED"
    assert resumed["confirmations"] == 2
    assert resumed["block_hash"] == settled["block_hash"]
    assert claimable(strict) == 100


def test_existing_settlement_reconciliation_without_receipt_is_uncertain(
    chain_env, monkeypatch
):
    url, abi, bytecode = chain_env
    external, settled = _external_settled_round(url, abi, bytecode)
    strict = reconnect(external, url, abi, confirmations=1)
    original_call = strict.rpc.call

    def missing_receipt(method, params=None):
        if method == "eth_getTransactionReceipt":
            return None
        return original_call(method, params)

    monkeypatch.setattr(strict.rpc, "call", missing_receipt)
    reconciled = strict.settle("reconcile-existing", 1, "HIT")

    assert reconciled["state"] == "UNCERTAIN"
    assert reconciled["reason"] == "NO_RECEIPT"
    assert reconciled["block_hash"] == settled["block_hash"]
    assert claimable(strict) == 100


def test_existing_reward_reconciliation_never_bypasses_canonical_confirmation(
    chain_env,
):
    url, abi, bytecode = chain_env
    external = deploy(url, abi, bytecode, confirmations=1)
    fund_round(external, url, 1, 100)
    settle_round(external, 1, "MISS")
    allocated = external.allocate_reward("external-reward", 1, 40)
    assert allocated["state"] == "CONFIRMED"
    strict = reconnect(
        external,
        url,
        abi,
        confirmations=2,
        receipt_timeout=0.2,
        confirmation_timeout=0.2,
    )

    reconciled = strict.allocate_reward("reconcile-reward", 1, 40)

    assert reconciled["state"] != "CONFIRMED"
    assert reconciled["state"] == "PENDING"
    assert reconciled["reason"] == "AWAITING_CONFIRMATIONS"
    assert reconciled["confirmations"] == 1

    rpc_call(url, "evm_mine", [])
    resumed = strict.allocate_reward("reconcile-reward", 1, 40)

    assert resumed["state"] == "CONFIRMED"
    assert resumed["confirmations"] == 2
    assert int(strict.pot_wei()) == 60
    assert claimable(strict) == 40


def test_existing_reward_reconciliation_without_receipt_is_uncertain(
    chain_env, monkeypatch
):
    url, abi, bytecode = chain_env
    external = deploy(url, abi, bytecode, confirmations=1)
    fund_round(external, url, 1, 100)
    settle_round(external, 1, "MISS")
    external.allocate_reward("external-reward", 1, 40)
    strict = reconnect(external, url, abi, confirmations=1)
    original_call = strict.rpc.call

    def missing_receipt(method, params=None):
        if method == "eth_getTransactionReceipt":
            return None
        return original_call(method, params)

    monkeypatch.setattr(strict.rpc, "call", missing_receipt)
    reconciled = strict.allocate_reward("reconcile-reward", 1, 40)

    assert reconciled["state"] == "UNCERTAIN"
    assert reconciled["reason"] == "NO_RECEIPT"
    assert int(strict.pot_wei()) == 60
