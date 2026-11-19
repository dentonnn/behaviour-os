from __future__ import annotations

import base64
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

    @staticmethod
    def _local_date(value: str) -> date:
        try:
            return parse_date(value)
        except (TypeError, ValueError) as exc:
            raise DomainError("INVALID_DATE", f"not a valid ISO local date: {value!r}") from exc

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

    def _open_commitment(self, conn, day: date, config):
        last_non_void = conn.execute(
            "SELECT outcome FROM evaluations WHERE outcome != 'VOID' AND local_date < ?"
            " ORDER BY local_date DESC LIMIT 1",
            (iso_date(day),),
        ).fetchone()
        multiplier = 2 if last_non_void is not None and last_non_void["outcome"] == "MISS" else 1
        principal = int(config["base_stake_wei"]) * multiplier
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
                multiplier,
                str(principal),
                "UNFUNDED",
                utc_iso(self.clock.now()),
            ),
        )
        return conn.execute(
            "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
        ).fetchone()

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

    def _state_before(self, conn, day: date) -> tuple[int, bool]:
        row = conn.execute(
            "SELECT streak_after, miss_flag_after FROM evaluations"
            " WHERE local_date < ? ORDER BY local_date DESC LIMIT 1",
            (iso_date(day),),
        ).fetchone()
        if row is None:
            return 0, False
        return row["streak_after"], bool(row["miss_flag_after"])

    def _evaluation_for(self, conn, day: date):
        return conn.execute(
            "SELECT * FROM evaluations WHERE local_date = ?", (iso_date(day),)
        ).fetchone()

    def _evaluate_day(self, conn, day: date, commitment) -> None:
        cutoff = utc_iso(cutoff_at(day))
        selected = self._select_observation(conn, day, cutoff)
        streak_before, miss_flag_before = self._state_before(conn, day)
        if selected is None:
            outcome = "VOID"
            absence_reason = "NO_USABLE_OBSERVATION"
            streak_after = streak_before
            miss_flag_after = miss_flag_before
        elif selected["steps"] >= commitment["target"]:
            outcome = "HIT"
            absence_reason = None
            streak_after = streak_before + 1
            miss_flag_after = False
        else:
            outcome = "MISS"
            absence_reason = None
            streak_after = 0
            miss_flag_after = True
        conn.execute(
            "INSERT INTO evaluations"
            " (local_date, outcome, selected_observation_id, absence_reason,"
            "  cutoff_at, evaluated_at, streak_before, streak_after,"
            "  miss_flag_before, miss_flag_after, target_snapshot, multiplier_snapshot)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                iso_date(day),
                outcome,
                selected["id"] if selected is not None else None,
                absence_reason,
                cutoff,
                utc_iso(self.clock.now()),
                streak_before,
                streak_after,
                int(miss_flag_before),
                int(miss_flag_after),
                commitment["target"],
                commitment["multiplier"],
            ),
        )

    def _advance(self, conn) -> None:
        first = conn.execute(
            "SELECT MIN(effective_date) AS first_date FROM config_versions"
        ).fetchone()["first_date"]
        if first is None:
            return
        today = self._today()
        day = parse_date(first)
        while day <= today:
            commitment = conn.execute(
                "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
            ).fetchone()
            if commitment is None:
                commitment = self._open_commitment(
                    conn, day, self._config_for(conn, day)
                )
            if day < today and self._evaluation_for(conn, day) is None:
                self._evaluate_day(conn, day, commitment)
            day += timedelta(days=1)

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
        day = self._local_date(local_date)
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
            self._advance(conn)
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
            self._advance(conn)
            for observation in fetched:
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
                    "Target reached; the result freezes at local midnight."
                    if gap == 0
                    else "Keep moving, or submit a manual check-in before local midnight."
                ),
            }

    def history(
        self,
        from_date: str,
        to_date: str,
        cursor: str | None = None,
        page_size: int = 50,
    ) -> dict[str, Any]:
        start = self._local_date(from_date)
        end = self._local_date(to_date)
        if start > end:
            raise DomainError("INVALID_RANGE", "from_date must not be after to_date")
        if isinstance(page_size, bool) or not isinstance(page_size, int):
            raise DomainError("INVALID_PAGE_SIZE", "page_size must be an integer")
        if page_size < 1:
            raise DomainError("INVALID_PAGE_SIZE", "page_size must be positive")
        page_size = min(page_size, 50)

        with self.repo.transaction() as conn:
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            self._advance(conn)
            if cursor is None:
                max_commitment_seq = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) AS value FROM commitments"
                ).fetchone()["value"]
                max_observation_seq = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) AS value FROM observations"
                ).fetchone()["value"]
                as_of = utc_iso(self.clock.now())
                after_date = None
                after_seq = 0
            else:
                snapshot = self._decode_cursor(cursor)
                if snapshot["from_date"] != iso_date(start) or snapshot["to_date"] != iso_date(end):
                    raise DomainError(
                        "INVALID_CURSOR", "cursor does not match the requested date range"
                    )
                max_commitment_seq = snapshot["max_commitment_seq"]
                max_observation_seq = snapshot["max_observation_seq"]
                as_of = snapshot["as_of"]
                after_date = snapshot["after_date"]
                after_seq = snapshot["after_seq"]

            rows = conn.execute(
                "SELECT * FROM commitments WHERE local_date >= ? AND local_date <= ?"
                " AND id <= ? ORDER BY local_date, id",
                (iso_date(start), iso_date(end), max_commitment_seq),
            ).fetchall()
            if after_date is not None:
                rows = [
                    row
                    for row in rows
                    if row["local_date"] > after_date
                    or (row["local_date"] == after_date and row["id"] > after_seq)
                ]
            page_rows = rows[:page_size]
            has_more = len(rows) > page_size
            next_cursor = None
            if has_more and page_rows:
                last = page_rows[-1]
                next_cursor = self._encode_cursor(
                    {
                        "from_date": iso_date(start),
                        "to_date": iso_date(end),
                        "max_commitment_seq": max_commitment_seq,
                        "max_observation_seq": max_observation_seq,
                        "as_of": as_of,
                        "after_date": last["local_date"],
                        "after_seq": last["id"],
                    }
                )
            return {
                "ok": True,
                "from_date": iso_date(start),
                "to_date": iso_date(end),
                "page_size": page_size,
                "records": [
                    self._history_record(conn, row, max_observation_seq, as_of)
                    for row in page_rows
                ],
                "has_more": has_more,
                "next_cursor": next_cursor,
                "next_action": (
                    "Request the next page with next_cursor."
                    if has_more
                    else "The requested range is complete."
                ),
            }

    @staticmethod
    def _encode_cursor(snapshot: dict[str, Any]) -> str:
        raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii")

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        try:
            raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
            snapshot = json.loads(raw)
        except Exception as exc:
            raise DomainError("INVALID_CURSOR", "cursor is not a valid history cursor") from exc
        required = {
            "from_date",
            "to_date",
            "max_commitment_seq",
            "max_observation_seq",
            "as_of",
            "after_date",
            "after_seq",
        }
        if not required.issubset(snapshot):
            raise DomainError("INVALID_CURSOR", "cursor is missing snapshot fields")
        return snapshot

    def _history_record(self, conn, commitment, max_observation_seq: int, as_of: str):
        day = parse_date(commitment["local_date"])
        cutoff = utc_iso(cutoff_at(day))
        evaluation = conn.execute(
            "SELECT * FROM evaluations WHERE local_date = ? AND evaluated_at <= ?",
            (commitment["local_date"], as_of),
        ).fetchone()
        observation_rows = conn.execute(
            "SELECT * FROM observations WHERE local_date = ? AND id <= ?"
            " ORDER BY received_at, id",
            (commitment["local_date"], max_observation_seq),
        ).fetchall()
        usable = [
            row
            for row in observation_rows
            if row["validation_status"] == "VALID" and row["steps"] >= 0
        ]
        selected = None
        if evaluation is not None and evaluation["selected_observation_id"] is not None:
            selected = next(
                (
                    row
                    for row in observation_rows
                    if row["id"] == evaluation["selected_observation_id"]
                ),
                None,
            )
        elif evaluation is None:
            for source in ("COROS", "MANUAL"):
                candidates = [row for row in usable if row["source"] == source]
                if candidates:
                    selected = max(
                        candidates, key=lambda row: (row["received_at"], row["id"])
                    )
                    break
        observations = [
            {
                "source": row["source"],
                "steps": row["steps"],
                "received_at": row["received_at"],
                "validation_status": row["validation_status"],
                "late": row["received_at"] >= cutoff,
                "selected": selected is not None and row["id"] == selected["id"],
            }
            for row in observation_rows
        ]
        evaluation_view = None
        if evaluation is not None:
            evaluation_view = {
                "cutoff": evaluation["cutoff_at"],
                "evaluated_at": evaluation["evaluated_at"],
                "absence_reason": evaluation["absence_reason"],
                "streak_before": evaluation["streak_before"],
                "streak_after": evaluation["streak_after"],
                "miss_flag_before": bool(evaluation["miss_flag_before"]),
                "miss_flag_after": bool(evaluation["miss_flag_after"]),
            }
        return {
            "local_date": commitment["local_date"],
            "sequence": commitment["id"],
            "commitment": {
                "target": commitment["target"],
                "base_stake_wei": commitment["base_stake_wei"],
                "multiplier": commitment["multiplier"],
                "principal_wei": commitment["principal_wei"],
                "timezone": commitment["timezone"],
                "rule_version": commitment["rule_version"],
                "opened_at": commitment["opened_at"],
            },
            "coverage": {
                "state": commitment["coverage"],
                "principal_wei": "0",
            },
            "outcome": evaluation["outcome"] if evaluation is not None else "PENDING",
            "evaluation": evaluation_view,
            "selected_observation": (
                {
                    "source": selected["source"],
                    "steps": selected["steps"],
                    "received_at": selected["received_at"],
                    "validation_status": selected["validation_status"],
                }
                if selected is not None
                else None
            ),
            "observations": observations,
            "late_backfill": any(item["late"] for item in observations),
        }

    def status(self, local_date: str | None = None) -> dict[str, Any]:
        with self.repo.transaction() as conn:
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            self._advance(conn)
            day = self._today() if local_date is None else self._local_date(local_date)
            commitment = conn.execute(
                "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
            ).fetchone()
            if commitment is None:
                raise DomainError("NO_COMMITMENT", f"no commitment for {iso_date(day)}")
            evaluation = self._evaluation_for(conn, day)
            selected = None
            if evaluation is not None and evaluation["selected_observation_id"] is not None:
                selected = conn.execute(
                    "SELECT * FROM observations WHERE id = ?",
                    (evaluation["selected_observation_id"],),
                ).fetchone()
            latest = conn.execute(
                "SELECT streak_after, miss_flag_after FROM evaluations"
                " ORDER BY local_date DESC LIMIT 1"
            ).fetchone()
            outcome = evaluation["outcome"] if evaluation is not None else "PENDING"
            evaluation_view = None
            if evaluation is not None:
                evaluation_view = {
                    "cutoff": evaluation["cutoff_at"],
                    "evaluated_at": evaluation["evaluated_at"],
                    "selected_source": selected["source"] if selected is not None else None,
                    "selected_steps": selected["steps"] if selected is not None else None,
                    "selected_received_at": (
                        selected["received_at"] if selected is not None else None
                    ),
                    "absence_reason": evaluation["absence_reason"],
                    "streak_before": evaluation["streak_before"],
                    "streak_after": evaluation["streak_after"],
                    "miss_flag_before": bool(evaluation["miss_flag_before"]),
                    "miss_flag_after": bool(evaluation["miss_flag_after"]),
                    "target_snapshot": evaluation["target_snapshot"],
                    "multiplier_snapshot": evaluation["multiplier_snapshot"],
                }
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
                "outcome": outcome,
                "evaluation": evaluation_view,
                "streak": {
                    "current": latest["streak_after"] if latest is not None else 0,
                    "miss_flag": bool(latest["miss_flag_after"]) if latest is not None else False,
                },
                "coverage": self._coverage(day),
                "next_action": (
                    "The day is frozen; no further input can change it."
                    if evaluation is not None
                    else "Check in before local midnight."
                ),
            }
