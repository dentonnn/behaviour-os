from __future__ import annotations

import threading
import time

import pytest

from behaviour_os.anvil_chain import (
    ANVIL_ACCOUNTS,
    AnvilChainPort,
    deploy_vault,
    load_vault_artifact,
)
from tests.anvil_support import PROJECT_ROOT, anvil_node, foundry_tool, rpc_call

# Loud, asserted waits: every synchronization point that should resolve does so
# well inside this bound, and a breach fails the test with the named wait.
WAIT = 10.0

# The reviewers reproduced each defect ten times; mirror that determinism.
ATTEMPTS = 10


@pytest.fixture(scope="module")
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


class DelayedReceiptPort(AnvilChainPort):
    """Test-owned schedule that delays only the original caller's receipt wait.

    The first caller broadcasts and registers PENDING, then parks before it has
    read its receipt. The test lets a replay reconciliation confirm the action
    (and, for the late-finalization repro, lets another action move the pot)
    before the original waiter resumes. That is the reviewers' late/stale
    receipt schedule, with no sleeps and no lock probes.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.receipt_thread: threading.Thread | None = None
        self.receipt_waiting = threading.Event()
        self.receipt_gate = threading.Event()
        self.force_timeout = False

    def _wait_receipt(self, tx_hash: str, timeout: float = 10.0) -> dict | None:
        if threading.current_thread() is self.receipt_thread:
            self.receipt_waiting.set()
            if not self.receipt_gate.wait(WAIT):
                raise AssertionError(
                    "receipt_gate.wait timed out after "
                    f"{WAIT}s: the delayed original caller never resumed"
                )
            if self.force_timeout:
                return None
        return super()._wait_receipt(tx_hash, timeout)


def _deploy(url, abi, bytecode) -> DelayedReceiptPort:
    depositor, depositor_key = ANVIL_ACCOUNTS[0]
    _, settler_key = ANVIL_ACCOUNTS[1]
    _, deployer_key = ANVIL_ACCOUNTS[3]
    base = deploy_vault(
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
    return DelayedReceiptPort(
        rpc_url=url,
        vault=base.vault,
        depositor_key=depositor_key,
        settler_key=settler_key,
        payee=depositor,
        abi=abi,
        confirmations=1,
    )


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


def _deposit_and_settle(port, round_nonce: int, amount: int, outcome: str) -> dict:
    _await_receipt(port.rpc_url, port.send_deposit(round_nonce, amount))
    settled = port.settle(f"settle:{round_nonce}", round_nonce, outcome)
    assert settled["state"] == "CONFIRMED", settled
    return settled


def _delayed_finalization(port, first_key, first_call, replay_call, mutate):
    """Run the first caller to PENDING, reconcile/advance the chain, then resume.

    Returns (first_result, replay_result, operation_key) after the original
    receipt waiter has resumed and attempted its own finalization.
    """
    results: dict[str, dict] = {}
    errors: dict[str, BaseException] = {}

    def run(label, call):
        try:
            results[label] = call()
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion
            errors[label] = exc

    first_thread = threading.Thread(target=run, args=("first", first_call))
    port.receipt_thread = first_thread
    port.receipt_gate.clear()
    port.receipt_waiting.clear()
    first_thread.start()

    try:
        assert port.receipt_waiting.wait(WAIT), (
            "receipt_waiting.wait timed out after "
            f"{WAIT}s: the original caller never reached its receipt wait"
        )
        # The original caller has broadcast and parked before reading its
        # receipt; make the receipt observable so the replay reconciliation is
        # deterministic, then resume the original waiter later.
        _await_receipt(port.rpc_url, port._actions[first_key]["tx_hash"])
        replay = replay_call()
        mutate()
    finally:
        port.receipt_gate.set()
        first_thread.join(WAIT)

    assert not first_thread.is_alive(), (
        f"original caller join timed out after {WAIT}s"
    )
    assert errors == {}, f"original caller raised: {errors}"
    return results["first"], replay, first_key


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_late_settle_finalization_cannot_rewrite_a_confirmed_pot(
    chain_env, attempt
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 10))

    def first():
        return port.settle("settle:first", 1, "MISS")

    def replay():
        return port.settle("settle:replay", 1, "MISS")

    def new_pot():
        _deposit_and_settle(port, 2, 7, "MISS")

    first_result, replay_result, key = _delayed_finalization(
        port, "settle:first", first, replay, new_pot
    )

    assert replay_result["state"] == "CONFIRMED"
    assert replay_result["pot_wei"] == "10", (
        "the replay reconciliation recorded the wrong first pot: "
        f"{replay_result!r}"
    )
    assert first_result["state"] == "CONFIRMED"
    assert first_result["pot_wei"] == "10", (
        "the late settle finalization recomputed the stored pot against newer "
        f"chain state: {first_result!r}"
    )
    stored = port.action_status(key)
    assert stored["state"] == "CONFIRMED"
    assert stored["pot_wei"] == "10", (
        f"a confirmed settle result was rewritten to pot {stored['pot_wei']!r}"
    )
    assert port.action_status(key)["pot_wei"] == "10", (
        "a later replay returned the overwritten result"
    )


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_late_reward_finalization_cannot_rewrite_a_confirmed_pot(
    chain_env, attempt
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _deposit_and_settle(port, 1, 10, "MISS")

    def first():
        return port.allocate_reward("reward:first", 1, 5)

    def replay():
        return port.allocate_reward("reward:replay", 1, 5)

    def new_pot():
        _deposit_and_settle(port, 2, 7, "MISS")

    first_result, replay_result, key = _delayed_finalization(
        port, "reward:first", first, replay, new_pot
    )

    assert replay_result["state"] == "CONFIRMED"
    assert replay_result["pot_wei"] == "5", (
        "the replay reconciliation recorded the wrong first pot: "
        f"{replay_result!r}"
    )
    assert first_result["state"] == "CONFIRMED"
    assert first_result["pot_wei"] == "5", (
        "the late reward finalization recomputed the stored pot against newer "
        f"chain state: {first_result!r}"
    )
    stored = port.action_status(key)
    assert stored["state"] == "CONFIRMED"
    assert stored["pot_wei"] == "5", (
        f"a confirmed reward result was rewritten to pot {stored['pot_wei']!r}"
    )
    assert port.action_status(key)["pot_wei"] == "5", (
        "a later replay returned the overwritten result"
    )


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_stale_settle_timeout_cannot_downgrade_a_confirmation(
    chain_env, attempt
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 5))
    port.force_timeout = True

    first_result, replay_result, key = _delayed_finalization(
        port,
        "settle:first",
        lambda: port.settle("settle:first", 1, "MISS"),
        lambda: port.settle("settle:replay", 1, "MISS"),
        lambda: None,
    )

    assert replay_result["state"] == "CONFIRMED"
    assert first_result["state"] == "CONFIRMED", (
        "a stale receipt timeout downgraded a confirmed settle: "
        f"{first_result!r}"
    )
    assert first_result.get("tx_hash") == replay_result["tx_hash"]
    assert port.action_status(key) == first_result, (
        "the stored settle confirmation was rewritten by a stale timeout: "
        f"{port.action_status(key)!r}"
    )


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_stale_claim_timeout_cannot_downgrade_a_confirmation(
    chain_env, attempt
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    settled = _deposit_and_settle(port, 1, 5, "HIT")
    claim_id = settled["claim_id"]
    payee = port.identity()["payee"]
    port.force_timeout = True

    first_result, replay_result, key = _delayed_finalization(
        port,
        "claim:first",
        lambda: port.claim("claim:first", claim_id, payee),
        lambda: port.claim("claim:replay", claim_id, payee),
        lambda: None,
    )

    assert replay_result["state"] == "CONFIRMED"
    assert first_result["state"] == "CONFIRMED", (
        "a stale receipt timeout downgraded a confirmed claim: "
        f"{first_result!r}"
    )
    assert first_result.get("tx_hash") == replay_result["tx_hash"]
    assert port.action_status(key) == first_result, (
        "the stored claim confirmation was rewritten by a stale timeout: "
        f"{port.action_status(key)!r}"
    )


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_stale_reward_timeout_cannot_downgrade_a_confirmation(
    chain_env, attempt
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _deposit_and_settle(port, 1, 10, "MISS")
    port.force_timeout = True

    first_result, replay_result, key = _delayed_finalization(
        port,
        "reward:first",
        lambda: port.allocate_reward("reward:first", 1, 5),
        lambda: port.allocate_reward("reward:replay", 1, 5),
        lambda: None,
    )

    assert replay_result["state"] == "CONFIRMED"
    assert first_result["state"] == "CONFIRMED", (
        "a stale receipt timeout downgraded a confirmed reward: "
        f"{first_result!r}"
    )
    assert first_result.get("tx_hash") == replay_result["tx_hash"]
    assert port.action_status(key) == first_result, (
        "the stored reward confirmation was rewritten by a stale timeout: "
        f"{port.action_status(key)!r}"
    )
