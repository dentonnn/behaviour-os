from __future__ import annotations

import json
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
from tests.test_repair_05 import _day, _milestone_ready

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


def _deploy(url, abi, bytecode, port_cls, state_path):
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
        state_path=state_path,
        confirmations=1,
    )
    return port_cls(
        rpc_url=url,
        vault=base.vault,
        depositor_key=depositor_key,
        settler_key=settler_key,
        payee=depositor,
        abi=abi,
        state_path=state_path,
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


class RaceSignal:
    """Test-owned condition that fires when the replay call is committed.

    On an atomic implementation the replay call can only reach the shared
    serialization (and therefore waits there) while the in-flight call holds
    it. On a legacy/per-key implementation the replay either waits after its
    guard check or proceeds straight into its own send. All three are noted
    here, so the test never guesses with a sleep and never reads ``locked()``.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self.lock_waiting = False
        self.replay_in_send = False

    def note_lock_wait(self) -> None:
        with self._condition:
            self.lock_waiting = True
            self._condition.notify_all()

    def note_replay_in_send(self) -> None:
        with self._condition:
            self.replay_in_send = True
            self._condition.notify_all()

    def wait(self, timeout: float) -> bool:
        with self._condition:
            return self._condition.wait_for(
                lambda: self.lock_waiting or self.replay_in_send, timeout
            )


class InstrumentedLock:
    """Test-owned lock that reports contention without exposing ``locked()``."""

    def __init__(self, signal: RaceSignal) -> None:
        self._lock = threading.Lock()
        self._signal = signal
        self._owner: int | None = None
        self._depth = 0
        self._owner_guard = threading.Lock()

    def __enter__(self):
        me = threading.get_ident()
        with self._owner_guard:
            if self._owner == me:
                self._depth += 1
                return self
        if not self._lock.acquire(blocking=False):
            self._signal.note_lock_wait()
            self._lock.acquire()
        with self._owner_guard:
            self._owner = me
            self._depth = 1
        return self

    def __exit__(self, *exc) -> bool:
        with self._owner_guard:
            self._depth -= 1
            if self._depth > 0:
                return False
            self._owner = None
        self._lock.release()
        return False


class CoordinatedPort(AnvilChainPort):
    """Test-owned scheduling seam around the in-flight send.

    The first racing call pauses inside ``_send`` (holding the port's
    serialization) until the replay call is committed to the same region. The
    replay call records whether it reached the post-guard validation while the
    in-flight region was still open.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.send_calls = 0
        self._send_count_lock = threading.Lock()
        self.inflight_in_send = threading.Event()
        self.release_inflight = threading.Event()
        self.replay_past_guard = threading.Event()
        self.signal: RaceSignal | None = None
        self._inflight_thread: threading.Thread | None = None
        self._replay_thread: threading.Thread | None = None

    def install_signal(self, signal: RaceSignal) -> None:
        self.signal = signal
        self._send_lock = InstrumentedLock(signal)

    def bind_threads(
        self, inflight: threading.Thread, replay: threading.Thread
    ) -> None:
        self._inflight_thread = inflight
        self._replay_thread = replay

    def reset_send_count(self) -> None:
        with self._send_count_lock:
            self.send_calls = 0

    def _prepare_and_send(self, *args, **kwargs):
        with self._send_count_lock:
            self.send_calls += 1
            first = self.send_calls == 1
        if threading.current_thread() is self._replay_thread:
            self.signal.note_replay_in_send()
        if first and threading.current_thread() is self._inflight_thread:
            self.inflight_in_send.set()
            if not self.release_inflight.wait(WAIT):
                raise AssertionError(
                    "release_inflight.wait timed out after "
                    f"{WAIT}s: the coordinated in-flight send never resumed"
                )
        return super()._prepare_and_send(*args, **kwargs)

    def _identity_mismatch(self):
        if threading.current_thread() is self._replay_thread:
            self.replay_past_guard.set()
        return super()._identity_mismatch()


class PerKeyCoordinatedPort(CoordinatedPort):
    """Reference non-sharing implementation used to prove the regression splits.

    It differs from the real port only in the serialization scope: each
    operation key gets its own region, so two keys for the same logical ID do
    not share lookup/send/registration and must double-broadcast.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._key_locks: dict[str, InstrumentedLock] = {}
        self._key_lock_guard = threading.Lock()

    def _serialized_region(self, operation_key: str):
        with self._key_lock_guard:
            return self._key_locks.setdefault(
                operation_key, InstrumentedLock(self.signal)
            )


def _race(port, inflight, replay):
    results: dict[str, dict] = {}
    errors: dict[str, BaseException] = {}

    def run(label, call):
        try:
            results[label] = call()
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion
            errors[label] = exc

    signal = RaceSignal()
    port.install_signal(signal)
    inflight_thread = threading.Thread(target=run, args=("inflight", inflight))
    replay_thread = threading.Thread(target=run, args=("replay", replay))
    port.bind_threads(inflight_thread, replay_thread)
    port.reset_send_count()
    inflight_thread.start()
    assert port.inflight_in_send.wait(WAIT), (
        "inflight_in_send.wait timed out after "
        f"{WAIT}s: the first racing call never reached its send"
    )
    replay_thread.start()
    assert signal.wait(WAIT), (
        "race signal wait timed out after "
        f"{WAIT}s: the replay call neither shared the serialization nor "
        "entered its own send"
    )
    port.release_inflight.set()
    for label, thread in (("inflight", inflight_thread), ("replay", replay_thread)):
        thread.join(WAIT)
        assert not thread.is_alive(), (
            f"{label} thread join timed out after {WAIT}s"
        )
    assert errors == {}, f"race workers raised: {errors}"
    return results, port.replay_past_guard.is_set(), port.send_calls


def _reward_race(url, abi, bytecode, tmp_path, port_cls):
    port = _deploy(
        url, abi, bytecode, port_cls, tmp_path / "reward-state.json"
    )
    _await_receipt(url, port.send_deposit(1, 5))
    assert port.settle("settle:1", 1, "MISS")["state"] == "CONFIRMED"
    assert port.pot_wei() == "5"
    results, raced, sends = _race(
        port,
        lambda: port.allocate_reward("reward:inflight", 1, 2),
        lambda: port.allocate_reward("reward:replay", 1, 2),
    )
    return port, results, raced, sends


def _settle_race(url, abi, bytecode, tmp_path):
    port = _deploy(
        url, abi, bytecode, CoordinatedPort, tmp_path / "settle-state.json"
    )
    _await_receipt(url, port.send_deposit(1, 5))
    results, raced, sends = _race(
        port,
        lambda: port.settle("settle:inflight", 1, "MISS"),
        lambda: port.settle("settle:replay", 1, "MISS"),
    )
    return port, results, raced, sends


def _claim_race(url, abi, bytecode, tmp_path):
    port = _deploy(
        url, abi, bytecode, CoordinatedPort, tmp_path / "claim-state.json"
    )
    payee = port.identity()["payee"]
    _await_receipt(url, port.send_deposit(1, 5))
    settled = port.settle("settle:source", 1, "HIT")
    assert settled["state"] == "CONFIRMED"
    claim_id = settled["claim_id"]
    results, raced, sends = _race(
        port,
        lambda: port.claim("claim:inflight", claim_id, payee),
        lambda: port.claim("claim:replay", claim_id, payee),
    )
    return port, results, raced, sends


def test_concurrent_reward_replay_under_a_second_key_broadcasts_once(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    port, results, raced, sends = _reward_race(
        url, abi, bytecode, tmp_path, CoordinatedPort
    )

    assert sends == 1, "the replay key broadcast a second reward transaction"
    assert raced is False, (
        "the replay key reached the post-guard path while the in-flight "
        "logical-ID region was still open"
    )
    assert results["inflight"]["state"] == "CONFIRMED"
    assert results["replay"]["state"] == "CONFIRMED"
    assert results["inflight"]["tx_hash"] == results["replay"]["tx_hash"]
    assert port.pot_wei() == "3"
    assert port.accounting()["outstanding_claims_wei"] == "2"


def test_concurrent_settle_replay_under_a_second_key_broadcasts_once(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    port, results, raced, sends = _settle_race(url, abi, bytecode, tmp_path)

    assert sends == 1, "the replay key broadcast a second settlement transaction"
    assert raced is False, (
        "the replay key reached the post-guard path while the in-flight "
        "logical-ID region was still open"
    )
    assert results["inflight"]["state"] == "CONFIRMED"
    assert results["replay"]["state"] == "CONFIRMED"
    assert results["inflight"]["tx_hash"] == results["replay"]["tx_hash"]
    assert port.pot_wei() == "5"
    assert port.accounting()["outstanding_claims_wei"] == "0"


def test_concurrent_claim_replay_under_a_second_key_broadcasts_once(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    port, results, raced, sends = _claim_race(url, abi, bytecode, tmp_path)

    assert sends == 1, "the replay key broadcast a second claim transaction"
    assert raced is False, (
        "the replay key reached the post-guard path while the in-flight "
        "logical-ID region was still open"
    )
    assert results["inflight"]["state"] == "CONFIRMED"
    assert results["replay"]["state"] == "CONFIRMED"
    assert results["inflight"]["tx_hash"] == results["replay"]["tx_hash"]
    assert port.accounting()["outstanding_claims_wei"] == "0"


def test_the_logical_guard_race_splits_atomic_from_per_key_serialization(
    chain_env, tmp_path
):
    url, abi, bytecode = chain_env
    port, results, raced, sends = _reward_race(
        url, abi, bytecode, tmp_path, PerKeyCoordinatedPort
    )

    assert raced is True, (
        "the non-sharing reference never reached the post-guard path while the "
        "in-flight region was open; the split probe is not exercising the race"
    )
    assert sends == 2, (
        "the per-key reference did not double-broadcast; the race probe would "
        "not discriminate a non-sharing implementation"
    )
    assert results["inflight"]["state"] != "CONFIRMED" or (
        results["replay"]["state"] != "CONFIRMED"
    )


def _tamper_queued_reward_intent(engine, field: str, value: str) -> None:
    with engine.repo.transaction() as conn:
        row = conn.execute(
            "SELECT operation_key, intent_json FROM chain_actions"
            " WHERE kind = 'REWARD' AND state = 'QUEUED'"
        ).fetchone()
        assert row is not None, "no queued reward intent to tamper"
        intent = json.loads(row["intent_json"])
        assert intent[field] != value
        intent[field] = value
        conn.execute(
            "UPDATE chain_actions SET intent_json = ? WHERE operation_key = ?",
            (json.dumps(intent, sort_keys=True), row["operation_key"]),
        )


@pytest.mark.parametrize(
    "field", ["allocation_id", "local_date", "rule_version"]
)
def test_tampered_frozen_intent_identity_is_rejected_before_any_port_call(
    tmp_path, field
):
    engine, chain, _ = _milestone_ready(tmp_path)
    calls: list[tuple] = []
    original_allocate = chain.allocate_reward

    def spy_allocate(*args, **kwargs):
        calls.append(args)
        return original_allocate(*args, **kwargs)

    chain.allocate_reward = spy_allocate
    _tamper_queued_reward_intent(engine, field, "tampered")

    engine.process_pending_effects()

    allocation = engine.status(_day(7))["reward"]["allocation"]
    assert allocation["state"] == "DISABLED"
    assert allocation["reason"] == "REWARD_INTENT_INVALID"
    assert calls == [], "a tampered intent reached the reward port"
    assert chain.pot_wei() == "10"
