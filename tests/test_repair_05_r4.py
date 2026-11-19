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


@pytest.fixture(scope="module")
def chain_env():
    if foundry_tool("anvil") is None or foundry_tool("forge") is None:
        pytest.skip("foundry/anvil is not available on this host")
    abi, bytecode = load_vault_artifact(PROJECT_ROOT)
    with anvil_node() as url:
        yield url, abi, bytecode


class DelayedReplayPort(AnvilChainPort):
    """Test-owned schedule that holds the replay caller until the first finalizes.

    The replay thread pauses before entering its serialized region; the test
    releases it only after the first caller's receipt has been recorded. That is
    the reviewer's delayed-caller schedule, with no sleeps and no lock probes.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.replay_thread: threading.Thread | None = None
        self.replay_waiting = threading.Event()
        self.replay_gate = threading.Event()
        self._send_count_lock = threading.Lock()
        self.send_calls = 0

    def reset_send_count(self) -> None:
        with self._send_count_lock:
            self.send_calls = 0

    def _serialized_region(self, operation_key: str):
        if threading.current_thread() is self.replay_thread:
            self.replay_waiting.set()
            if not self.replay_gate.wait(WAIT):
                raise AssertionError(
                    "replay_gate.wait timed out after "
                    f"{WAIT}s: the delayed replay caller never resumed"
                )
        return super()._serialized_region(operation_key)

    def _prepare_and_send(self, *args, **kwargs):
        with self._send_count_lock:
            self.send_calls += 1
        return super()._prepare_and_send(*args, **kwargs)


def _deploy(url, abi, bytecode) -> DelayedReplayPort:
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
    return DelayedReplayPort(
        rpc_url=url,
        vault=base.vault,
        depositor_key=depositor_key,
        settler_key=settler_key,
        payee=depositor,
        abi=abi,
        confirmations=1,
    )


def _fresh_port(url: str, source: AnvilChainPort) -> AnvilChainPort:
    return AnvilChainPort(
        rpc_url=url,
        vault=source.vault,
        depositor_key=ANVIL_ACCOUNTS[0][1],
        settler_key=ANVIL_ACCOUNTS[1][1],
        payee=ANVIL_ACCOUNTS[0][0],
        abi=source.abi,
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


def _balance(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getBalance", [address, "latest"]), 16)


def _nonce(url: str, address: str) -> int:
    return int(rpc_call(url, "eth_getTransactionCount", [address, "latest"]), 16)


def _delayed_replay(port: DelayedReplayPort, first_call, replay_call):
    """Run the first caller to finalization, then release the delayed replay."""
    results: dict[str, dict] = {}
    errors: dict[str, BaseException] = {}

    def run(label, call):
        try:
            results[label] = call()
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion
            errors[label] = exc

    first_thread = threading.Thread(target=run, args=("first", first_call))
    replay_thread = threading.Thread(target=run, args=("replay", replay_call))
    port.replay_thread = replay_thread
    port.reset_send_count()
    first_thread.start()
    replay_thread.start()

    assert port.replay_waiting.wait(WAIT), (
        "replay_waiting.wait timed out after "
        f"{WAIT}s: the delayed replay caller never reached the state lookup"
    )
    first_thread.join(WAIT)
    assert not first_thread.is_alive(), (
        f"first caller join timed out after {WAIT}s"
    )
    assert errors == {}, f"first caller raised: {errors}"
    assert results["first"]["state"] == "CONFIRMED", (
        "the first caller did not finalize before the replay was released: "
        f"{results['first']!r}"
    )

    port.replay_gate.set()
    replay_thread.join(WAIT)
    assert not replay_thread.is_alive(), (
        f"replay caller join timed out after {WAIT}s"
    )
    assert errors == {}, f"delayed replay raised: {errors}"
    return results, port.send_calls


def _two_hit_claims(url, abi, bytecode):
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 10))
    _await_receipt(url, port.send_deposit(2, 10))
    first = port.settle("settle:1", 1, "HIT")
    second = port.settle("settle:2", 2, "HIT")
    assert first["state"] == "CONFIRMED"
    assert second["state"] == "CONFIRMED"
    assert port.accounting()["outstanding_claims_wei"] == "20"
    return port, first["claim_id"]


def test_delayed_claim_replay_returns_the_first_confirmed_result(
    chain_env,
):
    url, abi, bytecode = chain_env
    port, claim_id = _two_hit_claims(url, abi, bytecode)
    payee = port.identity()["payee"]
    before = _balance(url, payee)

    results, sends = _delayed_replay(
        port,
        lambda: port.claim("claim:inflight", claim_id, payee),
        lambda: port.claim("claim:replay", claim_id, payee),
    )

    first = results["first"]
    replay = results["replay"]
    assert sends == 1, "the delayed claim replay broadcast a second transaction"
    assert replay == first, "the delayed claim replay did not return the first result"
    assert replay["state"] == "CONFIRMED"
    assert replay["tx_hash"] == first["tx_hash"]
    assert replay["amount_wei"] == first["amount_wei"]
    assert port.accounting()["outstanding_claims_wei"] == "10", (
        "the delayed claim replay withdrew the remaining round's entitlement"
    )
    assert _balance(url, payee) - before == 10


def test_delayed_settle_replay_returns_the_first_confirmed_result(
    chain_env,
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 5))

    results, sends = _delayed_replay(
        port,
        lambda: port.settle("settle:inflight", 1, "MISS"),
        lambda: port.settle("settle:replay", 1, "MISS"),
    )

    first = results["first"]
    replay = results["replay"]
    assert sends == 1, "the delayed settle replay broadcast a second transaction"
    assert replay == first, (
        "the delayed settle replay returned a typed stop instead of the first "
        f"confirmation: {replay!r}"
    )
    assert replay["state"] == "CONFIRMED"
    assert replay["tx_hash"] == first["tx_hash"]
    assert port.pot_wei() == "5"


def test_delayed_reward_replay_returns_the_first_confirmed_result(
    chain_env,
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 5))
    settled = port.settle("settle:1", 1, "MISS")
    assert settled["state"] == "CONFIRMED"
    assert port.pot_wei() == "5"

    results, sends = _delayed_replay(
        port,
        lambda: port.allocate_reward("reward:inflight", 1, 2),
        lambda: port.allocate_reward("reward:replay", 1, 2),
    )

    first = results["first"]
    replay = results["replay"]
    assert sends == 1, "the delayed reward replay broadcast a second transaction"
    assert replay == first
    assert replay["state"] == "CONFIRMED"
    assert replay["tx_hash"] == first["tx_hash"]
    assert replay["claim_id"] == first["claim_id"]
    assert port.pot_wei() == "3"
    assert port.accounting()["outstanding_claims_wei"] == "2"


def test_failed_reward_replay_retries_honestly_under_a_second_key(
    chain_env,
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 5))
    assert port.settle("settle:1", 1, "MISS")["state"] == "CONFIRMED"

    failed = port.allocate_reward("reward:first", 1, 6)
    assert failed["state"] == "FAILED"
    assert failed["reason"] == "REWARD_EXCEEDS_POT"

    _await_receipt(url, port.send_deposit(2, 5))
    assert port.settle("settle:2", 2, "MISS")["state"] == "CONFIRMED"
    assert port.pot_wei() == "10"

    retried = port.allocate_reward("reward:retry", 1, 6)

    assert retried["state"] == "CONFIRMED", (
        "a terminal FAILED record blocked an honest retry of the same logical ID"
    )
    assert retried["tx_hash"] != failed.get("tx_hash")
    assert port.pot_wei() == "4"
    assert port.accounting()["outstanding_claims_wei"] == "6"


def test_operator_stop_state_is_returned_verbatim_without_broadcast(
    chain_env,
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 5))
    port.reset_send_count()
    stop = {
        "kind": "SETTLE",
        "operation_key": "settle:operator",
        "round_nonce": 1,
        "outcome": "MISS",
        "state": "MISMATCH",
        "reason": "OPERATOR_REVIEW",
    }
    port._actions[stop["operation_key"]] = dict(stop)

    result = port.settle("settle:replay", 1, "MISS")

    assert result == stop, (
        "a stop state was overwritten by a fresh broadcast instead of being "
        f"returned verbatim: {result!r}"
    )
    assert port.send_calls == 0
    assert port.pot_wei() == "0"


def test_in_flight_settle_replay_under_a_second_key_returns_the_existing_record(
    chain_env,
):
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 5))

    settler = ANVIL_ACCOUNTS[1][0]
    nonce_before = _nonce(url, settler)
    rpc_call(url, "evm_setAutomine", [False])
    try:
        first = port.settle("settle:first", 1, "MISS")
        replay = port.settle("settle:second-key", 1, "MISS")
        assert first["state"] == "UNCERTAIN"
        assert replay["state"] == "UNCERTAIN"
        assert replay["tx_hash"] == first["tx_hash"], (
            "an in-flight replay under a second key sent another transaction"
        )
    finally:
        rpc_call(url, "evm_setAutomine", [True])
    rpc_call(url, "evm_mine", [])

    _await_receipt(url, first["tx_hash"])
    assert _nonce(url, settler) == nonce_before + 1
    assert port.pot_wei() == "5"


def test_cross_key_replay_on_a_fresh_port_reconciles_the_chain_stop(
    chain_env,
):
    """A replay with no recorded action reconciles the on-chain settlement."""
    url, abi, bytecode = chain_env
    port = _deploy(url, abi, bytecode)
    _await_receipt(url, port.send_deposit(1, 5))
    first = port.settle("settle:1", 1, "MISS")
    assert first["state"] == "CONFIRMED"

    fresh = _fresh_port(url, port)

    repeated = fresh.settle("settle:fresh", 1, "MISS")
    assert repeated["state"] == "CONFIRMED"
    assert repeated["reason"] == "RECONCILED_EXISTING"
    assert repeated["tx_hash"] == first["tx_hash"]
    assert port.pot_wei() == "5"
