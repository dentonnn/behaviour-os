from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from behaviour_os.errors import CorosUnavailable, DomainError
from behaviour_os.models import ObservationInput
from behaviour_os.repository import SQLiteRepository
from behaviour_os.timeutil import (
    SERVICE_TIMEZONE,
    cutoff_at,
    iso_date,
    local_date_of,
    parse_date,
    utc_iso,
)

RULE_VERSION = "bos-rules-v1"


def _require_positive_int(value: Any, code: str, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError(code, f"{field} must be an integer")
    if value <= 0:
        raise DomainError(code, f"{field} must be positive")
    return value


def _fingerprint(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


class Engine:
    def __init__(self, db_path: Path | str, clock, coros, chain, notifier) -> None:
        self.repo = SQLiteRepository(db_path)
        self.clock = clock
        self.coros = coros
        self.chain = chain
        self.notifier = notifier

    def _today(self) -> date:
        return local_date_of(self.clock.now())

    def _replay_or_conflict(
        self, conn, request_id: str, tool: str, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT tool, args_fingerprint, response_json FROM request_log WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        if row is None:
            return None
        if row["tool"] != tool or row["args_fingerprint"] != _fingerprint(payload):
            raise DomainError(
                "REQUEST_ID_CONFLICT",
                f"request_id {request_id!r} was already used with different arguments",
            )
        return json.loads(row["response_json"])

    def _record_request(
        self,
        conn,
        request_id: str,
        tool: str,
        payload: dict[str, Any],
        response: dict[str, Any],
    ) -> None:
        conn.execute(
            "INSERT INTO request_log (request_id, tool, args_fingerprint, response_json, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                request_id,
                tool,
                _fingerprint(payload),
                json.dumps(response, sort_keys=True),
                utc_iso(self.clock.now()),
            ),
        )

    def _latest_config(self, conn):
        return conn.execute(
            "SELECT * FROM config_versions ORDER BY effective_date DESC LIMIT 1"
        ).fetchone()

    def _config_for(self, conn, day: date):
        return conn.execute(
            "SELECT * FROM config_versions WHERE effective_date <= ?"
            " ORDER BY effective_date DESC LIMIT 1",
            (iso_date(day),),
        ).fetchone()

    def _open_commitment(self, conn, day: date, config) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO commitments"
            " (local_date, target, base_stake_wei, timezone, rule_version,"
            "  multiplier, principal_wei, coverage, opened_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                iso_date(day),
                config["target"],
                config["base_stake_wei"],
                config["timezone"],
                config["rule_version"],
                1,
                config["base_stake_wei"],
                "UNFUNDED",
                utc_iso(self.clock.now()),
            ),
        )

    def set_target(
        self,
        target: int,
        base_stake_wei: int | None,
        request_id: str,
    ) -> dict[str, Any]:
        target = _require_positive_int(target, "INVALID_TARGET", "target")
        if base_stake_wei is not None:
            base_stake_wei = _require_positive_int(
                base_stake_wei, "INVALID_BASE_STAKE", "base_stake_wei"
            )
        payload = {"target": target, "base_stake_wei": base_stake_wei}

        with self.repo.transaction() as conn:
            replayed = self._replay_or_conflict(conn, request_id, "set_target", payload)
            if replayed is not None:
                return replayed

            today = self._today()
            latest = self._latest_config(conn)
            if latest is None:
                if base_stake_wei is None:
                    raise DomainError(
                        "BASE_STAKE_REQUIRED",
                        "initial setup requires a positive base_stake_wei",
                    )
                effective = today
                opened_today = True
            else:
                if base_stake_wei is None:
                    base_stake_wei = int(latest["base_stake_wei"])
                effective = today + timedelta(days=1)
                opened_today = False

            conn.execute(
                "INSERT INTO config_versions"
                " (target, base_stake_wei, timezone, rule_version, effective_date, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(effective_date) DO UPDATE SET"
                "  target = excluded.target,"
                "  base_stake_wei = excluded.base_stake_wei,"
                "  created_at = excluded.created_at",
                (
                    target,
                    str(base_stake_wei),
                    SERVICE_TIMEZONE,
                    RULE_VERSION,
                    iso_date(effective),
                    utc_iso(self.clock.now()),
                ),
            )
            config = self._config_for(conn, effective)
            if opened_today:
                self._open_commitment(conn, today, config)

            response = {
                "ok": True,
                "effective_date": iso_date(effective),
                "opened_today": opened_today,
                "target": target,
                "base_stake_wei": str(base_stake_wei),
                "timezone": SERVICE_TIMEZONE,
                "next_action": (
                    "Today's commitment is open. Check in before midnight."
                    if opened_today
                    else "The change applies from the next local calendar date."
                ),
            }
            self._record_request(conn, request_id, "set_target", payload, response)
            return response

    def _insert_observation(self, conn, observation: ObservationInput) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO observations"
            " (source, local_date, steps, received_at, validation_status,"
            "  source_timestamp, fixture_version, external_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                observation.source,
                iso_date(observation.local_date),
                observation.steps,
                utc_iso(observation.received_at),
                observation.validation_status,
                (
                    utc_iso(observation.source_timestamp)
                    if observation.source_timestamp is not None
                    else None
                ),
                observation.fixture_version,
                observation.external_id,
            ),
        )

    def _select_observation(self, conn, day: date, cutoff: str | None = None):
        sql = (
            "SELECT * FROM observations"
            " WHERE source = ? AND local_date = ? AND validation_status = 'VALID'"
            "   AND steps >= 0"
        )
        params: list[Any] = []
        if cutoff is not None:
            sql += " AND received_at < ?"
        sql += " ORDER BY received_at DESC, id DESC LIMIT 1"
        for source in ("COROS", "MANUAL"):
            args = [source, iso_date(day)]
            if cutoff is not None:
                args.append(cutoff)
            row = conn.execute(sql, args).fetchone()
            if row is not None:
                return row
        return None

    def _coverage(self, day: date) -> dict[str, Any]:
        state = self.chain.funding_coverage(iso_date(day))
        return {
            "state": state,
            "principal_wei": "0",
            "note": "No funding tool exists in this slice; coverage is UNFUNDED.",
        }

    def check_in(
        self, local_date: str, steps: int, request_id: str
    ) -> dict[str, Any]:
        day = parse_date(local_date)
        if isinstance(steps, bool) or not isinstance(steps, int):
            raise DomainError("INVALID_STEPS", "steps must be an integer")
        if steps < 0:
            raise DomainError("INVALID_STEPS", "steps must be nonnegative")
        payload = {"local_date": iso_date(day), "steps": steps}

        with self.repo.transaction() as conn:
            replayed = self._replay_or_conflict(conn, request_id, "check_in", payload)
            if replayed is not None:
                return replayed
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            today = self._today()
            if day != today:
                raise DomainError(
                    "DATE_NOT_TODAY",
                    "manual check-in is restricted to today's local date",
                )
            self._open_commitment(conn, today, self._config_for(conn, today))
            received_at = self.clock.now()
            if received_at >= cutoff_at(day):
                raise DomainError(
                    "AFTER_CUTOFF", "the cutoff for this local date has passed"
                )
            self._insert_observation(
                conn,
                ObservationInput(
                    source="MANUAL",
                    local_date=day,
                    steps=steps,
                    received_at=received_at,
                ),
            )
            coros_available = (
                conn.execute(
                    "SELECT 1 FROM observations WHERE source = 'COROS'"
                    " AND local_date = ? AND validation_status = 'VALID' AND steps >= 0"
                    " LIMIT 1",
                    (iso_date(day),),
                ).fetchone()
                is not None
            )
            response = {
                "ok": True,
                "effective_date": iso_date(day),
                "received_at": utc_iso(received_at),
                "source": "MANUAL",
                "steps": steps,
                "eligible_for_selection": not coros_available,
                "precedence": {
                    "coros_available": coros_available,
                    "explanation": (
                        "A usable COROS observation takes precedence over manual input."
                        if coros_available
                        else "No usable COROS observation; the manual check-in is eligible."
                    ),
                },
                "coverage": self._coverage(day),
                "next_action": "Check in again before midnight to correct the count.",
            }
            self._record_request(conn, request_id, "check_in", payload, response)
            return response

    def check(self, refresh: bool = False) -> dict[str, Any]:
        today = self._today()
        connectivity: dict[str, Any] = {
            "state": "CONNECTED",
            "last_fetch_at": None,
            "reason": None,
        }
        fetched: list[ObservationInput] = []
        if refresh:
            try:
                fetched = list(self.coros.fetch_daily_observations(days=7))
            except CorosUnavailable as exc:
                connectivity = {
                    "state": "DEGRADED",
                    "last_fetch_at": None,
                    "reason": str(exc),
                }
            else:
                connectivity["last_fetch_at"] = utc_iso(self.clock.now())

        with self.repo.transaction() as conn:
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            self._open_commitment(conn, today, self._config_for(conn, today))
            for observation in fetched:
                if observation.local_date == today:
                    self._insert_observation(conn, observation)
            commitment = conn.execute(
                "SELECT * FROM commitments WHERE local_date = ?", (iso_date(today),)
            ).fetchone()
            selected = self._select_observation(conn, today)
            steps = selected["steps"] if selected is not None else None
            source = selected["source"] if selected is not None else None
            gap = max(commitment["target"] - steps, 0) if steps is not None else None
            return {
                "ok": True,
                "effective_date": iso_date(today),
                "steps": steps,
                "source": source,
                "freshness": selected["received_at"] if selected is not None else None,
                "target": commitment["target"],
                "gap": gap,
                "cutoff": utc_iso(cutoff_at(today)),
                "connectivity": connectivity,
                "coverage": self._coverage(today),
                "next_action": (
                    "Keep moving; the cutoff is local midnight."
                    if gap
                    else "Submit a manual check-in before local midnight."
                ),
            }

    def status(self, local_date: str | None = None) -> dict[str, Any]:
        with self.repo.transaction() as conn:
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            day = self._today() if local_date is None else date.fromisoformat(local_date)
            commitment = conn.execute(
                "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
            ).fetchone()
            if commitment is None:
                config = self._config_for(conn, day)
                if config is None:
                    raise DomainError("NO_COMMITMENT", f"no commitment for {iso_date(day)}")
                self._open_commitment(conn, day, config)
                commitment = conn.execute(
                    "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
                ).fetchone()

            coverage = self.chain.funding_coverage(iso_date(day))
            return {
                "ok": True,
                "effective_date": iso_date(day),
                "goal": {
                    "target": commitment["target"],
                    "base_stake_wei": commitment["base_stake_wei"],
                    "multiplier": commitment["multiplier"],
                    "principal_wei": commitment["principal_wei"],
                    "timezone": commitment["timezone"],
                    "rule_version": commitment["rule_version"],
                },
                "outcome": "PENDING",
                "coverage": {
                    "state": coverage,
                    "principal_wei": "0",
                    "note": "No funding tool exists in this slice; coverage is UNFUNDED.",
                },
                "next_action": "Check in before local midnight.",
            }
