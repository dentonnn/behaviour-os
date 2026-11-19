from __future__ import annotations

from behaviour_os.ports import FakeChainPort
from behaviour_os.scheduler import Scheduler
from tests.support import FakeCorosPort, MutableClock, at, make_engine

WALLET = "0xDenton0000000000000000000000000000000001"


class RecordingNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, message: str) -> None:
        self.messages.append(message)


def _jobs(engine):
    with engine.repo.transaction() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM scheduled_jobs ORDER BY due_at, job_key"
            ).fetchall()
        ]


def test_tick_schedules_and_runs_quarter_hour_ingestion_once(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 7))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros=coros)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    scheduler = Scheduler(engine)

    first = scheduler.tick()
    second = scheduler.tick()

    assert coros.fetches == 1
    jobs = _jobs(engine)
    ingest = [job for job in jobs if job["kind"] == "INGEST"]
    assert len(ingest) == 1
    assert ingest[0]["due_at"] == "2026-11-18T02:00:00.000000Z"
    assert ingest[0]["state"] == "DONE"
    by_kind = {job["kind"]: job for job in jobs if job["kind"] != "INGEST"}
    assert by_kind["REMINDER"]["due_at"] == "2026-11-18T12:00:00.000000Z"
    assert by_kind["FINAL_POLL"]["due_at"] == "2026-11-18T15:45:00.000000Z"
    assert by_kind["EVALUATE"]["due_at"] == "2026-11-18T16:00:00.000000Z"
    ran_second = [item for item in second["ran"] if item["kind"] == "INGEST"]
    assert ran_second == []
    assert first["ok"] is True and second["ok"] is True


def test_tick_sends_one_reminder_at_2000_and_none_after_duplicate(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 20, 5))
    notifier = RecordingNotifier()
    engine = make_engine(tmp_path, clock, notifier=notifier)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    scheduler = Scheduler(engine)

    scheduler.tick()
    scheduler.tick()

    assert len(notifier.messages) == 1
    reminder = [job for job in _jobs(engine) if job["kind"] == "REMINDER"]
    assert len(reminder) == 1
    assert reminder[0]["state"] == "DONE"


def test_tick_runs_final_pre_midnight_poll_once(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 23, 50))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros=coros)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    scheduler = Scheduler(engine)

    scheduler.tick()
    after_first = coros.fetches
    scheduler.tick()

    final = [job for job in _jobs(engine) if job["kind"] == "FINAL_POLL"]
    assert len(final) == 1
    assert final[0]["state"] == "DONE"
    assert after_first == 2
    assert coros.fetches == after_first


def test_tick_evaluates_midnight_and_queues_one_settlement_intent(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    chain = FakeChainPort(wallet=WALLET)
    engine = make_engine(tmp_path, clock, chain=chain)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    quote = engine.place_stake(local_date="2026-11-18", request_id="stake")
    chain.record_deposit(
        nonce=quote["round"]["nonce"],
        amount_wei=10,
        tx_hash="0xdep",
        state="CONFIRMED",
        at=at(2026, 11, 18, 11),
    )
    engine.place_stake(
        local_date="2026-11-18", request_id="stake-confirm", tx_hash="0xdep"
    )
    engine.check_in(local_date="2026-11-18", steps=100, request_id="ci")
    scheduler = Scheduler(engine)

    clock.set(at(2026, 11, 19, 0, 1))
    first = scheduler.tick()
    scheduler.tick()

    assert engine.status("2026-11-18")["outcome"] == "HIT"
    with engine.repo.transaction() as conn:
        evaluations = conn.execute(
            "SELECT COUNT(*) AS value FROM evaluations WHERE local_date = '2026-11-18'"
        ).fetchone()["value"]
        settlements = conn.execute(
            "SELECT COUNT(*) AS value FROM chain_actions"
            " WHERE operation_key = 'settle:2026-11-18'"
        ).fetchone()["value"]
    assert evaluations == 1
    assert settlements == 1
    assert first["ok"] is True


def test_restart_skips_obsolete_reminder_instead_of_delivering_yesterday(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 0))
    notifier = RecordingNotifier()
    engine = make_engine(tmp_path, clock, notifier=notifier)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    scheduler = Scheduler(engine)
    scheduler.tick()
    assert notifier.messages == []

    clock.set(at(2026, 11, 19, 0, 5))
    scheduler.tick()

    reminders = [job for job in _jobs(engine) if job["kind"] == "REMINDER"]
    obsolete = [job for job in reminders if job["local_date"] == "2026-11-18"]
    assert obsolete and obsolete[0]["state"] == "SKIPPED"
    assert notifier.messages == []


def test_scheduler_runs_without_an_agent_conversation(tmp_path):
    clock = MutableClock(at(2026, 11, 18, 10, 7))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros=coros)
    engine.set_target(target=100, base_stake_wei=10, request_id="setup")
    scheduler = Scheduler(engine)

    result = scheduler.tick()

    assert result["ok"] is True
    assert any(item["kind"] == "INGEST" and item["state"] == "DONE" for item in result["ran"])
