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

DEPOSITOR, DEPOSITOR_KEY = ANVIL_ACCOUNTS[0]
SETTLER, SETTLER_KEY = ANVIL_ACCOUNTS[1]
CLAIMER, CLAIMER_KEY = ANVIL_ACCOUNTS[2]
_, DEPLOYER_KEY = ANVIL_ACCOUNTS[3]
PAYEE = DEPOSITOR


class ProcessDeath(BaseException):
    """Simulates the process disappearing at a named boundary."""


@pytest.fixture
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


def deploy(
    url,
    abi,
    bytecode,
    *,
    confirmations: int = 1,
    state_path=None,
    receipt_timeout: float = 0.2,
    confirmation_timeout: float = 0.2,
    replacement_after: float = 30.0,
    port_class=AnvilChainPort,
) -> AnvilChainPort:
    base = deploy_vault(
        url,
        depositor=DEPOSITOR,
        payee=PAYEE,
        settler_key=SETTLER_KEY,
        depositor_key=DEPOSITOR_KEY,
        deployer_key=DEPLOYER_KEY,
        abi=abi,
        bytecode=bytecode,
        state_path=state_path,
        confirmations=confirmations,
        receipt_timeout=receipt_timeout,
        confirmation_timeout=confirmation_timeout,
        replacement_after=replacement_after,
    )
    if port_class is AnvilChainPort:
        return base
    return port_class(
        rpc_url=url,
        vault=base.vault,
        depositor_key=DEPOSITOR_KEY,
        settler_key=SETTLER_KEY,
        payee=PAYEE,
        abi=abi,
        state_path=state_path,
        confirmations=confirmations,
        receipt_timeout=receipt_timeout,
        confirmation_timeout=confirmation_timeout,
        replacement_after=replacement_after,
    )


def reconnect(port: AnvilChainPort, url, abi, **kwargs) -> AnvilChainPort:
    port_class = kwargs.pop("port_class", AnvilChainPort)
    return port_class(
        rpc_url=url,
        vault=port.vault,
        depositor_key=DEPOSITOR_KEY,
        settler_key=SETTLER_KEY,
        payee=PAYEE,
        abi=abi,
        **kwargs,
    )


def wait_receipt(url: str, tx_hash: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        receipt = rpc_call(url, "eth_getTransactionReceipt", [tx_hash])
        if receipt is not None:
            return receipt
        time.sleep(0.02)
    raise AssertionError(f"no receipt for {tx_hash} within {timeout}s")


def fund_round(port: AnvilChainPort, url: str, round_nonce: int, amount_wei: int) -> dict:
    tx_hash = port.send_deposit(round_nonce, amount_wei)
    return wait_receipt(url, tx_hash)


def settle_round(port: AnvilChainPort, round_nonce: int, outcome: str) -> dict:
    result = port.settle(f"setup-settle-{round_nonce}", round_nonce, outcome)
    assert result["state"] == "CONFIRMED", result
    return result


def claimable(port: AnvilChainPort) -> int:
    return int(port._view("claimable", (PAYEE,)))


def balance(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getBalance", [address, "latest"]), 16)
