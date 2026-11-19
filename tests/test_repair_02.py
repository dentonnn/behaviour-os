from __future__ import annotations

import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from behaviour_os.errors import DomainError
from behaviour_os.ports import FakeChainPort
from tests.support import MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"
HKT = ZoneInfo("Asia/Hong_Kong")


class BarrierChain(FakeChainPort):
    """Force concurrent engine calls to reach the chain boundary together."""

    def __init__(self, *args, timeout: float = 0.5, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.barrier = threading.Barrier(2)
        self.timeout = timeout
        self.settle_calls = 0
        self._count_lock = threading.Lock()

    def settle(self, operation_key, round_nonce, outcome, at=None):
        with self._count_lock:
            self.settle_calls += 1
        try:
            self.barrier.wait(timeout=self.timeout)
        except threading.BrokenBarrierError:
            pass
        return super().settle(operation_key, round_nonce, outcome, at=at)


class DelayedFailureClaimChain(FakeChainPort):
    """Record a failed first claim, then pause before returning it to the worker."""

    def __init__(self, *args, timeout: float = 30.0, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.timeout = timeout
        self.claim_calls = 0
        self._count_lock = threading.Lock()
        self.failure_ready = threading.Event()
        self.release_failure = threading.Event()

    def claim(self, operation_key, claim_id, payee, at=None):
        with self._count_lock:
            self.claim_calls += 1
            call = self.claim_calls
        if call == 1:
            self.set_mode(claim="failed")
            result = super().claim(operation_key, claim_id, payee, at=at)
            self.failure_ready.set()
            if not self.release_failure.wait(self.timeout):
                raise AssertionError(
                    "release_failure.wait timed out after "
                    f"{self.timeout}s: the manual claim never released the "
                    "paused automatic failure"
                )
            return result
        self.set_mode(claim="confirmed")
        return super().claim(operation_key, claim_id, payee, at=at)


class ScriptedClock:
    def __init__(self, instants) -> None:
        self.instants = list(instants)

    def now(self) -> datetime:
        if len(self.instants) > 1:
            return self.instants.pop(0)
        return self.instants[0]


def _fund(engine, chain, day: str, request_id: str = "stake") -> None:
    quote = engine.place_stake(local_date=day, request_id=request_id)
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=int(quote["quote_wei"]),
        tx_hash=f"0xdep-{day}",
        state="CONFIRMED",
        at=at(*[int(part) for part in day.split("-")], 12),
    )
    engine.place_stake(
        local_date=day,
        request_id=f"{request_id}-confirm",
        tx_hash=f"0xdep-{day}",
    )


def _close_day(engine, clock, chain, day: str, steps: int) -> None:
    _fund(engine, chain, day)
    engine.check_in(local_date=day, steps=steps, request_id=f"ci-{day}")
    year, month, dom = (int(part) for part in day.split("-"))
    clock.set(at(year, month, dom + 1, 0, 1))
    engine.status(day)


def test_delayed_automatic_failure_cannot_overwrite_a_confirmed_manual_claim(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = DelayedFailureClaimChain(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 100)
    settled = engine.settle(local_date="2026-11-18", request_id="settle")
    claim_id = settled["claims"][0]["claim_id"]
    operation_key = f"claim:{claim_id}"

    errors: list[tuple[str, BaseException]] = []
    manual: dict = {}
    progress = threading.Condition()
    state = {"manual_finished": False, "manual_serialized": False}
    manual_thread_ref: list[threading.Thread | None] = [None]

    def run_auto() -> None:
        try:
            engine.process_pending_effects()
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion
            errors.append(("auto", exc))

    def run_manual() -> None:
        try:
            manual["response"] = engine.claim(request_id="manual-claim")
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion
            errors.append(("manual", exc))
        finally:
            with progress:
                state["manual_finished"] = True
                progress.notify_all()

    original_lock_for = engine._lock_for

    def tracking_lock_for(key):
        if threading.current_thread() is manual_thread_ref[0]:
            with progress:
                state["manual_serialized"] = True
                progress.notify_all()
        return original_lock_for(key)

    engine._lock_for = tracking_lock_for

    auto_thread = threading.Thread(target=run_auto)
    auto_thread.start()
    assert chain.failure_ready.wait(5), "automatic claim never reached its port failure"
    manual_thread = threading.Thread(target=run_manual)
    manual_thread_ref[0] = manual_thread
    manual_thread.start()
    with progress:
        assert progress.wait_for(
            lambda: state["manual_finished"] or state["manual_serialized"],
            timeout=10,
        ), "manual claim neither completed nor reached the operation lock"
    chain.release_failure.set()
    auto_thread.join(10)
    manual_thread.join(10)
    assert not auto_thread.is_alive()
    assert not manual_thread.is_alive()

    with engine.repo.transaction() as conn:
        action = conn.execute(
            "SELECT state, attempts FROM chain_actions WHERE operation_key = ?",
            (operation_key,),
        ).fetchone()
        claim = conn.execute(
            "SELECT state, tx_hash FROM claims WHERE claim_id = ?", (claim_id,)
        ).fetchone()

    assert errors == []
    assert chain.claim_calls == 2
    assert action["state"] == "CONFIRMED"
    assert claim["state"] == "CONFIRMED"
    assert claim["tx_hash"] == f"0xclaim{settled['settlement']['round_nonce']}"
    assert manual["response"]["ok"] is True
    assert manual["response"]["claims"][0]["state"] == "CONFIRMED"


def _run_concurrently(call):
    results = [None, None]
    errors = [None, None]
    start = threading.Barrier(2)

    def worker(index: int) -> None:
        start.wait()
        try:
            results[index] = call(index)
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion
            errors[index] = exc

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive(), "concurrent worker did not finish within 10s"
    return results, errors


def test_concurrent_settles_settle_a_round_exactly_once(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = BarrierChain(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 0)

    results, errors = _run_concurrently(
        lambda index: engine.settle(
            local_date="2026-11-18", request_id=f"settle-{index}"
        )
    )

    assert errors == [None, None]
    assert all(result["settlement"]["state"] == "CONFIRMED" for result in results)
    assert chain.settle_calls == 1
    assert chain.pot_wei() == "10"
    assert engine.status("2026-11-18")["settlement"]["attempts"] == 1


def test_recovery_of_funding_after_evaluation_creates_settlement(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    engine.check_in(local_date="2026-11-18", steps=0, request_id="ci")
    clock.set(at(2026, 11, 19, 0, 1))
    frozen = engine.status("2026-11-18")
    assert frozen["outcome"] == "MISS"
    assert frozen["coverage"]["state"] == "UNFUNDED"
    assert frozen["settlement"] is None

    chain.record_deposit(
        nonce=frozen["coverage"]["round_nonce"],
        amount_wei=10,
        tx_hash="0xlate-docker",
        state="CONFIRMED",
        at=at(2026, 11, 18, 12),
    )

    restarted = make_engine(tmp_path, clock, chain=chain)
    restarted.recover()

    recovered = restarted.status("2026-11-18")
    assert recovered["coverage"]["state"] == "FUNDED"
    assert recovered["settlement"] is not None
    assert recovered["settlement"]["state"] == "CONFIRMED"
    assert recovered["settlement"]["outcome"] == "MISS"
    assert chain.pot_wei() == "10"


def test_place_stake_never_returns_intent_for_a_closed_evaluated_day(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    engine.check_in(local_date="2026-11-18", steps=100, request_id="ci")

    engine.clock = ScriptedClock(
        [
            datetime(2026, 11, 18, 23, 59, 59, 999999, tzinfo=HKT),
            datetime(2026, 11, 19, 0, 0, 0, tzinfo=HKT),
        ]
    )
    try:
        response = engine.place_stake(local_date="2026-11-18", request_id="crossing")
    except DomainError as exc:
        assert exc.code in ("NOT_SAME_DAY", "AFTER_CUTOFF")
        return

    with engine.repo.transaction() as conn:
        evaluation = conn.execute(
            "SELECT outcome FROM evaluations WHERE local_date = '2026-11-18'"
        ).fetchone()
    assert evaluation is None, (
        "place_stake returned an unsigned intent for a day it then evaluated"
    )
    assert response["intent"]["signed"] is False


def test_confirmed_settlement_auto_claims_and_recovery_completes_it(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 100)

    settled = engine.settle(local_date="2026-11-18", request_id="settle")
    claim = settled["claims"][0]
    assert claim["state"] == "OUTSTANDING"
    assert claim["payee"] == WALLET

    with engine.repo.transaction() as conn:
        intent = conn.execute(
            "SELECT * FROM chain_actions WHERE operation_key = ?",
            (f"claim:{claim['claim_id']}",),
        ).fetchone()
    assert intent is not None, "confirmed settlement did not create the claim intent"
    assert intent["kind"] == "CLAIM"
    assert intent["state"] == "QUEUED"

    engine.recover()

    recovered = engine.status("2026-11-18")
    assert recovered["claims"][0]["state"] == "CONFIRMED"
    assert chain.action_status(f"claim:{claim['claim_id']}")["state"] == "CONFIRMED"


def test_concurrent_identical_settle_requests_return_the_recorded_result(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = BarrierChain(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    _close_day(engine, clock, chain, "2026-11-18", 0)

    results, errors = _run_concurrently(
        lambda index: engine.settle(local_date="2026-11-18", request_id="same")
    )

    assert errors == [None, None]
    assert results[0] == results[1]
    assert chain.settle_calls == 1
    assert engine.status("2026-11-18")["settlement"]["attempts"] == 1
