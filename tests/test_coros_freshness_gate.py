from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest

from behaviour_os.coros_adapter import CorosAdapter, CredentialStore
from behaviour_os.errors import CorosUnavailable
from behaviour_os.models import ObservationInput
from behaviour_os.repository import SQLiteRepository
from behaviour_os.scheduler import Scheduler
from tests.support import FakeCorosPort, MutableClock, at, make_engine
from tests.test_coros_adapter import (
    AlwaysUnauthorizedTransport,
    RecordingAuthenticator,
    RecordingTransport,
    RotatingTransport,
)

FIXTURE_DAY = """Daily Health Data — Last 7 days
--- 20260315 ---
Steps: {steps} | Calories: 100 kcal | Exercise: 2 min | Floors: 1
Stress: Avg 30
"""


def _adapter_engine(tmp_path, clock, transport, authenticator=None):
    adapter = CorosAdapter(
        transport=transport,
        credentials=CredentialStore("access-1", "refresh-1"),
        authenticator=authenticator or RecordingAuthenticator(),
        clock=clock,
        sleep=lambda _seconds: None,
    )
    return make_engine(tmp_path, clock, coros=adapter), adapter


def test_unresolved_o1_coros_below_target_is_void_not_wearable_miss(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    engine, _ = _adapter_engine(tmp_path, clock, RecordingTransport())
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    displayed = engine.check(refresh=True)
    assert displayed["steps"] == 0
    assert displayed["source"] == "COROS"
    assert displayed["connectivity"]["state"] == "CONNECTED"
    assert displayed["precedence"]["freshness_status"] == "UNVERIFIED"
    assert "cannot determine MISS" in displayed["precedence"]["explanation"]

    clock.set(at(2026, 3, 16, 0, 1))
    frozen = engine.status("2026-03-15")

    assert frozen["outcome"] == "VOID"
    assert frozen["evaluation"]["absence_reason"] == "COROS_FRESHNESS_UNVERIFIED"
    assert frozen["evaluation"]["selected_source"] == "COROS"
    assert frozen["evaluation"]["selected_steps"] == 0
    assert frozen["outcome"] != "MISS"


def test_manual_fallback_below_target_is_a_manual_miss(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    engine, _ = _adapter_engine(tmp_path, clock, RecordingTransport())
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    engine.check(refresh=True)

    manual = engine.check_in(
        local_date="2026-03-15", steps=4_000, request_id="manual-1"
    )
    assert manual["precedence"]["coros_available"] is True
    assert "outcome fallback" in manual["precedence"]["explanation"]

    clock.set(at(2026, 3, 16, 0, 1))
    frozen = engine.status("2026-03-15")

    assert frozen["outcome"] == "MISS"
    assert (
        frozen["evaluation"]["absence_reason"]
        == "COROS_FRESHNESS_UNVERIFIED_MANUAL_FALLBACK"
    )
    assert frozen["evaluation"]["selected_source"] == "MANUAL"
    assert frozen["evaluation"]["selected_steps"] == 4_000


def test_manual_fallback_at_or_above_target_is_a_manual_hit(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    engine, _ = _adapter_engine(tmp_path, clock, RecordingTransport())
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    engine.check(refresh=True)
    engine.check_in(local_date="2026-03-15", steps=12_000, request_id="manual-1")

    clock.set(at(2026, 3, 16, 0, 1))
    frozen = engine.status("2026-03-15")

    assert frozen["outcome"] == "HIT"
    assert (
        frozen["evaluation"]["absence_reason"]
        == "COROS_FRESHNESS_UNVERIFIED_MANUAL_FALLBACK"
    )
    assert frozen["evaluation"]["selected_source"] == "MANUAL"


def test_verified_coros_below_target_can_still_miss(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    coros = FakeCorosPort()
    engine = make_engine(tmp_path, clock, coros=coros)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    coros.readings.append(
        ObservationInput(
            source="COROS",
            local_date=date(2026, 3, 15),
            steps=100,
            received_at=at(2026, 3, 15, 11, 0),
            external_id="verified-coros",
            freshness="VERIFIED",
        )
    )
    engine.check(refresh=True)

    clock.set(at(2026, 3, 16, 0, 1))

    assert engine.status("2026-03-15")["outcome"] == "MISS"


class SnapshotTransport:
    def __init__(self, texts) -> None:
        self.texts = list(texts)
        self.tokens: list[str] = []

    def fetch(self, access_token: str, days: int) -> str:
        self.tokens.append(access_token)
        if len(self.texts) > 1:
            return self.texts.pop(0)
        return self.texts[0]


def test_latest_coros_snapshot_wins_and_prior_snapshots_are_never_summed(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 9, 0))
    transport = SnapshotTransport(
        [FIXTURE_DAY.format(steps="3,000"), FIXTURE_DAY.format(steps="7,000")]
    )
    engine, _ = _adapter_engine(tmp_path, clock, transport)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    assert engine.check(refresh=True)["steps"] == 3_000
    clock.set(at(2026, 3, 15, 10, 0))
    latest = engine.check(refresh=True)

    assert latest["steps"] == 7_000
    record = engine.history("2026-03-15", "2026-03-15")["records"][0]
    assert [item["steps"] for item in record["observations"]] == [3_000, 7_000]
    assert record["selected_observation"]["steps"] == 7_000


def test_late_backfill_after_freeze_stays_visible_without_reopening_the_day(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    transport = SnapshotTransport(
        [FIXTURE_DAY.format(steps="0"), FIXTURE_DAY.format(steps="12,000")]
    )
    engine, _ = _adapter_engine(tmp_path, clock, transport)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    engine.check(refresh=True)

    clock.set(at(2026, 3, 16, 0, 1))
    assert engine.status("2026-03-15")["outcome"] == "VOID"

    clock.set(at(2026, 3, 16, 0, 5))
    engine.check(refresh=True)

    frozen = engine.status("2026-03-15")
    record = engine.history("2026-03-15", "2026-03-15")["records"][0]

    assert frozen["outcome"] == "VOID"
    assert record["late_backfill"] is True
    assert [item["steps"] for item in record["observations"]] == [0, 12_000]
    assert record["selected_observation"]["steps"] == 0


def test_check_surfaces_disconnected_state_and_never_invents_zero(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    transport = AlwaysUnauthorizedTransport()
    engine, _ = _adapter_engine(
        tmp_path, clock, transport, RecordingAuthenticator(fail=True)
    )
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")

    result = engine.check(refresh=True)

    assert result["steps"] is None
    assert result["gap"] is None
    assert result["connectivity"]["state"] == "DISCONNECTED"
    assert result["connectivity"]["reason"] == "REFRESH_FAILED"
    assert "opencode mcp auth coros" in result["connectivity"]["reconnect"]
    assert result["connectivity"]["last_successful_fetch_at"] is None


def test_check_without_refresh_still_reports_the_disconnected_state(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    engine, _ = _adapter_engine(
        tmp_path,
        clock,
        AlwaysUnauthorizedTransport(),
        RecordingAuthenticator(fail=True),
    )
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    assert (
        engine.check(refresh=True)["connectivity"]["state"] == "DISCONNECTED"
    )

    passive = engine.check()

    assert passive["connectivity"]["state"] == "DISCONNECTED"
    assert passive["connectivity"]["reason"] == "REFRESH_FAILED"
    assert passive["steps"] is None


def test_reconnect_resumes_reads_and_old_observations_keep_their_freshness(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    transport = RotatingTransport()
    engine, adapter = _adapter_engine(tmp_path, clock, transport)
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    engine.check(refresh=True)

    adapter._set_disconnected("REAUTH_REQUIRED")
    connectivity = engine.check(refresh=True)["connectivity"]
    assert connectivity["state"] == "DISCONNECTED"

    adapter.reconnect()
    assert engine.check(refresh=True)["steps"] == 0

    record = engine.history("2026-03-15", "2026-03-15")["records"][0]
    assert {item["freshness"] for item in record["observations"]} == {"UNVERIFIED"}


def test_only_normalized_steps_and_provenance_are_stored_or_rendered(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 9, 0))
    engine, _ = _adapter_engine(tmp_path, clock, RecordingTransport())
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    rendered_check = engine.check(refresh=True)

    with engine.repo.transaction() as conn:
        columns = [
            row["name"] for row in conn.execute("PRAGMA table_info(observations)")
        ]
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM observations WHERE source = 'COROS'"
            )
        ]

    assert "freshness" in columns
    assert not any(
        forbidden in column.lower()
        for column in columns
        for forbidden in ("token", "calorie", "exercise", "floor", "stress")
    )
    assert rows
    assert all(set(row) <= {
        "id",
        "source",
        "local_date",
        "steps",
        "received_at",
        "validation_status",
        "source_timestamp",
        "fixture_version",
        "external_id",
        "freshness",
    } for row in rows)

    rendered = json.dumps(rendered_check, sort_keys=True).lower()
    for forbidden in ("token", "refresh", "bearer", "calorie", "exercise", "stress"):
        assert forbidden not in rendered


def test_scheduler_stops_polling_invalid_credentials_after_one_failed_refresh(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 7))
    transport = AlwaysUnauthorizedTransport()
    engine, _ = _adapter_engine(
        tmp_path, clock, transport, RecordingAuthenticator(fail=True)
    )
    engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    scheduler = Scheduler(engine)

    scheduler.tick()
    clock.set(at(2026, 3, 15, 10, 22))
    scheduler.tick()

    with engine.repo.transaction() as conn:
        ingest_states = [
            row["state"]
            for row in conn.execute(
                "SELECT state FROM scheduled_jobs WHERE kind = 'INGEST' ORDER BY due_at"
            )
        ]

    assert ingest_states == ["FAILED", "FAILED"]
    assert transport.tokens == ["access-1"]


def test_existing_observations_table_is_migrated_for_freshness(tmp_path):
    db_path = tmp_path / "old.sqlite3"
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE observations ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " source TEXT NOT NULL, local_date TEXT NOT NULL,"
        " steps INTEGER NOT NULL CHECK (steps >= 0), received_at TEXT NOT NULL,"
        " validation_status TEXT NOT NULL, source_timestamp TEXT,"
        " fixture_version TEXT, external_id TEXT)"
    )
    connection.commit()
    connection.close()

    repository = SQLiteRepository(db_path)

    with repository.transaction() as conn:
        columns = [
            row["name"] for row in conn.execute("PRAGMA table_info(observations)")
        ]
    assert "freshness" in columns
