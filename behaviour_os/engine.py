from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from behaviour_os.errors import CorosUnavailable, DomainError, OperationalBlocker
from behaviour_os.models import ObservationInput
from behaviour_os.recovery_core import (
    OPERATOR_REVIEW_KEY,
    ActionEvidence,
    action_guidance,
    action_view,
    decide_action,
    is_operator_stop,
)
from behaviour_os.repository import SQLiteRepository
from behaviour_os.timeutil import (
    SERVICE_TIMEZONE,
    UTC,
    cutoff_at,
    iso_date,
    local_date_of,
    parse_date,
    parse_timestamp,
    parse_utc,
    utc_iso,
)

FUNDED_STATES = ("FUNDED",)
COVERAGE_WARNINGS = {
    "UNFUNDED": (
        "This day is UNFUNDED: there is no escrow consequence, but behavioural "
        "streak effects still apply."
    ),
    "PENDING": "A deposit is pending confirmation; it is not funded.",
    "REJECTED": "A deposit was rejected; it is not funded.",
    "MISMATCH": (
        "The deposited amount does not match the quote; the round is held for "
        "reconciliation and a VOID refund intent is recorded."
    ),
    "LATE": (
        "Funding was confirmed late, after the cutoff. The actual funding time is "
        "shown; it is not counted for this day."
    ),
}

RULE_VERSION = "bos-rules-v1"
REPEAT_MILESTONE_REASON = "REPEAT_MILESTONE_DISABLED"
MAX_EFFECT_PASSES = 4


@dataclass(frozen=True)
class RewardRule:
    version: str
    milestone_days: int
    numerator: int
    denominator: int = 2
    cadence: str = "FIRST_MILESTONE_ONLY"


ACCEPTED_REWARD_RULE = RewardRule(
    version="reward-rule-v1",
    milestone_days=7,
    numerator=1,
    denominator=2,
)

_OPERATION_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_OPERATION_LOCKS_GUARD = threading.Lock()


def _operation_lock(path: str, operation_key: str) -> threading.Lock:
    with _OPERATION_LOCKS_GUARD:
        return _OPERATION_LOCKS.setdefault((path, operation_key), threading.Lock())


def _recovery_state(state: str, reason: str | None) -> str:
    """Present the core's decision as the recovery-state vocabulary."""
    decision = decide_action(
        ActionEvidence(stored={"state": state, "reason": reason})
    )
    return action_view(decision, state, reason)


def _require_positive_int(value: Any, code: str, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError(code, f"{field} must be an integer")
    if value <= 0:
        raise DomainError(code, f"{field} must be positive")
    return value


def _fingerprint(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _observation_instant(value: Any):
    """Normalize a stored observation timestamp on read; None means unusable."""
    if value is None:
        return None
    try:
        return parse_timestamp(str(value))
    except (TypeError, ValueError):
        return None


class Engine:
    def __init__(
        self,
        db_path: Path | str,
        clock,
        coros,
        chain,
        notifier,
        reward_rule: RewardRule | None = ACCEPTED_REWARD_RULE,
    ) -> None:
        self.repo = SQLiteRepository(db_path)
        self.clock = clock
        self.coros = coros
        self.chain = chain
        self.notifier = notifier
        self.reward_rule = reward_rule
        self._last_now = None

    def _now(self):
        """Read the injected clock once per operation and reject a broken clock."""
        instant = self.clock.now()
        if not hasattr(instant, "tzinfo") or instant.tzinfo is None:
            raise OperationalBlocker(
                "CLOCK_MISCONFIGURED",
                "the service clock must return a timezone-aware datetime",
            )
        now = instant.astimezone(UTC)
        if self._last_now is not None and now < self._last_now:
            raise OperationalBlocker(
                "CLOCK_MISCONFIGURED",
                "the service clock moved backwards; refusing to write the ledger",
            )
        self._last_now = now
        return now

    def _today(self) -> date:
        return local_date_of(self._now())

    def _lock_for(self, operation_key: str) -> threading.Lock:
        return _operation_lock(self.repo.path, operation_key)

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
        response = json.loads(row["response_json"])
        return self._refresh_replay_response(conn, tool, payload, response)

    @staticmethod
    def _overlay_derived(cached: Any, current: Any) -> None:
        """Replace only the derived fields; the recorded payload stays verbatim."""
        if not isinstance(cached, dict) or not isinstance(current, dict):
            return
        cached["recovery_state"] = current.get("recovery_state")
        cached[OPERATOR_REVIEW_KEY] = current.get(OPERATOR_REVIEW_KEY)

    @classmethod
    def _overlay_claims(cls, cached: Any, current: Any) -> None:
        if not isinstance(cached, list):
            return
        by_id = {
            item.get("claim_id"): item
            for item in current
            if isinstance(item, dict)
        }
        for item in cached:
            if isinstance(item, dict) and item.get("claim_id") in by_id:
                cls._overlay_derived(item, by_id[item["claim_id"]])

    def _refresh_replay_response(
        self, conn, tool: str, payload: dict[str, Any], response: dict[str, Any]
    ) -> dict[str, Any]:
        """D34: replay the recorded outcome, derive guidance from current state."""
        if not isinstance(response, dict):
            return response
        try:
            if tool == "settle":
                day = self._local_date(payload["local_date"])
                settlement = self._settlement_view(conn, day)
                claims = self._claims_view(conn, day)
                reward = self._reward_view(conn, day)
                self._overlay_derived(response.get("settlement"), settlement)
                self._overlay_claims(response.get("claims"), claims)
                response["next_action"] = (
                    self._day_review_guidance(settlement, claims, reward)
                    or self._settlement_next_action(settlement)
                )
            elif tool == "claim":
                claims = self._all_claim_views(conn)
                self._overlay_claims(response.get("claims"), claims)
                current_by_id = {item["claim_id"]: item for item in claims}
                outstanding = []
                for item in response.get("claims", []):
                    if not isinstance(item, dict):
                        continue
                    current = current_by_id.get(item.get("claim_id"))
                    if current is not None:
                        self._overlay_derived(item, current)
                    if (
                        item.get("state") != "CONFIRMED"
                        or item.get(OPERATOR_REVIEW_KEY) is not None
                    ):
                        outstanding.append(item)
                response["outstanding"] = outstanding
                claim_guidance, _ = self._claim_next_action(claims)
                response["next_action"] = (
                    self._operator_review_guidance(*claims) or claim_guidance
                )
            else:
                guidance = self._persisted_operator_guidance(conn)
                if guidance is not None:
                    response["next_action"] = guidance
        except (KeyError, TypeError, ValueError):
            return response
        return response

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
                utc_iso(self._now()),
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

    def _ensure_reward_rule(self, conn) -> None:
        if self.reward_rule is None:
            return
        now = utc_iso(self._now())
        conn.execute(
            "INSERT OR IGNORE INTO reward_rules"
            " (version, milestone_days, numerator, denominator, cadence,"
            "  effective_date, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                self.reward_rule.version,
                self.reward_rule.milestone_days,
                self.reward_rule.numerator,
                self.reward_rule.denominator,
                self.reward_rule.cadence,
                iso_date(self._today()),
                now,
            ),
        )

    def _reward_rule(self, conn):
        if self.reward_rule is None:
            return None
        row = conn.execute(
            "SELECT * FROM reward_rules"
            " ORDER BY effective_date DESC, created_at DESC LIMIT 1"
        ).fetchone()
        if row is None:
            self._ensure_reward_rule(conn)
            row = conn.execute(
                "SELECT * FROM reward_rules"
                " ORDER BY effective_date DESC, created_at DESC LIMIT 1"
            ).fetchone()
        return row

    @staticmethod
    def _first_allocation_id(milestone_days: int) -> str:
        return f"reward:first-{milestone_days}-day"

    def _maybe_record_reward(self, conn, day: date) -> None:
        evaluation = self._evaluation_for(conn, day)
        if evaluation is None or evaluation["outcome"] != "HIT":
            return
        rule = self._reward_rule(conn)
        if rule is None:
            return
        milestone = int(rule["milestone_days"])
        streak_after = int(evaluation["streak_after"])
        if streak_after < milestone or streak_after % milestone != 0:
            return

        allocation_id = self._first_allocation_id(milestone)
        first = conn.execute(
            "SELECT * FROM reward_events WHERE allocation_id = ?",
            (allocation_id,),
        ).fetchone()
        now = utc_iso(self._now())
        if first is not None and first["local_date"] == iso_date(day):
            return
        if first is None:
            event_id = allocation_id
            event_allocation_id = allocation_id
            state = "ELIGIBLE"
            reason = None
            pot_at_reach = self._chain_pot_wei()
        else:
            event_id = f"reward:repeat:{iso_date(day)}"
            event_allocation_id = None
            state = "DISABLED"
            reason = REPEAT_MILESTONE_REASON
            pot_at_reach = None
        conn.execute(
            "INSERT OR IGNORE INTO reward_events"
            " (event_id, allocation_id, local_date, rule_version, outcome,"
            "  streak_after, milestone_days, numerator, denominator,"
            "  pot_at_allocation_wei, amount_wei, state, reason, reward_id,"
            "  operation_key, claim_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'HIT', ?, ?, ?, ?, ?, '0', ?, ?, NULL,"
            "  NULL, NULL, ?, ?)",
            (
                event_id,
                event_allocation_id,
                iso_date(day),
                rule["version"],
                streak_after,
                milestone,
                rule["numerator"],
                rule["denominator"],
                pot_at_reach,
                state,
                reason,
                now,
                now,
            ),
        )

    def _plan_reward_allocations(self, conn) -> None:
        if self._reward_rule(conn) is None:
            return
        events = conn.execute(
            "SELECT * FROM reward_events WHERE state = 'ELIGIBLE'"
            " ORDER BY local_date, event_id"
        ).fetchall()
        for event in events:
            now = utc_iso(self._now())
            snapshot = event["pot_at_allocation_wei"]
            if snapshot is None:
                snapshot = self._chain_pot_wei()
                conn.execute(
                    "UPDATE reward_events SET pot_at_allocation_wei = ?"
                    " WHERE event_id = ? AND pot_at_allocation_wei IS NULL",
                    (snapshot, event["event_id"]),
                )
            pot = int(snapshot)
            amount = pot * int(event["numerator"]) // int(event["denominator"])
            if amount <= 0:
                conn.execute(
                    "UPDATE reward_events SET state = 'ZERO_ALLOCATION',"
                    " reason = 'HALF_POT_INTEGER_ZERO', pot_at_allocation_wei = ?,"
                    " amount_wei = '0', updated_at = ? WHERE event_id = ?",
                    (str(pot), now, event["event_id"]),
                )
                continue

            pending_settlement = conn.execute(
                "SELECT 1 FROM chain_actions WHERE kind = 'SETTLE'"
                " AND local_date < ? AND state != 'CONFIRMED' LIMIT 1",
                (event["local_date"],),
            ).fetchone()
            if pending_settlement is not None:
                continue

            allocation_id = event["allocation_id"]
            if allocation_id is None:
                continue
            operation_key = f"reward:{allocation_id}"
            reward_id = conn.execute(
                "SELECT COALESCE(MAX(reward_id), 0) + 1 AS value FROM reward_events"
            ).fetchone()["value"]
            intent = {
                "kind": "REWARD",
                "allocation_id": allocation_id,
                "reward_id": int(reward_id),
                "amount_wei": str(amount),
                "pot_at_allocation_wei": str(pot),
                "rule_version": event["rule_version"],
                "local_date": event["local_date"],
            }
            conn.execute(
                "INSERT OR IGNORE INTO chain_actions"
                " (operation_key, local_date, round_nonce, kind, intent_json, state,"
                "  attempts, updated_at)"
                " VALUES (?, ?, NULL, 'REWARD', ?, 'QUEUED', 0, ?)",
                (
                    operation_key,
                    event["local_date"],
                    json.dumps(intent, sort_keys=True),
                    now,
                ),
            )
            conn.execute(
                "UPDATE reward_events SET state = 'QUEUED',"
                " pot_at_allocation_wei = ?, amount_wei = ?, reward_id = ?,"
                " operation_key = ?, updated_at = ? WHERE event_id = ?",
                (
                    str(pot),
                    str(amount),
                    int(reward_id),
                    operation_key,
                    now,
                    event["event_id"],
                ),
            )

    def _chain_pot_wei(self) -> str | None:
        reader = getattr(self.chain, "pot_wei", None)
        if not callable(reader):
            return None
        return str(reader())

    def _reward_send_gate(self, conn, action_row, intent) -> str | None:
        if self._reward_rule(conn) is None:
            return "REWARD_RULE_UNCONFIGURED"
        required = (
            "allocation_id",
            "local_date",
            "reward_id",
            "amount_wei",
            "pot_at_allocation_wei",
            "rule_version",
        )
        if any(intent.get(key) is None for key in required):
            return "REWARD_INTENT_INVALID"
        event = conn.execute(
            "SELECT * FROM reward_events WHERE operation_key = ?",
            (action_row["operation_key"],),
        ).fetchone()
        if event is None:
            return "REWARD_INTENT_INVALID"
        if (
            str(event["allocation_id"]) != str(intent["allocation_id"])
            or str(event["local_date"]) != str(intent["local_date"])
            or str(event["rule_version"]) != str(intent["rule_version"])
            or str(event["reward_id"]) != str(intent["reward_id"])
            or str(event["amount_wei"]) != str(intent["amount_wei"])
            or (
                event["pot_at_allocation_wei"] is not None
                and str(event["pot_at_allocation_wei"])
                != str(intent["pot_at_allocation_wei"])
            )
        ):
            return "REWARD_INTENT_INVALID"
        return None

    def _reward_rule_view(self, conn) -> dict[str, Any]:
        rule = self._reward_rule(conn)
        repeat = {
            "state": "DISABLED",
            "reason": REPEAT_MILESTONE_REASON,
        }
        if rule is None:
            return {
                "configured": False,
                "version": None,
                "milestone_days": None,
                "numerator": None,
                "denominator": None,
                "cadence": None,
                "repeat_cadence": repeat,
            }
        return {
            "configured": True,
            "version": rule["version"],
            "milestone_days": rule["milestone_days"],
            "numerator": rule["numerator"],
            "denominator": rule["denominator"],
            "cadence": rule["cadence"],
            "repeat_cadence": repeat,
        }

    def _reward_view(self, conn, day: date) -> dict[str, Any]:
        rule = self._reward_rule(conn)
        rule_view = self._reward_rule_view(conn)
        evaluation = self._evaluation_for(conn, day)
        event = conn.execute(
            "SELECT * FROM reward_events WHERE local_date = ?"
            " ORDER BY created_at DESC, event_id DESC LIMIT 1",
            (iso_date(day),),
        ).fetchone()
        streak_after = int(evaluation["streak_after"]) if evaluation else 0

        if rule is None:
            eligibility = {
                "state": "DISABLED",
                "reason": "REWARD_RULE_UNCONFIGURED",
            }
        elif event is not None:
            eligibility = {"state": event["state"], "reason": event["reason"]}
        elif evaluation is None:
            eligibility = {"state": "PENDING", "reason": None}
        else:
            milestone = int(rule["milestone_days"])
            if streak_after > 0 and streak_after % milestone == 0:
                remaining = 0
            else:
                remaining = milestone - (streak_after % milestone)
            eligibility = {
                "state": "IN_PROGRESS",
                "reason": None,
                "streak_after": streak_after,
                "days_to_milestone": remaining,
            }

        event_view = None
        if event is not None:
            review = None
            if event["operation_key"]:
                action = conn.execute(
                    "SELECT receipt_json FROM chain_actions WHERE operation_key = ?",
                    (event["operation_key"],),
                ).fetchone()
                if action is not None and action["receipt_json"]:
                    try:
                        review = json.loads(action["receipt_json"]).get(
                            OPERATOR_REVIEW_KEY
                        )
                    except (TypeError, ValueError):
                        review = None
            event_view = {
                "event_id": event["event_id"],
                "allocation_id": event["allocation_id"],
                "local_date": event["local_date"],
                "rule_version": event["rule_version"],
                "milestone_days": event["milestone_days"],
                "streak_after": event["streak_after"],
                "pot_at_allocation_wei": event["pot_at_allocation_wei"],
                "amount_wei": event["amount_wei"],
                "state": event["state"],
                "reason": event["reason"],
                "recovery_state": (
                    "OPERATOR_REVIEW"
                    if review is not None
                    else _recovery_state(event["state"], event["reason"])
                ),
                "reward_id": event["reward_id"],
                "operation_key": event["operation_key"],
                "claim_id": event["claim_id"],
                OPERATOR_REVIEW_KEY: review,
            }
        return {
            "rule": rule_view,
            "streak_after": streak_after,
            "eligibility": eligibility,
            "allocation": event_view,
            "pot_wei": self._chain_pot_wei(),
        }

    def _chain_identity(self) -> dict[str, str]:
        try:
            return dict(self.chain.identity())
        except AttributeError:
            return {
                "chain_id": "unknown",
                "vault": "unknown",
                "depositor": "unknown",
                "payee": "unknown",
                "settler": "unknown",
            }

    def _ensure_round(self, conn, day: date, commitment):
        row = conn.execute(
            "SELECT * FROM rounds WHERE local_date = ?", (iso_date(day),)
        ).fetchone()
        if row is not None:
            return row
        identity = self._chain_identity()
        nonce = conn.execute(
            "SELECT COALESCE(MAX(round_nonce), 0) + 1 AS value FROM rounds"
        ).fetchone()["value"]
        conn.execute(
            "INSERT OR IGNORE INTO rounds"
            " (round_nonce, local_date, expected_amount_wei, depositor, payee,"
            "  vault, chain_id, funding_state)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                nonce,
                iso_date(day),
                str(commitment["principal_wei"]),
                identity["depositor"],
                identity["payee"],
                identity["vault"],
                str(identity["chain_id"]),
                "UNFUNDED",
            ),
        )
        return conn.execute(
            "SELECT * FROM rounds WHERE local_date = ?", (iso_date(day),)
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
                utc_iso(self._now()),
            ),
        )
        commitment = conn.execute(
            "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
        ).fetchone()
        self._ensure_round(conn, day, commitment)
        return commitment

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
                    utc_iso(self._now()),
                ),
            )
            config = self._config_for(conn, effective)
            if opened_today:
                self._open_commitment(conn, today, config)

            review_guidance = self._persisted_operator_guidance(conn)
            response = {
                "ok": True,
                "effective_date": iso_date(effective),
                "opened_today": opened_today,
                "target": target,
                "base_stake_wei": str(base_stake_wei),
                "timezone": SERVICE_TIMEZONE,
                "next_action": review_guidance
                or (
                    "Today's commitment is open. Check in before midnight."
                    if opened_today
                    else "The change applies from the next local calendar date."
                ),
            }
            self._record_request(conn, request_id, "set_target", payload, response)
            return response

    def _insert_observation(self, conn, observation: ObservationInput) -> None:
        freshness = observation.freshness
        if freshness is None and observation.source == "COROS":
            freshness = "UNVERIFIED"
        conn.execute(
            "INSERT OR IGNORE INTO observations"
            " (source, local_date, steps, received_at, validation_status,"
            "  source_timestamp, fixture_version, external_id, freshness)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                freshness,
            ),
        )

    def _select_observation(
        self,
        conn,
        day: date,
        cutoff: str | None = None,
        sources: tuple[str, ...] = ("COROS", "MANUAL"),
    ):
        sql = (
            "SELECT * FROM observations"
            " WHERE source = ? AND local_date = ? AND validation_status = 'VALID'"
            "   AND steps >= 0"
        )
        cutoff_instant = _observation_instant(cutoff) if cutoff is not None else None
        for source in sources:
            rows = conn.execute(sql, (source, iso_date(day))).fetchall()
            usable = []
            for row in rows:
                instant = _observation_instant(row["received_at"])
                if instant is None:
                    continue
                if cutoff_instant is not None and instant >= cutoff_instant:
                    continue
                usable.append((instant, row["id"], row))
            if usable:
                usable.sort(key=lambda item: (item[0], item[1]), reverse=True)
                return usable[0][2]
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
        determining = selected
        streak_before, miss_flag_before = self._state_before(conn, day)
        absence_reason = None
        if selected is None:
            outcome = "VOID"
            absence_reason = "NO_USABLE_OBSERVATION"
        elif selected["steps"] >= commitment["target"]:
            outcome = "HIT"
        elif (
            selected["source"] == "COROS"
            and selected["freshness"] != "VERIFIED"
        ):
            manual = self._select_observation(
                conn, day, cutoff, sources=("MANUAL",)
            )
            if manual is None:
                outcome = "VOID"
                absence_reason = "COROS_FRESHNESS_UNVERIFIED"
            else:
                determining = manual
                absence_reason = "COROS_FRESHNESS_UNVERIFIED_MANUAL_FALLBACK"
                outcome = (
                    "HIT"
                    if manual["steps"] >= commitment["target"]
                    else "MISS"
                )
        else:
            outcome = "MISS"

        if outcome == "HIT":
            streak_after = streak_before + 1
            miss_flag_after = False
        elif outcome == "MISS":
            streak_after = 0
            miss_flag_after = True
        else:
            streak_after = streak_before
            miss_flag_after = miss_flag_before

        conn.execute(
            "INSERT INTO evaluations"
            " (local_date, outcome, selected_observation_id, absence_reason,"
            "  cutoff_at, evaluated_at, streak_before, streak_after,"
            "  miss_flag_before, miss_flag_after, target_snapshot, multiplier_snapshot)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                iso_date(day),
                outcome,
                determining["id"] if determining is not None else None,
                absence_reason,
                cutoff,
                utc_iso(self._now()),
                streak_before,
                streak_after,
                int(miss_flag_before),
                int(miss_flag_after),
                commitment["target"],
                commitment["multiplier"],
            ),
        )
        self._queue_settlement(conn, day, commitment, outcome)

    def _queue_settlement(self, conn, day: date, commitment, outcome: str) -> None:
        round_row = self._ensure_round(conn, day, commitment)
        if round_row["funding_state"] not in FUNDED_STATES:
            return
        operation_key = f"settle:{iso_date(day)}"
        intent = {
            "kind": "SETTLE",
            "outcome": outcome,
            "round_nonce": round_row["round_nonce"],
            "chain_id": round_row["chain_id"],
            "vault": round_row["vault"],
        }
        conn.execute(
            "INSERT OR IGNORE INTO chain_actions"
            " (operation_key, local_date, round_nonce, kind, intent_json, state,"
            "  attempts, updated_at)"
            " VALUES (?, ?, ?, 'SETTLE', ?, 'QUEUED', 0, ?)",
            (
                operation_key,
                iso_date(day),
                round_row["round_nonce"],
                json.dumps(intent, sort_keys=True),
                utc_iso(self._now()),
            ),
        )

    def _queue_claim(self, conn, claim_row, now) -> None:
        operation_key = f"claim:{claim_row['claim_id']}"
        intent = {
            "kind": "CLAIM",
            "claim_id": claim_row["claim_id"],
            "payee": claim_row["payee"],
            "amount_wei": claim_row["amount_wei"],
        }
        conn.execute(
            "INSERT OR IGNORE INTO chain_actions"
            " (operation_key, local_date, round_nonce, kind, intent_json, state,"
            "  attempts, updated_at)"
            " VALUES (?, ?, ?, 'CLAIM', ?, 'QUEUED', 0, ?)",
            (
                operation_key,
                claim_row["local_date"],
                claim_row["round_nonce"],
                json.dumps(intent, sort_keys=True),
                utc_iso(now),
            ),
        )

    def _advance(self, conn, now=None) -> None:
        first = conn.execute(
            "SELECT MIN(effective_date) AS first_date FROM config_versions"
        ).fetchone()["first_date"]
        if first is None:
            return
        today = local_date_of(now) if now is not None else self._today()
        day = parse_date(first)
        while day <= today:
            commitment = conn.execute(
                "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
            ).fetchone()
            if commitment is None:
                commitment = self._open_commitment(
                    conn, day, self._config_for(conn, day)
                )
            else:
                self._ensure_round(conn, day, commitment)
            if day < today:
                self._refresh_funding(conn, day)
                evaluation = self._evaluation_for(conn, day)
                if evaluation is None:
                    self._evaluate_day(conn, day, commitment)
                else:
                    self._queue_settlement(
                        conn, day, commitment, evaluation["outcome"]
                    )
                self._maybe_record_reward(conn, day)
            day += timedelta(days=1)
        self._plan_reward_allocations(conn)

    def _refresh_funding(self, conn, day: date):
        commitment = conn.execute(
            "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
        ).fetchone()
        if commitment is None:
            return None
        round_row = self._ensure_round(conn, day, commitment)
        if round_row["funding_state"] in ("FUNDED", "MISMATCH", "LATE"):
            return round_row
        observed = self.chain.observe_deposit(int(round_row["round_nonce"]))
        state = observed.get("state", "MISSING")
        if state not in ("CONFIRMED", "PENDING", "REJECTED"):
            return round_row
        if state != "CONFIRMED":
            self._set_round_state(conn, round_row, state, observed)
            return conn.execute(
                "SELECT * FROM rounds WHERE round_nonce = ?",
                (round_row["round_nonce"],),
            ).fetchone()
        amount = int(observed["amount_wei"])
        expected = int(round_row["expected_amount_wei"])
        funded_at = observed.get("at")
        if amount != expected:
            reconciliation = {
                "reason": "FUNDING_MISMATCH",
                "expected_wei": str(expected),
                "observed_wei": str(amount),
                "refund_intent": "VOID",
                "operation_key": f"refund:{round_row['round_nonce']}:mismatch",
                "tx_hash": observed.get("tx_hash"),
            }
            self._set_round_state(
                conn,
                round_row,
                "MISMATCH",
                observed,
                reconciliation=reconciliation,
            )
            conn.execute(
                "INSERT OR IGNORE INTO chain_actions"
                " (operation_key, local_date, round_nonce, kind, intent_json, state,"
                "  attempts, updated_at)"
                " VALUES (?, ?, ?, 'REFUND', ?, 'QUEUED', 0, ?)",
                (
                    reconciliation["operation_key"],
                    iso_date(day),
                    round_row["round_nonce"],
                    json.dumps(reconciliation, sort_keys=True),
                    utc_iso(self._now()),
                ),
            )
        elif funded_at is not None and parse_utc(funded_at) >= cutoff_at(day):
            self._set_round_state(conn, round_row, "LATE", observed)
        else:
            self._set_round_state(conn, round_row, "FUNDED", observed)
        return conn.execute(
            "SELECT * FROM rounds WHERE round_nonce = ?",
            (round_row["round_nonce"],),
        ).fetchone()

    def _set_round_state(
        self, conn, round_row, state: str, observed: dict[str, Any], reconciliation=None
    ) -> None:
        conn.execute(
            "UPDATE rounds SET funding_state = ?, deposited_amount_wei = ?,"
            " funded_at = ?, tx_hash = ?, reconciliation_json = ?"
            " WHERE round_nonce = ?",
            (
                state,
                (
                    str(observed["amount_wei"])
                    if observed.get("amount_wei") is not None
                    else None
                ),
                observed.get("at"),
                observed.get("tx_hash"),
                json.dumps(reconciliation, sort_keys=True) if reconciliation else None,
                round_row["round_nonce"],
            ),
        )
        conn.execute(
            "UPDATE commitments SET coverage = ? WHERE local_date = ?",
            (state, round_row["local_date"]),
        )

    def _coverage(self, conn, day: date) -> dict[str, Any]:
        commitment = conn.execute(
            "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
        ).fetchone()
        round_row = self._ensure_round(conn, day, commitment)
        state = round_row["funding_state"]
        principal = (
            str(round_row["deposited_amount_wei"])
            if state in FUNDED_STATES and round_row["deposited_amount_wei"] is not None
            else "0"
        )
        reconciliation = (
            json.loads(round_row["reconciliation_json"])
            if round_row["reconciliation_json"]
            else None
        )
        return {
            "state": state,
            "principal_wei": principal,
            "quoted_principal_wei": str(commitment["principal_wei"]),
            "round_nonce": round_row["round_nonce"],
            "chain_id": round_row["chain_id"],
            "vault": round_row["vault"],
            "depositor": round_row["depositor"],
            "payee": round_row["payee"],
            "funded_at": round_row["funded_at"],
            "warning": COVERAGE_WARNINGS.get(state),
            "reconciliation": reconciliation,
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
            received_at = self._now()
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
                        "A usable COROS observation takes precedence for display; "
                        "while O1 freshness is unverified, a below-target COROS "
                        "reading cannot determine MISS, so this manual check-in "
                        "remains the outcome fallback."
                        if coros_available
                        else "No usable COROS observation; the manual check-in is eligible."
                    ),
                },
                "coverage": self._coverage(conn, day),
                "next_action": self._persisted_operator_guidance(conn)
                or "Check in again before midnight to correct the count.",
            }
            self._record_request(conn, request_id, "check_in", payload, response)
            return response

    def _current_connectivity(self) -> dict[str, Any]:
        reader = getattr(self.coros, "connection_status", None)
        if callable(reader):
            return dict(reader())
        return {
            "state": "CONNECTED",
            "reason": None,
            "last_fetch_at": None,
            "last_successful_fetch_at": None,
            "reconnect": None,
        }

    def _success_connectivity(self) -> dict[str, Any]:
        connectivity = self._current_connectivity()
        now = utc_iso(self._now())
        connectivity["state"] = "CONNECTED"
        connectivity["reason"] = None
        connectivity["reconnect"] = None
        connectivity["last_fetch_at"] = now
        if connectivity.get("last_successful_fetch_at") is None:
            connectivity["last_successful_fetch_at"] = now
        return connectivity

    def check(self, refresh: bool = False) -> dict[str, Any]:
        today = self._today()
        connectivity: dict[str, Any] = self._current_connectivity()
        fetched: list[ObservationInput] = []
        if refresh:
            try:
                fetched = list(self.coros.fetch_daily_observations(days=7))
            except CorosUnavailable as exc:
                previous = self._current_connectivity()
                connectivity = {
                    "state": exc.state,
                    "reason": exc.reason or str(exc),
                    "last_fetch_at": previous.get("last_fetch_at"),
                    "last_successful_fetch_at": previous.get(
                        "last_successful_fetch_at"
                    ),
                    "reconnect": exc.reconnect
                    or previous.get("reconnect"),
                }
            else:
                connectivity = self._success_connectivity()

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
            freshness_status = (
                selected["freshness"] if selected is not None else None
            )
            gap = max(commitment["target"] - steps, 0) if steps is not None else None
            if selected is None:
                explanation = (
                    "No usable COROS or manual observation exists; the day is "
                    "unavailable rather than zero."
                )
            elif selected["source"] == "MANUAL":
                explanation = (
                    "No usable COROS observation exists; the manual check-in is "
                    "eligible fallback."
                )
            elif selected["steps"] >= commitment["target"]:
                explanation = "A usable COROS observation takes precedence."
            elif freshness_status == "VERIFIED":
                explanation = (
                    "The freshness-verified COROS reading determines the outcome."
                )
            else:
                explanation = (
                    "COROS freshness is unverified (O1 open); this below-target "
                    "reading cannot determine MISS, so a manual check-in or VOID "
                    "applies at cutoff."
                )
            return {
                "ok": True,
                "effective_date": iso_date(today),
                "steps": steps,
                "source": source,
                "freshness": selected["received_at"] if selected is not None else None,
                "freshness_status": freshness_status,
                "precedence": {
                    "source": source,
                    "coros_available": source == "COROS",
                    "freshness_status": freshness_status,
                    "explanation": explanation,
                },
                "target": commitment["target"],
                "gap": gap,
                "cutoff": utc_iso(cutoff_at(today)),
                "connectivity": connectivity,
                "coverage": self._coverage(conn, today),
                "next_action": self._persisted_operator_guidance(conn)
                or (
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
                as_of = utc_iso(self._now())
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
            records = [
                self._history_record(conn, row, max_observation_seq, as_of)
                for row in page_rows
            ]
            review_guidance = next(
                (
                    guidance
                    for guidance in (
                        self._day_review_guidance(
                            record["settlement"], record["claims"], record["reward"]
                        )
                        for record in records
                    )
                    if guidance
                ),
                None,
            )
            return {
                "ok": True,
                "from_date": iso_date(start),
                "to_date": iso_date(end),
                "page_size": page_size,
                "reward_rule": self._reward_rule_view(conn),
                "records": records,
                "has_more": has_more,
                "next_cursor": next_cursor,
                "next_action": review_guidance
                or (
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
            "SELECT * FROM observations WHERE local_date = ? AND id <= ?",
            (commitment["local_date"], max_observation_seq),
        ).fetchall()
        observation_rows = sorted(
            observation_rows,
            key=lambda row: (
                _observation_instant(row["received_at"]) or parse_timestamp(
                    "1970-01-01T00:00:00Z"
                ),
                row["id"],
            ),
        )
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
                        candidates,
                        key=lambda row: (
                            _observation_instant(row["received_at"]),
                            row["id"],
                        ),
                    )
                    break
        observations = [
            {
                "source": row["source"],
                "steps": row["steps"],
                "received_at": row["received_at"],
                "validation_status": row["validation_status"],
                "freshness": row["freshness"],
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
            "coverage": self._coverage(conn, day),
            "settlement": self._settlement_view(conn, day),
            "claims": self._claims_view(conn, day),
            "reward": self._reward_view(conn, day),
            "outcome": evaluation["outcome"] if evaluation is not None else "PENDING",
            "evaluation": evaluation_view,
            "selected_observation": (
                {
                    "source": selected["source"],
                    "steps": selected["steps"],
                    "received_at": selected["received_at"],
                    "validation_status": selected["validation_status"],
                    "freshness": selected["freshness"],
                }
                if selected is not None
                else None
            ),
            "observations": observations,
            "late_backfill": any(item["late"] for item in observations),
        }

    @staticmethod
    def _action_reason(conn, operation_key: str | None) -> str | None:
        if not operation_key:
            return None
        row = conn.execute(
            "SELECT receipt_json FROM chain_actions WHERE operation_key = ?",
            (operation_key,),
        ).fetchone()
        if row is None or not row["receipt_json"]:
            return None
        try:
            return json.loads(row["receipt_json"]).get("reason")
        except (TypeError, ValueError):
            return None

    def _settlement_view(self, conn, day: date):
        row = conn.execute(
            "SELECT * FROM chain_actions WHERE operation_key = ?",
            (f"settle:{iso_date(day)}",),
        ).fetchone()
        if row is None:
            return None
        intent = json.loads(row["intent_json"])
        raw = json.loads(row["receipt_json"]) if row["receipt_json"] else {}
        receipt = raw.get("receipt") if isinstance(raw, dict) else None
        review = (
            raw.get(OPERATOR_REVIEW_KEY) if isinstance(raw, dict) else None
        )
        return {
            "operation_key": row["operation_key"],
            "kind": row["kind"],
            "state": row["state"],
            "recovery_state": (
                "OPERATOR_REVIEW"
                if review is not None
                else _recovery_state(row["state"], raw.get("reason"))
            ),
            "reason": raw.get("reason"),
            "outcome": intent.get("outcome"),
            "chain_outcome": raw.get("chain_outcome"),
            "round_nonce": row["round_nonce"],
            "chain_id": intent.get("chain_id"),
            "vault": intent.get("vault"),
            "tx_hash": row["tx_hash"],
            "nonce": raw.get("nonce"),
            "attempts": row["attempts"],
            "block_number": raw.get("block_number"),
            "block_hash": raw.get("block_hash"),
            "confirmations": raw.get("confirmations"),
            "superseded_tx_hashes": raw.get("superseded_tx_hashes", []),
            "receipt": receipt,
            OPERATOR_REVIEW_KEY: raw.get(OPERATOR_REVIEW_KEY),
        }

    def _claim_reason_and_state(self, conn, row) -> tuple[str | None, str]:
        reason = self._action_reason(conn, row["operation_key"])
        return reason, _recovery_state(row["state"], reason)

    @staticmethod
    def _claim_decision_evidence(item: dict[str, Any]) -> dict[str, Any]:
        review = item.get(OPERATOR_REVIEW_KEY)
        if isinstance(review, dict):
            return {"state": review.get("state"), "reason": review.get("reason")}
        return {"state": item.get("state"), "reason": item.get("reason")}

    @classmethod
    def _operator_review_guidance(cls, *items: Any) -> str | None:
        for item in items:
            if not isinstance(item, dict):
                continue
            decision = decide_action(
                ActionEvidence(stored=cls._claim_decision_evidence(item))
            )
            if is_operator_stop(decision):
                return action_guidance(decision)
        return None

    @classmethod
    def _persisted_operator_guidance(
        cls, conn, day: date | None = None
    ) -> str | None:
        """Derive guidance from annotations in SQLite, the durable source.

        The adapter cache is a freshness aid, never the record of a sticky
        operator warning; this query remains valid when that cache is absent.
        """
        if day is None:
            rows = conn.execute(
                "SELECT receipt_json FROM chain_actions ORDER BY operation_key"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT receipt_json FROM chain_actions WHERE local_date = ?"
                " ORDER BY operation_key",
                (iso_date(day),),
            ).fetchall()
        for row in rows:
            if not row["receipt_json"]:
                continue
            try:
                stored = json.loads(row["receipt_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(stored, dict):
                continue
            if stored.get(OPERATOR_REVIEW_KEY) is None:
                continue
            guidance = cls._operator_review_guidance(stored)
            if guidance is not None:
                return guidance
        return None

    def operator_review_guidance(self) -> str | None:
        with self.repo.transaction() as conn:
            return self._persisted_operator_guidance(conn)

    @classmethod
    def _day_review_guidance(
        cls, settlement: Any, claims: Any, reward: Any
    ) -> str | None:
        allocation = reward.get("allocation") if isinstance(reward, dict) else None
        return cls._operator_review_guidance(
            settlement, *(claims or ()), allocation
        )

    def _claims_view(self, conn, day: date) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM claims WHERE local_date = ? ORDER BY claim_id",
            (iso_date(day),),
        ).fetchall()
        return [self._claim_view(conn, row) for row in rows]

    def _apply_action_result(self, conn, action_row, result: dict[str, Any], now) -> None:
        state = result.get("state", "FAILED")
        if action_row["kind"] == "SETTLE" and state == "CONFIRMED":
            intent = json.loads(action_row["intent_json"])
            onchain_outcome = result.get("outcome")
            if onchain_outcome is not None and onchain_outcome != intent.get("outcome"):
                state = "MISMATCH"
                result = dict(result)
                result.update(
                    {
                        "state": "MISMATCH",
                        "reason": "ONCHAIN_OUTCOME_MISMATCH",
                        "chain_outcome": onchain_outcome,
                    }
                )
        conn.execute(
            "UPDATE chain_actions SET state = ?, tx_hash = ?, attempts = attempts + 1,"
            " receipt_json = ?, updated_at = ? WHERE operation_key = ?",
            (
                state,
                result.get("tx_hash"),
                json.dumps(result, sort_keys=True),
                utc_iso(now),
                action_row["operation_key"],
            ),
        )
        if action_row["kind"] == "SETTLE" and state != "CONFIRMED":
            refund_claim_id = f"claim:{action_row['round_nonce']}:refund"
            conn.execute(
                "DELETE FROM claims WHERE claim_id = ? AND state != 'CONFIRMED'",
                (refund_claim_id,),
            )
            conn.execute(
                "DELETE FROM chain_actions WHERE operation_key = ?",
                (f"claim:{refund_claim_id}",),
            )
        if action_row["kind"] == "SETTLE" and state == "CONFIRMED":
            claim_id = result.get("claim_id")
            if claim_id is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO claims"
                    " (claim_id, local_date, round_nonce, payee, amount_wei, state,"
                    "  operation_key, kind, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, 'OUTSTANDING', ?, 'REFUND', ?, ?)",
                    (
                        claim_id,
                        action_row["local_date"],
                        action_row["round_nonce"],
                        self._chain_identity()["payee"],
                        str(result.get("claim_amount_wei", "0")),
                        f"claim:{claim_id}",
                        utc_iso(now),
                        utc_iso(now),
                    ),
                )
                claim_row = conn.execute(
                    "SELECT * FROM claims WHERE claim_id = ?", (claim_id,)
                ).fetchone()
                if claim_row is not None:
                    self._queue_claim(conn, claim_row, now)
        if action_row["kind"] == "REWARD":
            event = conn.execute(
                "SELECT * FROM reward_events WHERE operation_key = ?",
                (action_row["operation_key"],),
            ).fetchone()
            if event is not None:
                claim_id = (
                    result.get("claim_id") if state == "CONFIRMED" else None
                )
                conn.execute(
                    "UPDATE reward_events SET state = ?, reason = ?,"
                    " claim_id = COALESCE(?, claim_id), updated_at = ?"
                    " WHERE event_id = ?",
                    (
                        state,
                        result.get("reason"),
                        claim_id,
                        utc_iso(now),
                        event["event_id"],
                    ),
                )
                if state == "CONFIRMED" and claim_id is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO claims"
                        " (claim_id, local_date, round_nonce, payee, amount_wei,"
                        "  state, operation_key, kind, created_at, updated_at)"
                        " VALUES (?, ?, NULL, ?, ?, 'OUTSTANDING', ?, 'REWARD', ?, ?)",
                        (
                            claim_id,
                            event["local_date"],
                            self._chain_identity()["payee"],
                            str(
                                result.get(
                                    "claim_amount_wei", event["amount_wei"]
                                )
                            ),
                            f"claim:{claim_id}",
                            utc_iso(now),
                            utc_iso(now),
                        ),
                    )
                    claim_row = conn.execute(
                        "SELECT * FROM claims WHERE claim_id = ?", (claim_id,)
                    ).fetchone()
                    if claim_row is not None:
                        self._queue_claim(conn, claim_row, now)
        if action_row["kind"] == "CLAIM":
            conn.execute(
                "UPDATE claims SET state = ?, tx_hash = ?, updated_at = ?"
                " WHERE claim_id = ?",
                (
                    state,
                    result.get("tx_hash"),
                    utc_iso(now),
                    result.get("claim_id"),
                ),
            )

    def place_stake(
        self, local_date: str, request_id: str, tx_hash: str | None = None
    ) -> dict[str, Any]:
        day = self._local_date(local_date)
        payload = {"local_date": iso_date(day), "tx_hash": tx_hash}
        with self.repo.transaction() as conn:
            replayed = self._replay_or_conflict(conn, request_id, "place_stake", payload)
            if replayed is not None:
                return replayed
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            now = self._now()
            if day != local_date_of(now):
                raise DomainError(
                    "NOT_SAME_DAY",
                    "a stake may only be placed for the current local date",
                )
            if now >= cutoff_at(day):
                raise DomainError("AFTER_CUTOFF", "the cutoff for this local date has passed")
            self._advance(conn, now=now)
            commitment = conn.execute(
                "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
            ).fetchone()
            if commitment is None:
                raise DomainError("NO_COMMITMENT", f"no commitment for {iso_date(day)}")
            self._refresh_funding(conn, day)
            round_row = self._ensure_round(conn, day, commitment)
            coverage = self._coverage(conn, day)
            review_guidance = self._persisted_operator_guidance(conn)
            identity = self._chain_identity()
            expected = int(commitment["principal_wei"])
            round_view = {
                "nonce": round_row["round_nonce"],
                "chain_id": round_row["chain_id"],
                "vault": round_row["vault"],
                "depositor": identity["depositor"],
                "payee": identity["payee"],
            }
            if tx_hash is None:
                intent = self.chain.prepare_deposit(
                    int(round_row["round_nonce"]), expected, identity["depositor"]
                )
                response = {
                    "ok": True,
                    "effective_date": iso_date(day),
                    "round": round_view,
                    "quote_wei": str(expected),
                    "intent": intent,
                    "coverage": coverage,
                    "next_action": review_guidance
                    or (
                        "Submit the unsigned deposit from the configured wallet, then "
                        "repeat place_stake with the transaction hash."
                        if coverage["state"] not in ("FUNDED", "LATE")
                        else "The round is already funded."
                    ),
                }
            else:
                observed = self.chain.observe_deposit(int(round_row["round_nonce"]))
                if observed.get("tx_hash") not in (None, tx_hash):
                    observed = {"state": "MISSING", "round_nonce": round_row["round_nonce"]}
                response = {
                    "ok": True,
                    "effective_date": iso_date(day),
                    "round": round_view,
                    "quote_wei": str(expected),
                    "funding": observed,
                    "coverage": coverage,
                    "next_action": review_guidance
                    or (
                        "Funding is confirmed for this round."
                        if coverage["state"] == "FUNDED"
                        else "The funding is not admitted; follow the coverage warning."
                    ),
                }
            self._record_request(conn, request_id, "place_stake", payload, response)
            return response

    @staticmethod
    def _settlement_next_action(settlement: dict[str, Any] | None) -> str:
        stored = (
            {"state": "PENDING", "reason": None}
            if settlement is None
            else Engine._claim_decision_evidence(settlement)
        )
        decision = decide_action(ActionEvidence(stored=stored))
        return action_guidance(decision, surface="settlement")

    def _settlement_response(self, conn, day: date, evaluation) -> dict[str, Any]:
        coverage = self._coverage(conn, day)
        settlement = self._settlement_view(conn, day)
        claims = self._claims_view(conn, day)
        reward = self._reward_view(conn, day)
        return {
            "ok": True,
            "effective_date": iso_date(day),
            "outcome": evaluation["outcome"],
            "operation_key": f"settle:{iso_date(day)}",
            "settlement": settlement,
            "claims": claims,
            "coverage": coverage,
            "next_action": self._day_review_guidance(settlement, claims, reward)
            or self._settlement_next_action(settlement),
        }

    def settle(self, local_date: str, request_id: str) -> dict[str, Any]:
        day = self._local_date(local_date)
        payload = {"local_date": iso_date(day)}
        operation_key = f"settle:{iso_date(day)}"
        with self._lock_for(operation_key):
            return self._settle_serialized(day, request_id, payload, operation_key)

    def _settle_serialized(self, day, request_id, payload, operation_key):
        with self.repo.transaction() as conn:
            replayed = self._replay_or_conflict(conn, request_id, "settle", payload)
            if replayed is not None:
                return replayed
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            self._advance(conn)
            now = self._now()
            if now < cutoff_at(day):
                raise DomainError("DAY_NOT_CLOSED", "the local date is still open")
            evaluation = self._evaluation_for(conn, day)
            if evaluation is None:
                raise DomainError("DAY_NOT_CLOSED", "the local date has not been evaluated")
            self._refresh_funding(conn, day)
            commitment = conn.execute(
                "SELECT * FROM commitments WHERE local_date = ?", (iso_date(day),)
            ).fetchone()
            round_row = self._ensure_round(conn, day, commitment)
            if round_row["funding_state"] == "MISMATCH":
                raise DomainError(
                    "FUNDING_MISMATCH",
                    "the round was funded with the wrong amount and is held for reconciliation",
                )
            if round_row["funding_state"] != "FUNDED":
                raise DomainError(
                    "NO_FUNDED_ROUND", "there is no funded round to settle for this date"
                )
            intent = {
                "kind": "SETTLE",
                "outcome": evaluation["outcome"],
                "round_nonce": round_row["round_nonce"],
                "chain_id": round_row["chain_id"],
                "vault": round_row["vault"],
            }
            conn.execute(
                "INSERT OR IGNORE INTO chain_actions"
                " (operation_key, local_date, round_nonce, kind, intent_json, state,"
                "  attempts, updated_at)"
                " VALUES (?, ?, ?, 'SETTLE', ?, 'QUEUED', 0, ?)",
                (
                    operation_key,
                    iso_date(day),
                    round_row["round_nonce"],
                    json.dumps(intent, sort_keys=True),
                    utc_iso(now),
                ),
            )
            action = conn.execute(
                "SELECT * FROM chain_actions WHERE operation_key = ?", (operation_key,)
            ).fetchone()
            if action["state"] in ("CONFIRMED", "MISMATCH"):
                response = self._settlement_response(conn, day, evaluation)
                self._record_request(conn, request_id, "settle", payload, response)
                return response
            round_nonce = round_row["round_nonce"]
            outcome = evaluation["outcome"]

        result = self.chain.settle(operation_key, round_nonce, outcome, at=now)
        with self.repo.transaction() as conn:
            action = conn.execute(
                "SELECT * FROM chain_actions WHERE operation_key = ?", (operation_key,)
            ).fetchone()
            self._apply_action_result(conn, action, result, now)
            evaluation = self._evaluation_for(conn, day)
            response = self._settlement_response(conn, day, evaluation)
            self._record_request(conn, request_id, "settle", payload, response)
            return response

    def _claim_view(self, conn, row) -> dict[str, Any]:
        reason, recovery_state = self._claim_reason_and_state(conn, row)
        action = None
        if row["operation_key"]:
            action = conn.execute(
                "SELECT * FROM chain_actions WHERE operation_key = ?",
                (row["operation_key"],),
            ).fetchone()
        raw: dict[str, Any] = {}
        if action is not None and action["receipt_json"]:
            try:
                loaded = json.loads(action["receipt_json"])
            except (TypeError, ValueError):
                loaded = {}
            if isinstance(loaded, dict):
                raw = loaded
        if raw.get(OPERATOR_REVIEW_KEY) is not None:
            recovery_state = "OPERATOR_REVIEW"
        return {
            "claim_id": row["claim_id"],
            "amount_wei": row["amount_wei"],
            "payee": row["payee"],
            "state": row["state"],
            "recovery_state": recovery_state,
            "reason": reason,
            "tx_hash": row["tx_hash"],
            "operation_key": row["operation_key"],
            "attempts": action["attempts"] if action is not None else 0,
            "nonce": raw.get("nonce"),
            "chain_id": raw.get("chain_id"),
            "block_number": raw.get("block_number"),
            "block_hash": raw.get("block_hash"),
            "confirmations": raw.get("confirmations"),
            "superseded_tx_hashes": raw.get("superseded_tx_hashes", []),
            "receipt": raw.get("receipt"),
            OPERATOR_REVIEW_KEY: raw.get(OPERATOR_REVIEW_KEY),
            "kind": row["kind"]
            or (
                "REWARD"
                if row["claim_id"].startswith("claim:reward:")
                else "REFUND"
            ),
        }

    def _all_claim_views(self, conn) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM claims ORDER BY created_at, claim_id"
        ).fetchall()
        return [self._claim_view(conn, row) for row in rows]

    @classmethod
    def _claim_next_action(
        cls, claim_views: list[dict[str, Any]]
    ) -> tuple[str, list[dict[str, Any]]]:
        outstanding = [
            item
            for item in claim_views
            if item["state"] != "CONFIRMED"
            or item.get(OPERATOR_REVIEW_KEY) is not None
        ]
        decisions = [
            decide_action(
                ActionEvidence(stored=cls._claim_decision_evidence(item))
            )
            for item in outstanding
        ]
        if not outstanding:
            representative = decide_action(
                ActionEvidence(stored={"state": "CONFIRMED"})
            )
        else:
            representative = next(
                (item for item in decisions if is_operator_stop(item)),
                decisions[0],
            )
        return action_guidance(representative, surface="claim"), outstanding

    def claim(self, request_id: str) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        with self.repo.transaction() as conn:
            replayed = self._replay_or_conflict(conn, request_id, "claim", payload)
            if replayed is not None:
                return replayed
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            self._advance(conn)
            now = self._now()
            rows = conn.execute(
                "SELECT * FROM claims ORDER BY created_at, claim_id"
            ).fetchall()
            if not rows:
                response = {
                    "ok": True,
                    "claims": [],
                    "outstanding": [],
                    "next_action": self._persisted_operator_guidance(conn)
                    or "There are no outstanding claims.",
                }
                self._record_request(conn, request_id, "claim", payload, response)
                return response
            retryable_states = {
                "OUTSTANDING",
                "PENDING",
                "SUBMITTED",
                "FAILED",
                "UNCERTAIN",
            }
            round_nonces = [row for row in rows if row["state"] in retryable_states]

        results = []
        for row in round_nonces:
            operation_key = f"claim:{row['claim_id']}"
            with self._lock_for(operation_key):
                with self.repo.transaction() as conn:
                    action = conn.execute(
                        "SELECT * FROM chain_actions WHERE operation_key = ?",
                        (operation_key,),
                    ).fetchone()
                    if action is None:
                        intent = {
                            "kind": "CLAIM",
                            "claim_id": row["claim_id"],
                            "payee": row["payee"],
                            "amount_wei": row["amount_wei"],
                        }
                        conn.execute(
                            "INSERT INTO chain_actions"
                            " (operation_key, local_date, round_nonce, kind, intent_json,"
                            "  state, attempts, updated_at)"
                            " VALUES (?, ?, ?, 'CLAIM', ?, 'QUEUED', 0, ?)",
                            (
                                operation_key,
                                row["local_date"],
                                row["round_nonce"],
                                json.dumps(intent, sort_keys=True),
                                utc_iso(now),
                            ),
                        )
                    action = conn.execute(
                        "SELECT * FROM chain_actions WHERE operation_key = ?",
                        (operation_key,),
                    ).fetchone()
                if action is None or action["state"] == "CONFIRMED":
                    continue
                result = self.chain.claim(
                    operation_key, row["claim_id"], row["payee"], at=now
                )
                with self.repo.transaction() as conn:
                    action = conn.execute(
                        "SELECT * FROM chain_actions WHERE operation_key = ?",
                        (operation_key,),
                    ).fetchone()
                    self._apply_action_result(conn, action, result, now)
                    results.append(result)

        with self.repo.transaction() as conn:
            claim_views = self._all_claim_views(conn)
            claim_guidance, outstanding = self._claim_next_action(claim_views)
            response = {
                "ok": True,
                "claims": claim_views,
                "attempted": results,
                "outstanding": outstanding,
                "next_action": self._persisted_operator_guidance(conn)
                or claim_guidance,
            }
            self._record_request(conn, request_id, "claim", payload, response)
            return response

    def process_pending_effects(self, now=None) -> list[dict[str, Any]]:
        now = self._now() if now is None else now
        processed: list[dict[str, Any]] = []
        for _ in range(MAX_EFFECT_PASSES):
            with self.repo.transaction() as conn:
                if self._latest_config(conn) is not None:
                    self._advance(conn, now=now)
                rows = conn.execute(
                    "SELECT * FROM chain_actions"
                    " WHERE kind IN ('SETTLE', 'REWARD', 'CLAIM')"
                    " AND state IN ('QUEUED', 'SUBMITTED', 'PENDING', 'UNCERTAIN', 'FAILED')"
                    " ORDER BY CASE kind WHEN 'SETTLE' THEN 0 WHEN 'REWARD' THEN 1"
                    " ELSE 2 END, updated_at, operation_key"
                ).fetchall()
            if not rows:
                break
            pass_results: list[dict[str, Any]] = []
            for row in rows:
                with self._lock_for(row["operation_key"]):
                    with self.repo.transaction() as conn:
                        current = conn.execute(
                            "SELECT * FROM chain_actions WHERE operation_key = ?",
                            (row["operation_key"],),
                        ).fetchone()
                        reward_gate = None
                        if current is not None and current["kind"] == "REWARD":
                            reward_gate = self._reward_send_gate(
                                conn, current, json.loads(current["intent_json"])
                            )
                    if current is None or current["state"] not in (
                        "QUEUED",
                        "SUBMITTED",
                        "PENDING",
                        "UNCERTAIN",
                        "FAILED",
                    ):
                        continue
                    intent = json.loads(current["intent_json"])
                    if current["kind"] == "SETTLE":
                        result = self.chain.settle(
                            current["operation_key"],
                            current["round_nonce"],
                            intent["outcome"],
                            at=now,
                        )
                    elif current["kind"] == "REWARD":
                        if reward_gate is not None:
                            result = {
                                "kind": "REWARD",
                                "operation_key": current["operation_key"],
                                "reward_id": intent.get("reward_id"),
                                "amount_wei": str(intent.get("amount_wei", "0")),
                                "state": "DISABLED",
                                "reason": reward_gate,
                            }
                        else:
                            result = self.chain.allocate_reward(
                                current["operation_key"],
                                int(intent["reward_id"]),
                                int(intent["amount_wei"]),
                                at=now,
                            )
                    else:
                        result = self.chain.claim(
                            current["operation_key"],
                            intent["claim_id"],
                            intent["payee"],
                            at=now,
                        )
                    with self.repo.transaction() as conn:
                        action = conn.execute(
                            "SELECT * FROM chain_actions WHERE operation_key = ?",
                            (current["operation_key"],),
                        ).fetchone()
                        self._apply_action_result(conn, action, result, now)
                    pass_results.append(result)
            processed.extend(pass_results)
            if not pass_results or not all(
                result.get("state") == "CONFIRMED" for result in pass_results
            ):
                break
        return processed

    def recover(self) -> dict[str, Any]:
        now = self._now()
        reconciled: list[dict[str, Any]] = []
        with self.repo.transaction() as conn:
            review_guidance = self._persisted_operator_guidance(conn)
            actions = conn.execute(
                "SELECT * FROM chain_actions ORDER BY updated_at, operation_key"
            ).fetchall()
            for action in actions:
                status = self.chain.action_status(action["operation_key"])
                if status.get("state", "MISSING") == "MISSING":
                    continue
                stored = {}
                if action["receipt_json"]:
                    try:
                        stored = json.loads(action["receipt_json"])
                    except (TypeError, ValueError):
                        stored = {}
                if review_guidance is None and isinstance(stored, dict):
                    if stored.get(OPERATOR_REVIEW_KEY) is not None:
                        review_guidance = self._operator_review_guidance(stored)
                if (
                    review_guidance is None
                    and status.get(OPERATOR_REVIEW_KEY) is not None
                ):
                    review_guidance = self._operator_review_guidance(status)
                same_state = status.get("state") == action["state"]
                same_position = (
                    status.get("block_hash") == stored.get("block_hash")
                    and status.get("tx_hash") == action["tx_hash"]
                )
                same_review = status.get(OPERATOR_REVIEW_KEY) == stored.get(
                    OPERATOR_REVIEW_KEY
                )
                if same_state and same_position and same_review:
                    continue
                self._apply_action_result(conn, action, status, now)
                reconciled.append(
                    {
                        "operation_key": action["operation_key"],
                        "kind": action["kind"],
                        "state": status.get("state"),
                    }
                )
            for claim in conn.execute(
                "SELECT * FROM claims WHERE state = 'OUTSTANDING'"
            ).fetchall():
                self._queue_claim(conn, claim, now)
            self._advance(conn)
        processed = self.process_pending_effects(now)
        return {
            "ok": True,
            "reconciled": reconciled,
            "processed": processed,
            "next_action": review_guidance
            or "Recovery reconciled chain actions and elapsed dates.",
        }

    def ingest(self) -> dict[str, Any]:
        fetched = list(self.coros.fetch_daily_observations(days=7))
        with self.repo.transaction() as conn:
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            for observation in fetched:
                self._insert_observation(conn, observation)
            self._advance(conn)
            guidance = self._persisted_operator_guidance(conn)
        return {
            "ok": True,
            "inserted": len(fetched),
            "fetched": len(fetched),
            "next_action": guidance
            or "Ingestion recorded; the next scheduler tick resumes due work.",
        }

    def advance(self) -> dict[str, Any]:
        with self.repo.transaction() as conn:
            if self._latest_config(conn) is None:
                raise DomainError("SETUP_REQUIRED", "set_target has not configured the service")
            self._advance(conn)
            guidance = self._persisted_operator_guidance(conn)
        return {
            "ok": True,
            "next_action": guidance
            or "The engine advanced to the current local date.",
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
                    "selected_freshness": (
                        selected["freshness"] if selected is not None else None
                    ),
                    "absence_reason": evaluation["absence_reason"],
                    "streak_before": evaluation["streak_before"],
                    "streak_after": evaluation["streak_after"],
                    "miss_flag_before": bool(evaluation["miss_flag_before"]),
                    "miss_flag_after": bool(evaluation["miss_flag_after"]),
                    "target_snapshot": evaluation["target_snapshot"],
                    "multiplier_snapshot": evaluation["multiplier_snapshot"],
                }
            settlement = self._settlement_view(conn, day)
            claims = self._claims_view(conn, day)
            reward = self._reward_view(conn, day)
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
                "coverage": self._coverage(conn, day),
                "settlement": settlement,
                "claims": claims,
                "reward": reward,
                "next_action": self._day_review_guidance(
                    settlement, claims, reward
                )
                or (
                    "The day is frozen; no further input can change it."
                    if evaluation is not None
                    else "Check in before local midnight."
                ),
            }
