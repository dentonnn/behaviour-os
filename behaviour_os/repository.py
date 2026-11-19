from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from behaviour_os.errors import OperationalBlocker
from behaviour_os.timeutil import parse_timestamp, utc_iso

# Legacy rows may have been written with variable precision or local offsets.
# Normalizing the TEXT form on open keeps every SQL range/order comparison an
# instant comparison, so a pre-fix database cannot produce order-dependent
# outcomes.
_TIMESTAMP_COLUMNS = {
    "config_versions": ("id", ("created_at",)),
    "commitments": ("id", ("opened_at",)),
    "observations": ("id", ("received_at", "source_timestamp")),
    "evaluations": ("local_date", ("cutoff_at", "evaluated_at")),
    "request_log": ("request_id", ("created_at",)),
    "rounds": ("round_nonce", ("funded_at",)),
    "chain_actions": ("operation_key", ("updated_at",)),
    "claims": ("claim_id", ("created_at", "updated_at")),
    "reward_rules": ("version", ("created_at",)),
    "reward_events": ("event_id", ("created_at", "updated_at")),
    "scheduled_jobs": ("job_key", ("due_at", "updated_at")),
}


def _normalize_legacy_timestamps(conn) -> None:
    for table, (key, columns) in _TIMESTAMP_COLUMNS.items():
        selected = ", ".join((key, *columns))
        rows = conn.execute(f"SELECT {selected} FROM {table}").fetchall()
        for row in rows:
            updates = {}
            for column in columns:
                value = row[column]
                if value is None:
                    continue
                try:
                    canonical = utc_iso(parse_timestamp(str(value)))
                except (TypeError, ValueError):
                    continue
                if canonical != value:
                    updates[column] = canonical
            if not updates:
                continue
            assignments = ", ".join(f"{column} = ?" for column in updates)
            conn.execute(
                f"UPDATE {table} SET {assignments} WHERE {key} = ?",
                (*updates.values(), row[key]),
            )

SCHEMA = """
CREATE TABLE IF NOT EXISTS config_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target INTEGER NOT NULL CHECK (target > 0),
    base_stake_wei TEXT NOT NULL,
    timezone TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    effective_date TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS commitments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    local_date TEXT NOT NULL UNIQUE,
    target INTEGER NOT NULL,
    base_stake_wei TEXT NOT NULL,
    timezone TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    multiplier INTEGER NOT NULL,
    principal_wei TEXT NOT NULL,
    coverage TEXT NOT NULL,
    opened_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL CHECK (source IN ('COROS', 'MANUAL')),
    local_date TEXT NOT NULL,
    steps INTEGER NOT NULL CHECK (steps >= 0),
    received_at TEXT NOT NULL,
    validation_status TEXT NOT NULL,
    source_timestamp TEXT,
    fixture_version TEXT,
    external_id TEXT,
    freshness TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS observations_external
    ON observations(source, external_id)
    WHERE external_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS evaluations (
    local_date TEXT PRIMARY KEY,
    outcome TEXT NOT NULL CHECK (outcome IN ('HIT', 'MISS', 'VOID')),
    selected_observation_id INTEGER,
    absence_reason TEXT,
    cutoff_at TEXT NOT NULL,
    evaluated_at TEXT NOT NULL,
    streak_before INTEGER NOT NULL,
    streak_after INTEGER NOT NULL,
    miss_flag_before INTEGER NOT NULL,
    miss_flag_after INTEGER NOT NULL,
    target_snapshot INTEGER NOT NULL,
    multiplier_snapshot INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS request_log (
    request_id TEXT PRIMARY KEY,
    tool TEXT NOT NULL,
    args_fingerprint TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rounds (
    round_nonce INTEGER PRIMARY KEY,
    local_date TEXT NOT NULL UNIQUE,
    expected_amount_wei TEXT NOT NULL,
    depositor TEXT NOT NULL,
    payee TEXT NOT NULL,
    vault TEXT NOT NULL,
    chain_id TEXT NOT NULL,
    funding_state TEXT NOT NULL,
    deposited_amount_wei TEXT,
    funded_at TEXT,
    tx_hash TEXT,
    reconciliation_json TEXT
);

CREATE TABLE IF NOT EXISTS chain_actions (
    operation_key TEXT PRIMARY KEY,
    local_date TEXT,
    round_nonce INTEGER,
    kind TEXT NOT NULL,
    intent_json TEXT NOT NULL,
    state TEXT NOT NULL,
    tx_hash TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    receipt_json TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    local_date TEXT,
    round_nonce INTEGER,
    payee TEXT NOT NULL,
    amount_wei TEXT NOT NULL,
    state TEXT NOT NULL,
    operation_key TEXT,
    tx_hash TEXT,
    kind TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reward_rules (
    version TEXT PRIMARY KEY,
    milestone_days INTEGER NOT NULL,
    numerator INTEGER NOT NULL,
    denominator INTEGER NOT NULL CHECK (denominator > 0),
    cadence TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reward_events (
    event_id TEXT PRIMARY KEY,
    allocation_id TEXT UNIQUE,
    local_date TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    outcome TEXT NOT NULL,
    streak_after INTEGER NOT NULL,
    milestone_days INTEGER NOT NULL,
    numerator INTEGER NOT NULL,
    denominator INTEGER NOT NULL,
    pot_at_allocation_wei TEXT,
    amount_wei TEXT NOT NULL DEFAULT '0',
    state TEXT NOT NULL,
    reason TEXT,
    reward_id INTEGER,
    operation_key TEXT,
    claim_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_jobs (
    job_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    local_date TEXT NOT NULL,
    due_at TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT,
    updated_at TEXT NOT NULL
);
"""


class SQLiteRepository:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self.ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def ensure_schema(self) -> None:
        try:
            conn = self._connect()
        except sqlite3.Error as exc:
            raise OperationalBlocker(
                "DATABASE_FAILURE", f"cannot open the ledger database: {exc}"
            ) from exc
        try:
            conn.executescript(SCHEMA)
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(observations)")
            }
            if "freshness" not in columns:
                conn.execute("ALTER TABLE observations ADD COLUMN freshness TEXT")
            claim_columns = {
                row[1] for row in conn.execute("PRAGMA table_info(claims)")
            }
            if "kind" not in claim_columns:
                conn.execute("ALTER TABLE claims ADD COLUMN kind TEXT")
            _normalize_legacy_timestamps(conn)
            conn.commit()
        except sqlite3.Error as exc:
            raise OperationalBlocker(
                "DATABASE_FAILURE", f"cannot initialize the ledger schema: {exc}"
            ) from exc
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            conn = self._connect()
        except sqlite3.Error as exc:
            raise OperationalBlocker(
                "DATABASE_FAILURE", f"cannot open the ledger database: {exc}"
            ) from exc
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            raise OperationalBlocker(
                "DATABASE_FAILURE", f"ledger transaction failed: {exc}"
            ) from exc
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
