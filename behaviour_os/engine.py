from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from behaviour_os.errors import DomainError
from behaviour_os.repository import SQLiteRepository
from behaviour_os.timeutil import (
    HKT,
    SERVICE_TIMEZONE,
    iso_date,
    local_date_of,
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
