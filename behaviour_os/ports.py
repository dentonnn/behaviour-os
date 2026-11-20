from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from behaviour_os.errors import CorosUnavailable
from behaviour_os.models import ObservationInput
from behaviour_os.timeutil import HKT, UTC, parse_date, utc_iso

DEFAULT_WALLET = "0xDenton0000000000000000000000000000000001"
DEFAULT_VAULT = "0xFake0Vau1t0000000000000000000000000000001"
DEFAULT_SETTLER = "0xFake0Sett1er000000000000000000000000001"
FAKE_CHAIN_ID = "31337"


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FileClock:
    """Injected clock for the local service; the file is re-read on every call."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def now(self) -> datetime:
        raw = self.path.read_text(encoding="utf-8").strip()
        instant = datetime.fromisoformat(raw)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=HKT)
        return instant.astimezone(UTC)


class EmptyCorosPort:
    def fetch_daily_observations(self, days: int = 7) -> list[ObservationInput]:
        return []


class FileCorosPort:
    """Fixture-backed COROS boundary for local runs and transport tests."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def fetch_daily_observations(self, days: int = 7) -> list[ObservationInput]:
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            readings: list[dict[str, Any]] = []
            for item in payload:
                received_at = datetime.fromisoformat(item["received_at"])
                if received_at.tzinfo is None:
                    received_at = received_at.replace(tzinfo=HKT)
                readings.append(
                    ObservationInput(
                        source=item.get("source", "COROS"),
                        local_date=parse_date(item["local_date"]),
                        steps=int(item["steps"]),
                        received_at=received_at,
                        validation_status=item.get("validation_status", "VALID"),
                        fixture_version=item.get("fixture_version"),
                        external_id=item.get("external_id"),
                    )
                )
        except Exception as exc:
            raise CorosUnavailable(f"unusable COROS fixture: {exc}") from exc
        return readings


class StaticChainPort:
    def __init__(self, state: str = "UNFUNDED") -> None:
        self.state = state

    def funding_coverage(self, local_date: str) -> str:
        return self.state


class FakeChainPort:
    """Local fake of the vault/chain boundary. It proves typed command handling,
    never real transaction execution: no RPC, signing, Solidity or funding."""

    _CONFIRMED_STATES = ("CONFIRMED",)

    def __init__(
        self,
        path: Path | str | None = None,
        wallet: str = DEFAULT_WALLET,
        vault: str = DEFAULT_VAULT,
        settler: str = DEFAULT_SETTLER,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self._default_identity = {
            "chain_id": FAKE_CHAIN_ID,
            "vault": vault,
            "depositor": wallet,
            "payee": wallet,
            "settler": settler,
        }
        self._state = self._load()

    def _default_state(self) -> dict[str, Any]:
        return {
            "identity": dict(self._default_identity),
            "deposits": {},
            "actions": {},
            "claims": {},
            "reward_allocations": {},
            "pot_wei": "0",
            "settlement_mode": "confirmed",
            "reward_mode": "confirmed",
            "claim_mode": "confirmed",
        }

    def _load(self) -> dict[str, Any]:
        state = self._default_state()
        if self.path is not None and self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = {}
            if isinstance(loaded, dict):
                state.update(loaded)
        return state

    def _save(self) -> None:
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._state, sort_keys=True), encoding="utf-8")

    def _reload(self) -> None:
        if self.path is not None:
            self._state = self._load()

    def identity(self) -> dict[str, str]:
        self._reload()
        return dict(self._state["identity"])

    def funding_coverage(self, local_date: str) -> str:
        return "UNFUNDED"

    def prepare_deposit(
        self, round_nonce: int, amount_wei: int, depositor: str
    ) -> dict[str, Any]:
        identity = self.identity()
        return {
            "kind": "UNSIGNED_DEPOSIT",
            "signed": False,
            "chain_id": identity["chain_id"],
            "from": depositor,
            "to": identity["vault"],
            "round_nonce": round_nonce,
            "value_wei": str(amount_wei),
            "data": f"deposit({round_nonce})",
        }

    def record_deposit(
        self,
        nonce: int,
        amount_wei: int,
        tx_hash: str,
        state: str = "CONFIRMED",
        at: datetime | None = None,
    ) -> None:
        """Test/external-wallet simulation; the engine never calls this."""
        self._reload()
        self._state["deposits"][str(nonce)] = {
            "round_nonce": int(nonce),
            "amount_wei": str(amount_wei),
            "tx_hash": tx_hash,
            "state": state,
            "at": utc_iso(at) if at is not None else None,
        }
        self._save()

    def observe_deposit(self, round_nonce: int) -> dict[str, Any]:
        self._reload()
        record = self._state["deposits"].get(str(round_nonce))
        if record is None:
            return {"state": "MISSING", "round_nonce": int(round_nonce)}
        return dict(record)

    def set_mode(
        self,
        settlement: str | None = None,
        claim: str | None = None,
        reward: str | None = None,
    ) -> None:
        self._reload()
        if settlement is not None:
            self._state["settlement_mode"] = settlement
        if claim is not None:
            self._state["claim_mode"] = claim
        if reward is not None:
            self._state["reward_mode"] = reward
        self._save()

    def _prior_settlement(self, round_nonce: int) -> dict[str, Any] | None:
        for action in self._state["actions"].values():
            if (
                action.get("kind") == "SETTLE"
                and int(action.get("round_nonce", -1)) == int(round_nonce)
                and action.get("state") == "CONFIRMED"
            ):
                return action
        return None

    def settle(
        self,
        operation_key: str,
        round_nonce: int,
        outcome: str,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        self._reload()
        existing = self._state["actions"].get(operation_key)
        if existing is not None and existing.get("state") in self._CONFIRMED_STATES:
            return dict(existing)
        if existing is not None and existing.get("state") == "MISMATCH":
            return dict(existing)

        prior = self._prior_settlement(round_nonce)
        if prior is not None:
            if prior["outcome"] != outcome:
                result = {
                    "kind": "SETTLE",
                    "operation_key": operation_key,
                    "round_nonce": int(round_nonce),
                    "outcome": outcome,
                    "state": "MISMATCH",
                    "reason": "CHAIN_OUTCOME_CONFLICT",
                    "chain_outcome": prior["outcome"],
                }
                self._state["actions"][operation_key] = result
                self._save()
                return dict(result)

        mode = self._state.get("settlement_mode", "confirmed")
        deposit = self._state["deposits"].get(str(round_nonce))
        amount = int(deposit["amount_wei"]) if deposit is not None else 0
        result: dict[str, Any] = {
            "kind": "SETTLE",
            "operation_key": operation_key,
            "round_nonce": int(round_nonce),
            "outcome": outcome,
            "tx_hash": f"0xsettle{round_nonce}",
        }
        if mode == "failed":
            result.update({"state": "FAILED", "reason": "REVERTED"})
        elif mode == "uncertain":
            result.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
        elif mode == "submitted":
            result.update({"state": "SUBMITTED", "reason": "AWAITING_CONFIRMATION"})
        else:
            result.update(
                {
                    "state": "CONFIRMED",
                    "confirmed_at": utc_iso(at) if at is not None else None,
                }
            )
            if outcome in ("HIT", "VOID"):
                claim_id = f"claim:{round_nonce}:refund"
                self._state["claims"][claim_id] = {
                    "claim_id": claim_id,
                    "round_nonce": int(round_nonce),
                    "payee": self._state["identity"]["payee"],
                    "amount_wei": str(amount),
                    "state": "OUTSTANDING",
                }
                result["claim_id"] = claim_id
                result["claim_amount_wei"] = str(amount)
            elif outcome == "MISS":
                pot = int(self._state.get("pot_wei", "0")) + amount
                self._state["pot_wei"] = str(pot)
                result["pot_wei"] = str(pot)
        self._state["actions"][operation_key] = result
        self._save()
        return dict(result)

    def allocate_reward(
        self,
        operation_key: str,
        reward_id: int,
        amount_wei: int,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        self._reload()
        existing = self._state["actions"].get(operation_key)
        if existing is not None and existing.get("state") in self._CONFIRMED_STATES:
            return dict(existing)

        amount_wei = int(amount_wei)
        reward_key = str(int(reward_id))
        result: dict[str, Any] = {
            "kind": "REWARD",
            "operation_key": operation_key,
            "reward_id": int(reward_id),
            "amount_wei": str(amount_wei),
        }
        mode = self._state.get("reward_mode", "confirmed")
        allocations = self._state.setdefault("reward_allocations", {})
        pot = int(self._state.get("pot_wei", "0"))
        if mode == "failed":
            result.update({"state": "FAILED", "reason": "REVERTED"})
        elif mode == "uncertain":
            result.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
        elif amount_wei <= 0:
            result.update({"state": "FAILED", "reason": "ZERO_REWARD"})
        elif reward_key in allocations:
            result.update(
                {"state": "FAILED", "reason": "REWARD_ALREADY_ALLOCATED"}
            )
        elif amount_wei > pot:
            result.update({"state": "FAILED", "reason": "REWARD_EXCEEDS_POT"})
        else:
            claim_id = f"claim:reward:{reward_id}:{amount_wei}"
            pot -= amount_wei
            self._state["pot_wei"] = str(pot)
            allocations[reward_key] = {
                "reward_id": int(reward_id),
                "amount_wei": str(amount_wei),
                "claim_id": claim_id,
            }
            self._state["claims"][claim_id] = {
                "claim_id": claim_id,
                "round_nonce": None,
                "payee": self._state["identity"]["payee"],
                "amount_wei": str(amount_wei),
                "state": "OUTSTANDING",
            }
            result.update(
                {
                    "state": "CONFIRMED",
                    "confirmed_at": utc_iso(at) if at is not None else None,
                    "claim_id": claim_id,
                    "claim_amount_wei": str(amount_wei),
                    "pot_wei": str(pot),
                }
            )
        self._state["actions"][operation_key] = result
        self._save()
        return dict(result)

    def claim(
        self,
        operation_key: str,
        claim_id: str,
        payee: str,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        self._reload()
        existing = self._state["actions"].get(operation_key)
        if existing is not None and existing.get("state") in self._CONFIRMED_STATES:
            return dict(existing)

        claim = self._state["claims"].get(claim_id)
        result: dict[str, Any] = {
            "kind": "CLAIM",
            "operation_key": operation_key,
            "claim_id": claim_id,
            "payee": payee,
        }
        if claim is None:
            result.update({"state": "FAILED", "reason": "UNKNOWN_CLAIM"})
        elif claim["payee"] != payee:
            result.update({"state": "FAILED", "reason": "WRONG_PAYEE"})
        else:
            mode = self._state.get("claim_mode", "confirmed")
            result["amount_wei"] = claim["amount_wei"]
            result["tx_hash"] = f"0xclaim{claim['round_nonce']}"
            if mode == "failed":
                result.update({"state": "FAILED", "reason": "TRANSFER_REVERTED"})
            elif mode == "uncertain":
                result.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            else:
                result.update(
                    {
                        "state": "CONFIRMED",
                        "confirmed_at": utc_iso(at) if at is not None else None,
                    }
                )
                claim["state"] = "CONFIRMED"
        self._state["actions"][operation_key] = result
        self._save()
        return dict(result)

    def action_status(self, operation_key: str) -> dict[str, Any]:
        self._reload()
        action = self._state["actions"].get(operation_key)
        if action is None:
            return {"state": "MISSING", "operation_key": operation_key}
        return dict(action)

    def pot_wei(self) -> str:
        self._reload()
        return str(self._state.get("pot_wei", "0"))


class NullNotifier:
    def send(self, message: str) -> None:
        return None
