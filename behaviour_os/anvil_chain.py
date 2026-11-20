from __future__ import annotations

import functools
import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, UTC
from pathlib import Path
from typing import Any, Callable

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode
from eth_account import Account
from eth_utils import keccak, to_checksum_address

from behaviour_os import recovery_core as core

ANVIL_CHAIN_ID = 31337
DEFAULT_RPC = "http://127.0.0.1:8545"

_ANVIL_DEFAULT_ACCOUNTS = (
    (
        "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266",
        "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
    ),
    (
        "0x70997970C51812dc3A010C7d01b50e0d17dc79C8",
        "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
    ),
    (
        "0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC",
        "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a",
    ),
    (
        "0x90F79bf6EB2c4f870365E785982E1f101E93b906",
        "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6",
    ),
)

# Public anvil development keys only. No real key ever belongs in this module.
ANVIL_ACCOUNTS = _ANVIL_DEFAULT_ACCOUNTS

_VIEW_SIGNATURES = {
    "depositor": ((), ("address",)),
    "payee": ((), ("address",)),
    "settler": ((), ("address",)),
    "chainId": ((), ("uint256",)),
    "lastRoundNonce": ((), ("uint256",)),
    "totalOpenPrincipal": ((), ("uint256",)),
    "unallocatedPot": ((), ("uint256",)),
    "totalOutstandingClaims": ((), ("uint256",)),
    "totalBacked": ((), ("uint256",)),
    "surplus": ((), ("uint256",)),
    "claimable": (("address",), ("uint256",)),
    "rewardAllocated": (("uint256",), ("bool",)),
}

_ROUND_TYPE = "(uint256,uint256,uint256,address,uint8,bool,bool)"
_OUTCOME_CODES = {"HIT": 1, "MISS": 2, "VOID": 3}
_OUTCOME_NAMES = {1: "HIT", 2: "MISS", 3: "VOID"}
_IN_FLIGHT_STATES = core.IN_FLIGHT_STATES
_REORG_PENDING = core.REORG_PENDING_STATE
_LOGICAL_ID_FIELDS = {
    "SETTLE": "round_nonce",
    "CLAIM": "claim_id",
    "REWARD": "reward_id",
}

CONFIRMATION_DEPTH = 2
DEFAULT_RECEIPT_TIMEOUT = 2.0
DEFAULT_CONFIRMATION_TIMEOUT = 5.0
DEFAULT_REPLACEMENT_AFTER = 30.0
DEFAULT_REORG_RECOVERY_HORIZON = 30.0

_ROUND_SETTLED_TOPIC = "0x" + keccak(
    text="RoundSettled(uint256,uint8,uint256,address,uint256)"
).hex()
_REWARD_ALLOCATED_TOPIC = "0x" + keccak(
    text="RewardAllocated(uint256,uint256,uint256,address,uint256)"
).hex()
_CLAIM_WITHDRAWN_TOPIC = "0x" + keccak(
    text="ClaimWithdrawn(address,address,uint256)"
).hex()

VAULT_ABI: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "deposit",
        "stateMutability": "payable",
        "inputs": [{"name": "roundNonce", "type": "uint256"}],
        "outputs": [],
    },
    {
        "type": "function",
        "name": "settle",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "roundNonce", "type": "uint256"},
            {"name": "outcome", "type": "uint8"},
        ],
        "outputs": [],
    },
    {
        "type": "function",
        "name": "claim",
        "stateMutability": "nonpayable",
        "inputs": [{"name": "amount", "type": "uint256"}],
        "outputs": [],
    },
    {
        "type": "function",
        "name": "allocateReward",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "rewardId", "type": "uint256"},
            {"name": "amount", "type": "uint256"},
        ],
        "outputs": [],
    },
    {
        "type": "event",
        "name": "RewardAllocated",
        "anonymous": False,
        "inputs": [
            {"name": "rewardId", "type": "uint256", "indexed": True},
            {"name": "amount", "type": "uint256", "indexed": False},
            {"name": "potAfter", "type": "uint256", "indexed": False},
            {"name": "payee", "type": "address", "indexed": True},
            {"name": "chainId", "type": "uint256", "indexed": False},
        ],
    },
    {
        "type": "event",
        "name": "RoundDeposited",
        "anonymous": False,
        "inputs": [
            {"name": "roundNonce", "type": "uint256", "indexed": True},
            {"name": "depositor", "type": "address", "indexed": True},
            {"name": "principal", "type": "uint256", "indexed": False},
            {"name": "chainId", "type": "uint256", "indexed": False},
        ],
    },
    {
        "type": "event",
        "name": "RoundSettled",
        "anonymous": False,
        "inputs": [
            {"name": "roundNonce", "type": "uint256", "indexed": True},
            {"name": "outcome", "type": "uint8", "indexed": False},
            {"name": "principal", "type": "uint256", "indexed": False},
            {"name": "payee", "type": "address", "indexed": True},
            {"name": "chainId", "type": "uint256", "indexed": False},
        ],
    },
]


class AnvilRpcError(RuntimeError):
    pass


class PreSendIdentityStop(AnvilRpcError):
    """A send was refused before broadcast because identity did not verify."""

    def __init__(self, state: str, reason: str) -> None:
        super().__init__(reason)
        self.state = state
        self.reason = reason


class JsonRpc:
    def __init__(self, url: str, timeout: float = 10.0) -> None:
        self.url = url
        self.timeout = timeout
        self._id = 0
        self._lock = threading.Lock()

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        with self._lock:
            self._id += 1
            request_id = self._id
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or [],
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self.url, data=body, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read())
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AnvilRpcError(f"{method} failed: {exc}") from exc
        if "error" in payload:
            raise AnvilRpcError(f"{method} failed: {payload['error']}")
        return payload.get("result")


@functools.lru_cache(maxsize=4)
def load_vault_artifact(project_root: Path | str | None = None) -> tuple[list, str]:
    root = Path(project_root) if project_root is not None else Path(__file__).resolve().parents[1]
    forge = shutil.which("forge") or str(Path.home() / ".foundry" / "bin" / "forge")
    if not Path(forge).exists():
        raise AnvilRpcError("forge is not installed; cannot build the vault artifact")
    completed = subprocess_run([forge, "build", "--silent"], cwd=root)
    if completed.returncode != 0:
        raise AnvilRpcError(
            "forge build failed: " + (completed.stderr or completed.stdout or "").strip()
        )
    artifact = root / "out" / "BehaviourVault.sol" / "BehaviourVault.json"
    payload = json.loads(artifact.read_text(encoding="utf-8"))
    return payload["abi"], payload["bytecode"]["object"]


def subprocess_run(command: list[str], cwd: Path):
    import subprocess

    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _hex_value(value: str) -> int:
    return int(value, 16)


def _selector(name: str, input_types: tuple[str, ...]) -> bytes:
    signature = f"{name}({','.join(input_types)})"
    return keccak(text=signature)[:4]


def _call_data(name: str, input_types: tuple[str, ...], values: tuple[Any, ...]) -> str:
    return "0x" + (_selector(name, input_types) + abi_encode(input_types, values)).hex()


@dataclass(frozen=True)
class BoundIdentity:
    """One captured, consistency-re-verified chain identity token.

    ``chain_id`` is set only when the live chain and the vault's immutable
    ``chainId()`` agreed across the whole capture. A switch observed between the
    reads leaves ``problem``/``reason`` typed instead.
    """

    chain_id: int | None = None
    live_chain_id: int | None = None
    vault_chain_id: int | None = None
    problem: str | None = None
    reason: str | None = None


class AnvilChainPort:
    """Real local-anvil implementation of the ticket-02 chain port.

    Chain identity, vault code and the immutable depositor/payee/settler bindings
    are re-verified before any settlement or claim transaction is sent. Signing
    uses anvil's published development accounts only and serializes sends so one
    signer cannot race its own nonce.
    """

    def __init__(
        self,
        rpc_url: str,
        vault: str,
        depositor_key: str,
        settler_key: str,
        payee: str | None = None,
        abi: list | None = None,
        claimer_key: str | None = None,
        state_path: Path | str | None = None,
        confirmations: int = CONFIRMATION_DEPTH,
        receipt_timeout: float = DEFAULT_RECEIPT_TIMEOUT,
        confirmation_timeout: float = DEFAULT_CONFIRMATION_TIMEOUT,
        replacement_after: float = DEFAULT_REPLACEMENT_AFTER,
        reorg_recovery_horizon: float = DEFAULT_REORG_RECOVERY_HORIZON,
    ) -> None:
        if confirmations < 1:
            raise ValueError("confirmations must be at least one canonical block")
        self.rpc_url = rpc_url
        self.rpc = JsonRpc(rpc_url)
        self.vault = to_checksum_address(vault)
        self.abi = abi or VAULT_ABI
        self._depositor_key = depositor_key
        self._settler_key = settler_key
        self._claimer_key = claimer_key or ANVIL_ACCOUNTS[2][1]
        self._depositor = to_checksum_address(Account.from_key(depositor_key).address)
        self._settler = to_checksum_address(Account.from_key(settler_key).address)
        self._claimer = to_checksum_address(Account.from_key(self._claimer_key).address)
        self._payee = to_checksum_address(payee) if payee else self._depositor
        self.confirmations = int(confirmations)
        self.receipt_timeout = float(receipt_timeout)
        self.confirmation_timeout = float(confirmation_timeout)
        self.replacement_after = float(replacement_after)
        self.reorg_recovery_horizon = float(reorg_recovery_horizon)
        self._send_lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._actions: dict[str, dict[str, Any]] = {}
        self._claims: dict[str, int] = {}
        self.state_path = Path(state_path) if state_path is not None else None
        self._load_state()

    # --- public port surface ---------------------------------------------

    def identity(self) -> dict[str, str]:
        return {
            "chain_id": str(_hex_value(self.rpc.call("eth_chainId"))),
            "vault": self.vault,
            "depositor": self._depositor,
            "payee": self._payee,
            "settler": self._settler,
        }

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
            "to": self.vault,
            "round_nonce": int(round_nonce),
            "value_wei": str(amount_wei),
            "data": _call_data("deposit", ("uint256",), (int(round_nonce),)),
        }

    def send_deposit(
        self, round_nonce: int, amount_wei: int, private_key: str | None = None
    ) -> str:
        data = _call_data("deposit", ("uint256",), (int(round_nonce),))
        with self._send_lock:
            return self._send(
                private_key or self._depositor_key,
                self.vault,
                int(amount_wei),
                data,
                gas=250_000,
            )

    def send_value(self, amount_wei: int, private_key: str | None = None) -> str:
        with self._send_lock:
            return self._send(
                private_key or self._claimer_key,
                self.vault,
                int(amount_wei),
                "0x",
                gas=100_000,
            )

    def observe_deposit(self, round_nonce: int) -> dict[str, Any]:
        round_nonce = int(round_nonce)
        round_view = self._get_round(round_nonce)
        if not round_view["exists"]:
            return {"state": "MISSING", "round_nonce": round_nonce}
        log = self._deposit_log(round_nonce)
        at = None
        tx_hash = None
        block_hash = None
        block_number = None
        if log is not None:
            tx_hash = log["transactionHash"]
            block_number = int(log["blockNumber"], 16)
            block = self.rpc.call("eth_getBlockByNumber", [log["blockNumber"], False])
            if block is not None:
                block_hash = block.get("hash")
                at = datetime.fromtimestamp(int(block["timestamp"], 16), tz=UTC).isoformat()
        observed = {
            "round_nonce": round_nonce,
            "amount_wei": str(round_view["principal"]),
            "tx_hash": tx_hash,
            "block_number": block_number,
            "block_hash": block_hash,
            "at": at,
        }
        if block_number is not None:
            depth = self._confirmation_depth_safe(block_number)
            observed["confirmations"] = depth
            if depth < self.confirmations:
                observed.update(
                    {"state": "PENDING", "reason": "AWAITING_CONFIRMATIONS"}
                )
                return observed
        observed["state"] = "CONFIRMED"
        return observed

    def settle(
        self,
        operation_key: str,
        round_nonce: int,
        outcome: str,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        round_nonce = int(round_nonce)
        result: dict[str, Any] = {
            "kind": "SETTLE",
            "operation_key": operation_key,
            "round_nonce": round_nonce,
            "outcome": outcome,
        }
        with self._serialized_region(operation_key):
            guarded = self._replay_guard(operation_key)
            if guarded is not None:
                return guarded
            guarded = self._logical_replay_guard(
                "SETTLE", "round_nonce", round_nonce, operation_key
            )
            if guarded is not None:
                return guarded
            reason = self._identity_mismatch()
            if reason is not None:
                result.update({"state": "FAILED", "reason": reason})
                return self._remember(result)
            if outcome not in _OUTCOME_CODES:
                result.update({"state": "FAILED", "reason": "INVALID_OUTCOME"})
                return self._remember(result)
            try:
                round_view = self._get_round(round_nonce)
            except AnvilRpcError as exc:
                result.update(
                    {"state": "FAILED", "reason": "RPC_UNAVAILABLE", "detail": str(exc)}
                )
                return self._remember(result)
            if not round_view["exists"]:
                result.update({"state": "FAILED", "reason": "UNKNOWN_ROUND"})
                return self._remember(result)
            if round_view["settled"]:
                return self._remember(
                    self._reconcile_settled(result, round_view, outcome)
                )
            if round_view["openPrincipal"] == 0:
                result.update({"state": "FAILED", "reason": "NO_OPEN_PRINCIPAL"})
                return self._remember(result)

            data = _call_data(
                "settle", ("uint256", "uint8"), (round_nonce, _OUTCOME_CODES[outcome])
            )
            try:
                submission = self._prepare_and_send(
                    self._settler_key,
                    self.vault,
                    0,
                    data,
                    gas=250_000,
                    before_broadcast=lambda signed: self._remember(
                        self._signed_record(result, signed, "SUBMITTED")
                    ),
                    expected_chain_id=result.get("chain_id"),
                )
            except AnvilRpcError as exc:
                return self._remember(self._send_failure_with_submission(result, exc))

            result.update(self._submission_fields(submission))
            result["state"] = "PENDING"
            self._remember(result)
        return self._remember(self._await_and_finalize(result))

    def claim(
        self,
        operation_key: str,
        claim_id: str,
        payee: str,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "kind": "CLAIM",
            "operation_key": operation_key,
            "claim_id": claim_id,
            "payee": payee,
        }
        with self._serialized_region(operation_key):
            guarded = self._replay_guard(operation_key)
            if guarded is not None:
                return guarded
            guarded = self._logical_replay_guard(
                "CLAIM", "claim_id", claim_id, operation_key
            )
            if guarded is not None:
                return guarded
            if to_checksum_address(payee) != self._payee:
                result.update({"state": "FAILED", "reason": "WRONG_PAYEE"})
                return self._remember(result)
            reason = self._identity_mismatch()
            if reason is not None:
                result.update({"state": "FAILED", "reason": reason})
                return self._remember(result)
            amount = self._claim_amount(claim_id)
            if amount is None:
                result.update({"state": "FAILED", "reason": "UNKNOWN_CLAIM"})
                return self._remember(result)
            try:
                available = int(self._view("claimable", (self._payee,)))
            except AnvilRpcError as exc:
                result.update(
                    {"state": "FAILED", "reason": "RPC_UNAVAILABLE", "detail": str(exc)}
                )
                return self._remember(result)
            if amount == 0 or available < amount:
                result.update({"state": "FAILED", "reason": "NO_OUTSTANDING_CLAIM"})
                return self._remember(result)

            data = _call_data("claim", ("uint256",), (amount,))
            result["amount_wei"] = str(amount)
            try:
                submission = self._prepare_and_send(
                    self._claimer_key,
                    self.vault,
                    0,
                    data,
                    gas=250_000,
                    before_broadcast=lambda signed: self._remember(
                        self._signed_record(result, signed, "SUBMITTED")
                    ),
                    expected_chain_id=result.get("chain_id"),
                )
            except AnvilRpcError as exc:
                return self._remember(self._send_failure_with_submission(result, exc))

            result.update(self._submission_fields(submission))
            result["amount_wei"] = str(amount)
            result["state"] = "PENDING"
            self._remember(result)
        return self._remember(self._await_and_finalize(result))

    def allocate_reward(
        self,
        operation_key: str,
        reward_id: int,
        amount_wei: int,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        reward_id = int(reward_id)
        amount_wei = int(amount_wei)
        result: dict[str, Any] = {
            "kind": "REWARD",
            "operation_key": operation_key,
            "reward_id": reward_id,
            "amount_wei": str(amount_wei),
        }
        with self._serialized_region(operation_key):
            guarded = self._replay_guard(operation_key)
            if guarded is not None:
                return guarded
            guarded = self._logical_replay_guard(
                "REWARD", "reward_id", reward_id, operation_key
            )
            if guarded is not None:
                return guarded
            reason = self._identity_mismatch()
            if reason is not None:
                result.update({"state": "FAILED", "reason": reason})
                return self._remember(result)
            if amount_wei <= 0:
                result.update({"state": "FAILED", "reason": "ZERO_REWARD"})
                return self._remember(result)
            try:
                already = bool(self._view("rewardAllocated", (reward_id,)))
            except AnvilRpcError as exc:
                result.update(
                    {"state": "FAILED", "reason": "RPC_UNAVAILABLE", "detail": str(exc)}
                )
                return self._remember(result)
            if already:
                return self._remember(
                    self._reconcile_reward(result, reward_id, amount_wei)
                )
            try:
                pot = int(self._view("unallocatedPot"))
            except AnvilRpcError as exc:
                result.update(
                    {"state": "FAILED", "reason": "RPC_UNAVAILABLE", "detail": str(exc)}
                )
                return self._remember(result)
            if amount_wei > pot:
                result.update({"state": "FAILED", "reason": "REWARD_EXCEEDS_POT"})
                return self._remember(result)

            data = _call_data(
                "allocateReward", ("uint256", "uint256"), (reward_id, amount_wei)
            )
            try:
                submission = self._prepare_and_send(
                    self._settler_key,
                    self.vault,
                    0,
                    data,
                    gas=250_000,
                    before_broadcast=lambda signed: self._remember(
                        self._signed_record(result, signed, "SUBMITTED")
                    ),
                    expected_chain_id=result.get("chain_id"),
                )
            except AnvilRpcError as exc:
                return self._remember(self._send_failure_with_submission(result, exc))

            result.update(self._submission_fields(submission))
            result["state"] = "PENDING"
            self._remember(result)
        return self._remember(self._await_and_finalize(result))

    def action_status(self, operation_key: str) -> dict[str, Any]:
        action = self._actions.get(operation_key)
        if action is None:
            return {"state": "MISSING", "operation_key": operation_key}
        if action.get("state") == _REORG_PENDING:
            return self._reconcile_reorg_pending(action)
        if action.get("state") in _IN_FLIGHT_STATES:
            return self._reconcile_in_flight(action)
        if action.get("state") == "CONFIRMED":
            return self._verify_confirmed(action)
        return dict(action)

    def pot_wei(self) -> str:
        return str(self._view("unallocatedPot"))

    def accounting(self) -> dict[str, str]:
        open_principal = self._view("totalOpenPrincipal")
        pot = self._view("unallocatedPot")
        claims = self._view("totalOutstandingClaims")
        surplus = self._view("surplus")
        balance = _hex_value(self.rpc.call("eth_getBalance", [self.vault, "latest"]))
        return {
            "open_principal_wei": str(open_principal),
            "unallocated_pot_wei": str(pot),
            "outstanding_claims_wei": str(claims),
            "backed_wei": str(open_principal + pot + claims),
            "surplus_wei": str(surplus),
            "balance_wei": str(balance),
        }

    # --- internals --------------------------------------------------------

    def _view(self, name: str, values: tuple[Any, ...] = ()) -> Any:
        input_types, output_types = _VIEW_SIGNATURES[name]
        raw = self.rpc.call(
            "eth_call",
            [{"to": self.vault, "data": _call_data(name, input_types, values)}, "latest"],
        )
        decoded = abi_decode(output_types, bytes.fromhex(raw[2:]))
        return decoded[0] if len(decoded) == 1 else decoded

    def _get_round(self, round_nonce: int) -> dict[str, Any]:
        raw = self.rpc.call(
            "eth_call",
            [
                {
                    "to": self.vault,
                    "data": _call_data("getRound", ("uint256",), (int(round_nonce),)),
                },
                "latest",
            ],
        )
        decoded = abi_decode([_ROUND_TYPE], bytes.fromhex(raw[2:]))[0]
        return {
            "nonce": decoded[0],
            "principal": decoded[1],
            "openPrincipal": decoded[2],
            "payee": decoded[3],
            "outcome": decoded[4],
            "settled": decoded[5],
            "exists": decoded[6],
        }

    def _claim_amount(self, claim_id: str) -> int | None:
        if claim_id in self._claims:
            return self._claims[claim_id]
        parts = claim_id.split(":")
        if (
            len(parts) == 4
            and parts[0] == "claim"
            and parts[1] == "reward"
        ):
            try:
                return int(parts[3])
            except ValueError:
                return None
        if len(parts) == 3 and parts[0] == "claim" and parts[2] == "refund":
            try:
                round_nonce = int(parts[1])
            except ValueError:
                return None
            round_view = self._get_round(round_nonce)
            if round_view["exists"]:
                self._claims[claim_id] = round_view["principal"]
                return round_view["principal"]
        return None

    def _vault_chain_id(self) -> int | None:
        try:
            return int(self._view("chainId"))
        except Exception:
            return None

    def _live_chain_id(self) -> tuple[int | None, bool]:
        try:
            return _hex_value(self.rpc.call("eth_chainId")), False
        except AnvilRpcError:
            return None, True

    def bound_identity_snapshot(
        self, expected_chain_id: int | str | None = None
    ) -> BoundIdentity:
        """The one identity read primitive for every decision site.

        The vault's immutable ``chainId()`` is read first and the live chain ID
        second, so a switch in the ordering window between them is visible: the
        immutable vault identity still answers the earlier chain while the live
        chain already reports the new one. The two values form one captured
        token; consistency and expected-identity checks stay in the core's
        send-identity rule, and are re-verified as a single consistency check.
        Callers describe the returned token, never their own reads.
        """
        vault_chain = self._vault_chain_id()
        live_chain, live_failed = self._live_chain_id()
        if live_failed or live_chain is None:
            return BoundIdentity(
                live_chain_id=live_chain,
                vault_chain_id=vault_chain,
                problem="UNCERTAIN",
                reason="RPC_UNAVAILABLE",
            )
        decision = core.decide_action(
            core.ActionEvidence(
                send_identity=core.SendIdentityEvidence(
                    live_chain_id=live_chain,
                    vault_chain_id=vault_chain,
                    expected_chain_id=expected_chain_id,
                )
            )
        )
        chain_id = (decision.payload or {}).get("chain_id")
        if decision.kind == "OK":
            return BoundIdentity(
                chain_id=chain_id,
                live_chain_id=live_chain,
                vault_chain_id=vault_chain,
            )
        return BoundIdentity(
            live_chain_id=live_chain,
            vault_chain_id=vault_chain,
            problem=decision.kind,
            reason=decision.reason,
        )

    def _identity_mismatch(self) -> str | None:
        try:
            code = self.rpc.call("eth_getCode", [self.vault, "latest"])
            if code in (None, "0x", "0x0"):
                return "VAULT_IDENTITY_MISMATCH"
            identity = self.bound_identity_snapshot()
            if identity.problem is not None:
                if identity.reason == "WRONG_CHAIN_ID":
                    return "WRONG_CHAIN_ID"
                if identity.reason == "IDENTITY_UNAVAILABLE":
                    return "VAULT_IDENTITY_UNAVAILABLE"
                return "RPC_UNAVAILABLE"
            if self._view("depositor").lower() != self._depositor.lower():
                return "VAULT_IDENTITY_MISMATCH"
            if self._view("payee").lower() != self._payee.lower():
                return "VAULT_IDENTITY_MISMATCH"
            if self._view("settler").lower() != self._settler.lower():
                return "VAULT_IDENTITY_MISMATCH"
        except AnvilRpcError:
            return "RPC_UNAVAILABLE"
        return None

    def _deposit_log(self, round_nonce: int) -> dict[str, Any] | None:
        topic = "0x" + keccak(
            text="RoundDeposited(uint256,address,uint256,uint256)"
        ).hex()
        nonce_topic = "0x" + int(round_nonce).to_bytes(32, "big").hex()
        logs = self.rpc.call(
            "eth_getLogs",
            [
                {
                    "address": self.vault,
                    "fromBlock": "0x0",
                    "toBlock": "latest",
                    "topics": [topic, nonce_topic],
                }
            ],
        )
        return logs[0] if logs else None

    def _prepare_and_send(
        self,
        private_key: str,
        to: str,
        value: int,
        data: str,
        gas: int = 500_000,
        *,
        nonce: int | None = None,
        gas_price: int | None = None,
        before_broadcast: Callable[[dict[str, Any]], None] | None = None,
        expected_chain_id: int | str | None = None,
    ) -> dict[str, Any]:
        # Clause 6 extended to sends: every broadcast (first send, replacement,
        # identical rebroadcast, retry) is positively identity-verified before
        # the transaction is signed or submitted. Failure is a typed stop. The
        # verified chain identity is captured ONCE and is the value signed;
        # there is no re-read between the gate and the signature.
        problem, verified_chain_id = self._pre_send_identity_snapshot(
            expected_chain_id
        )
        if problem is not None:
            state, reason, _detail = problem
            raise PreSendIdentityStop(state, reason)
        account = Account.from_key(private_key)
        chain_id = self._signing_chain_id(int(verified_chain_id))
        if nonce is None:
            nonce = _hex_value(
                self.rpc.call("eth_getTransactionCount", [account.address, "pending"])
            )
        if gas_price is None:
            gas_price = _hex_value(self.rpc.call("eth_gasPrice"))
        transaction = {
            "nonce": int(nonce),
            "gasPrice": int(gas_price),
            "gas": gas,
            "to": to,
            "value": int(value),
            "data": data,
            "chainId": chain_id,
        }
        signed = Account.sign_transaction(transaction, private_key)
        raw = getattr(signed, "raw_transaction", None)
        if raw is None:
            raw = signed.rawTransaction
        tx_hash = "0x" + keccak(raw).hex()
        submission = {
            "tx_hash": tx_hash,
            "nonce": int(nonce),
            "gas_price": int(gas_price),
            "gas": gas,
            "data": data,
            "to": to,
            "value_wei": str(int(value)),
            "chain_id": str(chain_id),
        }
        if before_broadcast is not None:
            before_broadcast(submission)
        try:
            self.rpc.call("eth_sendRawTransaction", ["0x" + raw.hex()])
        except AnvilRpcError as exc:
            exc.submission = submission
            raise
        return submission

    def _send(
        self,
        private_key: str,
        to: str,
        value: int,
        data: str,
        gas: int = 500_000,
    ) -> str:
        submission = self._prepare_and_send(private_key, to, value, data, gas=gas)
        return submission["tx_hash"]

    @staticmethod
    def _submission_fields(submission: dict[str, Any]) -> dict[str, Any]:
        return {
            "tx_hash": submission["tx_hash"],
            "nonce": submission["nonce"],
            "gas_price": submission["gas_price"],
            "gas": submission.get("gas"),
            "data": submission.get("data"),
            "chain_id": submission.get("chain_id"),
            "submitted_at": time.time(),
        }

    def _signed_record(
        self, result: dict[str, Any], submission: dict[str, Any], state: str
    ) -> dict[str, Any]:
        record = dict(result)
        record.update(self._submission_fields(submission))
        record.update({"state": state, "reason": None})
        return record

    def _send_failure_with_submission(
        self, result: dict[str, Any], exc: AnvilRpcError
    ) -> dict[str, Any]:
        failed = dict(result)
        submission = getattr(exc, "submission", None)
        if submission is not None:
            failed.update(self._submission_fields(submission))
        return self._send_failure(failed, exc)

    def _reconcile_send_failure(
        self, action: dict[str, Any], exc: Exception
    ) -> dict[str, Any]:
        """A NONCE_CONSUMED send is reconciled with the original, never FAILED."""
        if self._classify_send_error(exc) == "NONCE_CONSUMED":
            try:
                _found, receipt = self._receipt_for_action(action)
                if receipt is not None:
                    return self._remember(
                        self._finalize_with_identity(action, receipt)
                    )
                reconciled = self._reconcile_without_receipt(action)
                if reconciled is not None:
                    return self._remember(reconciled)
            except AnvilRpcError:
                pass
        return self._remember(self._send_failure(action, exc))

    @staticmethod
    def _classify_send_error(exc: Exception) -> str:
        text = str(exc).lower()
        if (
            "insufficient funds" in text
            or "insufficient balance" in text
            or "funds for gas" in text
        ):
            return "GAS_UNFUNDED"
        if "nonce too low" in text:
            return "NONCE_CONSUMED"
        # Any other send failure may have reached the node (network error,
        # lost response, proxy error such as HTTP 503, timeout). The fate of
        # the send is unknown, so it is UNCERTAIN until chain evidence is
        # reconciled; it is never a retryable FAILED.
        return "BROADCAST_UNCERTAIN"

    def _send_failure(
        self, result: dict[str, Any], exc: Exception
    ) -> dict[str, Any]:
        updated = dict(result)
        if isinstance(exc, PreSendIdentityStop):
            # Refused before broadcast: keep the frozen stored chain ID and
            # surface the typed identity stop instead of an uncertain send.
            updated.update({"state": exc.state, "reason": exc.reason})
            updated.pop("recovery", None)
            return updated
        reason = self._classify_send_error(exc)
        updated["detail"] = str(exc)
        if reason in ("BROADCAST_UNCERTAIN", "NONCE_CONSUMED"):
            # Clause 5: a nonce consumed by a mined original may surface only
            # as "nonce too low" on a decision made after the last lookup. It
            # is an unknown outcome to reconcile, never a retryable FAILED.
            updated.update(
                {
                    "state": "UNCERTAIN",
                    "reason": reason,
                    "recovery": "AWAITING_RECONCILIATION",
                }
            )
        else:
            updated.update({"state": "FAILED", "reason": reason})
        return updated

    def _wait_receipt(
        self, tx_hash: str, timeout: float | None = None
    ) -> dict | None:
        timeout = self.receipt_timeout if timeout is None else timeout
        deadline = time.time() + timeout
        while time.time() < deadline:
            receipt = self.rpc.call("eth_getTransactionReceipt", [tx_hash])
            if receipt is not None:
                return receipt
            time.sleep(0.02)
        return None

    def _block_time(self, block_number: str) -> str | None:
        try:
            block = self.rpc.call("eth_getBlockByNumber", [block_number, False])
        except AnvilRpcError:
            return None
        if block is None:
            return None
        return datetime.fromtimestamp(int(block["timestamp"], 16), tz=UTC).isoformat()

    @staticmethod
    def _receipt_summary(receipt: dict[str, Any]) -> dict[str, Any]:
        return {
            key: receipt.get(key)
            for key in (
                "transactionHash",
                "blockNumber",
                "blockHash",
                "status",
                "from",
                "to",
            )
        }

    def _confirmation_depth(self, block_number: int) -> int:
        latest = _hex_value(self.rpc.call("eth_blockNumber"))
        return max(0, int(latest) - int(block_number) + 1)

    def _await_confirmations(self, block_number: int) -> int:
        if self.confirmations <= 1:
            return 1
        deadline = time.time() + self.confirmation_timeout
        while True:
            depth = self._confirmation_depth(block_number)
            if depth >= self.confirmations or time.time() >= deadline:
                return depth
            time.sleep(0.02)

    def _vault_logs(self, receipt: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            log
            for log in receipt.get("logs", []) or []
            if str(log.get("address", "")).lower() == self.vault.lower()
        ]

    def _verify_expected_event(
        self, result: dict[str, Any], receipt: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        kind = result.get("kind")
        logs = self._vault_logs(receipt)
        stored_chain = result.get("chain_id")
        if stored_chain is None:
            identity = self.bound_identity_snapshot()
            if identity.problem is not None:
                return "CHAIN_ID_MISMATCH", {"detail": identity.reason}
            expected_chain = str(identity.chain_id)
        else:
            expected_chain = str(stored_chain)
        if kind == "SETTLE":
            topic1 = "0x" + int(result["round_nonce"]).to_bytes(32, "big").hex()
            matching = [
                log
                for log in logs
                if log.get("topics")
                and log["topics"][0].lower() == _ROUND_SETTLED_TOPIC.lower()
                and len(log["topics"]) > 1
                and log["topics"][1].lower() == topic1.lower()
            ]
            if not matching:
                return "EXPECTED_EVENT_MISSING", {}
            code, principal, chain_id = abi_decode(
                ["uint8", "uint256", "uint256"],
                bytes.fromhex(matching[0]["data"][2:]),
            )
            extra = {
                "principal_wei": str(principal),
                "event_chain_id": str(chain_id),
            }
            if str(chain_id) != expected_chain:
                return "CHAIN_ID_MISMATCH", extra
            onchain_outcome = _OUTCOME_NAMES.get(int(code))
            if onchain_outcome != result.get("outcome"):
                extra["chain_outcome"] = onchain_outcome
                return "ONCHAIN_OUTCOME_MISMATCH", extra
            try:
                round_view = self._get_round(int(result["round_nonce"]))
            except AnvilRpcError as exc:
                return "RPC_UNAVAILABLE", {"detail": str(exc)}
            if (
                not round_view["settled"]
                or _OUTCOME_NAMES.get(int(round_view["outcome"]))
                != result.get("outcome")
            ):
                return "GETTER_MISMATCH", extra
            return None
        if kind == "CLAIM":
            matching = [
                log
                for log in logs
                if log.get("topics")
                and log["topics"][0].lower() == _CLAIM_WITHDRAWN_TOPIC.lower()
            ]
            if not matching:
                return "EXPECTED_EVENT_MISSING", {}
            topics = matching[0].get("topics") or []
            if len(topics) > 2:
                try:
                    recipient = to_checksum_address("0x" + topics[2][-40:])
                except ValueError:
                    recipient = None
                if recipient is None or recipient.lower() != self._payee.lower():
                    return "CLAIM_RECIPIENT_MISMATCH", {
                        "observed_recipient": recipient
                    }
            amount = abi_decode(
                ["uint256"], bytes.fromhex(matching[0]["data"][2:])
            )[0]
            if str(amount) != str(result.get("amount_wei")):
                return "CLAIM_AMOUNT_MISMATCH", {
                    "observed_amount_wei": str(amount)
                }
            return None
        if kind == "REWARD":
            topic1 = "0x" + int(result["reward_id"]).to_bytes(32, "big").hex()
            matching = [
                log
                for log in logs
                if log.get("topics")
                and log["topics"][0].lower() == _REWARD_ALLOCATED_TOPIC.lower()
                and len(log["topics"]) > 1
                and log["topics"][1].lower() == topic1.lower()
            ]
            if not matching:
                return "EXPECTED_EVENT_MISSING", {}
            amount, pot_after, chain_id = abi_decode(
                ["uint256", "uint256", "uint256"],
                bytes.fromhex(matching[0]["data"][2:]),
            )
            extra = {
                "pot_wei": str(pot_after),
                "event_chain_id": str(chain_id),
            }
            if str(amount) != str(result.get("amount_wei")):
                extra["observed_amount_wei"] = str(amount)
                return "ONCHAIN_REWARD_MISMATCH", extra
            if str(chain_id) != expected_chain:
                return "CHAIN_ID_MISMATCH", extra
            if not self._view("rewardAllocated", (int(result["reward_id"]),)):
                return "GETTER_MISMATCH", extra
            return None
        return None

    def _apply_confirmed_effects(self, result: dict[str, Any]) -> dict[str, Any]:
        kind = result.get("kind")
        if kind == "SETTLE":
            if result.get("outcome") in ("HIT", "VOID"):
                amount = result.get("principal_wei")
                if amount is None:
                    amount = self._get_round(int(result["round_nonce"]))["principal"]
                claim_id = f"claim:{result['round_nonce']}:refund"
                self._claims[claim_id] = int(amount)
                result["claim_id"] = claim_id
                result["claim_amount_wei"] = str(amount)
            else:
                result["pot_wei"] = str(self.pot_wei())
        elif kind == "REWARD":
            amount = int(result["amount_wei"])
            claim_id = f"claim:reward:{result['reward_id']}:{amount}"
            self._claims[claim_id] = amount
            result["claim_id"] = claim_id
            result["claim_amount_wei"] = str(amount)
            result["pot_wei"] = str(self._view("unallocatedPot"))
        return result

    def _pre_send_identity_snapshot(
        self, expected_chain_id: int | str | None = None
    ) -> tuple[tuple[str, str, str | None] | None, int | None]:
        """Capture verified identity once for one signing region.

        The stored chain ID is part of the frozen intent: it is compared with
        the vault's immutable chainId() and the live chain, and it is never
        rewritten. An unavailable vault identity is a typed stop, not a
        pass-by-omission. The returned chain ID is the identity the caller
        signs; no second read may replace it.
        """
        identity = self.bound_identity_snapshot(expected_chain_id)
        if identity.problem is None:
            return None, identity.chain_id
        return (identity.problem, identity.reason, None), None

    def _pre_send_identity_problem(
        self, expected_chain_id: int | str | None = None
    ) -> tuple[str, str, str | None] | None:
        problem, _chain_id = self._pre_send_identity_snapshot(expected_chain_id)
        return problem

    def _signing_chain_id(self, verified_chain_id: int) -> int:
        """The verified identity is the value signed; never re-read here."""
        return int(verified_chain_id)

    def _chain_identity_problem(
        self, result: dict[str, Any]
    ) -> tuple[str, str, str | None] | None:
        """Return a terminal identity problem, or None when identity is intact.

        The stored chain ID is immutable: a mismatch never overwrites it. The
        token is captured once for this decision, and describes both the live
        chain and the vault's immutable chainId().
        """
        identity = self.bound_identity_snapshot()
        if identity.problem is not None:
            return (identity.problem, identity.reason, None)
        stored_chain = result.get("chain_id")
        if stored_chain is None:
            result["chain_id"] = str(identity.chain_id)
            return None
        try:
            expected_chain = int(stored_chain)
        except (TypeError, ValueError):
            return ("MISMATCH", "WRONG_CHAIN_ID", None)
        if expected_chain != identity.chain_id:
            return ("MISMATCH", "WRONG_CHAIN_ID", None)
        return None

    def _bound_reorg_identity_problem(
        self, record: dict[str, Any], verified_chain_id: int | None
    ) -> tuple[str, str, str | None] | None:
        """Verify at the decision point that the gathered identity still holds.

        The chain identity captured before the gather is the value the evidence
        describes. The decision-point token re-reads the live identity after the
        vault read, so a switch in either ordering window is a typed stop. If
        the token has drifted, the evidence is not consistent and the decision
        fails closed.
        """
        if verified_chain_id is None:
            return ("UNCERTAIN", "IDENTITY_UNAVAILABLE", None)
        identity = self.bound_identity_snapshot()
        if identity.problem is not None:
            return (identity.problem, identity.reason, None)
        try:
            stored_chain = int(record.get("chain_id"))
        except (TypeError, ValueError):
            return ("MISMATCH", "WRONG_CHAIN_ID", None)
        if (
            stored_chain != verified_chain_id
            or identity.chain_id != verified_chain_id
        ):
            return ("MISMATCH", "WRONG_CHAIN_ID", None)
        return None

    def _finalize(
        self, result: dict[str, Any], receipt: dict[str, Any]
    ) -> dict[str, Any]:
        """Confirm only through the decision core's full canonical checks."""
        updated = dict(result)
        updated.setdefault("state", "PENDING")
        updated["receipt"] = self._receipt_summary(receipt)
        block_number = int(receipt["blockNumber"], 16)
        block_hash = receipt["blockHash"]
        updated["block_number"] = block_number
        updated["block_hash"] = block_hash
        tx_hash = str(receipt.get("transactionHash") or updated.get("tx_hash") or "")
        depth_safe = self._confirmation_depth_safe(block_number)

        def decide(
            receipt_evidence: core.ReceiptEvidence,
            *,
            identity_problem: str | None = None,
            identity_detail: str | None = None,
            event_problem: str | None = None,
            event_outcome: str | None = None,
            event_detail: str | None = None,
        ) -> core.ActionDecision:
            decision = core.decide_action(
                core.ActionEvidence(
                    stored=updated,
                    receipt=receipt_evidence,
                    required_confirmations=self.confirmations,
                    identity_problem=identity_problem,
                    identity_detail=identity_detail,
                    event_problem=event_problem,
                    event_outcome=event_outcome,
                    event_detail=event_detail,
                    invalidated_block_hash=updated.get("invalidated_block_hash"),
                    invalidated_block_number=updated.get(
                        "invalidated_block_number"
                    ),
                    now=time.time(),
                    horizon_seconds=self.reorg_recovery_horizon,
                    pending_since=updated.get("reorg_pending_since"),
                )
            )
            updated.update(decision.mutation or {})
            return decision

        if _hex_value(receipt["status"]) != 1:
            decide(
                core.ReceiptEvidence(
                    present=True,
                    tx_hash=tx_hash,
                    status=0,
                    block_number=block_number,
                    block_hash=block_hash,
                    confirmations=depth_safe,
                )
            )
            return updated

        problem = self._chain_identity_problem(updated)
        if problem is not None:
            state, reason, detail = problem
            decide(
                core.ReceiptEvidence(
                    present=True,
                    tx_hash=tx_hash,
                    status=1,
                    block_number=block_number,
                    block_hash=block_hash,
                    confirmations=depth_safe,
                    canonical=None,
                ),
                identity_problem=("MISMATCH" if state == "MISMATCH" else reason),
                identity_detail=detail,
            )
            return updated

        try:
            mismatch = self._verify_expected_event(updated, receipt)
        except AnvilRpcError as exc:
            decide(
                core.ReceiptEvidence(
                    present=True,
                    tx_hash=tx_hash,
                    status=1,
                    block_number=block_number,
                    block_hash=block_hash,
                    confirmations=depth_safe,
                    canonical=None,
                ),
                event_problem="RPC_UNAVAILABLE",
                event_detail=str(exc),
            )
            updated["detail"] = str(exc)
            return updated
        if mismatch is not None:
            reason, extra = mismatch
            updated.update(extra)
            decide(
                core.ReceiptEvidence(
                    present=True,
                    tx_hash=tx_hash,
                    status=1,
                    block_number=block_number,
                    block_hash=block_hash,
                    confirmations=depth_safe,
                    canonical=None,
                ),
                event_problem=reason,
                event_outcome=extra.get("chain_outcome"),
                event_detail=extra.get("detail"),
            )
            return updated

        depth = self._await_confirmations(block_number)
        updated["confirmations"] = depth
        if depth < self.confirmations:
            decide(
                core.ReceiptEvidence(
                    present=True,
                    tx_hash=tx_hash,
                    status=1,
                    block_number=block_number,
                    block_hash=block_hash,
                    confirmations=depth,
                    canonical=None,
                )
            )
            return updated

        # Clause 3: identity is verified again after the confirmation depth is
        # reached, and therefore on every reconcile-finalize, not only before
        # the wait. A mid-confirmation identity change stops the action.
        problem = self._chain_identity_problem(updated)
        if problem is not None:
            state, reason, detail = problem
            decide(
                core.ReceiptEvidence(
                    present=True,
                    tx_hash=tx_hash,
                    status=1,
                    block_number=block_number,
                    block_hash=block_hash,
                    confirmations=depth,
                    canonical=None,
                ),
                identity_problem=("MISMATCH" if state == "MISMATCH" else reason),
                identity_detail=detail,
            )
            return updated

        canonical_unavailable = False
        try:
            canonical = self.rpc.call(
                "eth_getBlockByNumber", [receipt["blockNumber"], False]
            )
        except AnvilRpcError as exc:
            canonical = None
            canonical_unavailable = True
        canonical_ok = canonical is not None and str(
            canonical.get("hash", "")
        ).lower() == str(block_hash).lower()
        decision = decide(
            core.ReceiptEvidence(
                present=True,
                tx_hash=tx_hash,
                status=1,
                block_number=block_number,
                block_hash=block_hash,
                confirmations=depth,
                canonical=None if canonical_unavailable else canonical_ok,
            )
        )
        if decision.kind == core.CONFIRM:
            if (decision.mutation or {}).get("_reorg_restore"):
                # The preserved payload already carries every behavioural fact;
                # a re-mine only moves the block identity.
                return updated
            updated.pop("detail", None)
            updated["confirmed_at"] = self._block_time(receipt["blockNumber"])
            return self._apply_confirmed_effects(updated)
        return updated

    def _await_and_finalize(self, result: dict[str, Any]) -> dict[str, Any]:
        tx_hash = result.get("tx_hash")
        if not self._action_tx_hashes(result):
            return dict(result)
        try:
            receipt = self._wait_receipt(tx_hash) if tx_hash else None
            if receipt is None:
                # Clause 7: a superseded original may be the hash that mined.
                _found, receipt = self._receipt_for_action(result)
        except AnvilRpcError as exc:
            updated = dict(result)
            updated.update(
                {
                    "state": "UNCERTAIN",
                    "reason": "RPC_UNAVAILABLE",
                    "detail": str(exc),
                }
            )
            return updated
        if receipt is None:
            try:
                reconciled = self._reconcile_without_receipt(result)
            except AnvilRpcError:
                reconciled = None
            if reconciled is not None:
                return reconciled
            updated = dict(result)
            updated.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return updated
        return self._finalize_with_identity(result, receipt)

    def _find_event(
        self, topic0: str, indexed_value: int
    ) -> dict[str, Any] | None:
        topic1 = "0x" + int(indexed_value).to_bytes(32, "big").hex()
        logs = self.rpc.call(
            "eth_getLogs",
            [
                {
                    "address": self.vault,
                    "fromBlock": "0x0",
                    "toBlock": "latest",
                    "topics": [topic0, topic1],
                }
            ],
        )
        return logs[-1] if logs else None

    def _reconcile_settled(
        self,
        result: dict[str, Any],
        round_view: dict[str, Any],
        requested_outcome: str,
    ) -> dict[str, Any]:
        updated = dict(result)
        onchain_outcome = _OUTCOME_NAMES.get(int(round_view["outcome"]))
        updated["chain_outcome"] = onchain_outcome
        if onchain_outcome != requested_outcome:
            updated.update(
                {"state": "MISMATCH", "reason": "ONCHAIN_OUTCOME_MISMATCH"}
            )
            return updated
        updated["principal_wei"] = str(round_view["principal"])
        try:
            log = self._find_event(
                _ROUND_SETTLED_TOPIC, int(result["round_nonce"])
            )
        except AnvilRpcError as exc:
            updated.update(
                {
                    "state": "UNCERTAIN",
                    "reason": "RPC_UNAVAILABLE",
                    "detail": str(exc),
                }
            )
            return updated
        if log is None:
            updated.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return updated
        updated["tx_hash"] = log.get("transactionHash")
        updated["block_number"] = int(log["blockNumber"], 16)
        updated["block_hash"] = log["blockHash"]
        if updated.get("chain_id") is None:
            try:
                _code, _principal, event_chain = abi_decode(
                    ["uint8", "uint256", "uint256"],
                    bytes.fromhex(log["data"][2:]),
                )
                updated["chain_id"] = str(event_chain)
            except (ValueError, TypeError):
                pass
        try:
            receipt = self.rpc.call(
                "eth_getTransactionReceipt", [log["transactionHash"]]
            )
        except AnvilRpcError:
            receipt = None
        if receipt is None:
            updated.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return updated
        finalized = self._finalize(updated, receipt)
        if finalized.get("state") == "CONFIRMED":
            finalized["reason"] = "RECONCILED_EXISTING"
        return finalized

    def _confirmation_depth_safe(self, block_number: int) -> int:
        try:
            return self._confirmation_depth(block_number)
        except AnvilRpcError:
            return 0

    def _reconcile_reward(
        self, result: dict[str, Any], reward_id: int, amount_wei: int
    ) -> dict[str, Any]:
        updated = dict(result)
        try:
            log = self._find_event(_REWARD_ALLOCATED_TOPIC, reward_id)
        except AnvilRpcError as exc:
            updated.update(
                {
                    "state": "UNCERTAIN",
                    "reason": "RPC_UNAVAILABLE",
                    "detail": str(exc),
                }
            )
            return updated
        if log is None:
            updated.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return updated
        amount, pot_after, event_chain = abi_decode(
            ["uint256", "uint256", "uint256"],
            bytes.fromhex(log["data"][2:]),
        )
        if str(amount) != str(amount_wei):
            updated.update(
                {
                    "state": "MISMATCH",
                    "reason": "ONCHAIN_REWARD_MISMATCH",
                    "observed_amount_wei": str(amount),
                }
            )
            return updated
        updated.update(
            {
                "tx_hash": log.get("transactionHash"),
                "block_number": int(log["blockNumber"], 16),
                "block_hash": log["blockHash"],
                "pot_wei": str(pot_after),
            }
        )
        if updated.get("chain_id") is None:
            updated["chain_id"] = str(event_chain)
        try:
            receipt = self.rpc.call(
                "eth_getTransactionReceipt", [log["transactionHash"]]
            )
        except AnvilRpcError:
            receipt = None
        if receipt is None:
            updated.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return updated
        finalized = self._finalize(updated, receipt)
        if finalized.get("state") == "CONFIRMED":
            finalized["reason"] = "RECONCILED_EXISTING"
        return finalized

    def _reconcile_without_receipt(
        self, action: dict[str, Any]
    ) -> dict[str, Any] | None:
        kind = action.get("kind")
        if kind == "SETTLE":
            round_view = self._get_round(int(action["round_nonce"]))
            if round_view["settled"]:
                return self._reconcile_settled(
                    dict(action), round_view, action["outcome"]
                )
            return None
        if kind == "REWARD":
            if self._view("rewardAllocated", (int(action["reward_id"]),)):
                return self._reconcile_reward(
                    dict(action),
                    int(action["reward_id"]),
                    int(action["amount_wei"]),
                )
            return None
        return None

    def _signing_key(self, action: dict[str, Any]) -> str:
        if action.get("kind") == "CLAIM":
            return self._claimer_key
        return self._settler_key

    def _sender_nonces(self, action: dict[str, Any]) -> tuple[int, int]:
        address = Account.from_key(self._signing_key(action)).address
        pending = _hex_value(
            self.rpc.call("eth_getTransactionCount", [address, "pending"])
        )
        latest = _hex_value(
            self.rpc.call("eth_getTransactionCount", [address, "latest"])
        )
        return int(pending), int(latest)

    def _action_data(self, action: dict[str, Any]) -> str:
        kind = action.get("kind")
        if kind == "SETTLE":
            return _call_data(
                "settle",
                ("uint256", "uint8"),
                (int(action["round_nonce"]), _OUTCOME_CODES[action["outcome"]]),
            )
        if kind == "REWARD":
            return _call_data(
                "allocateReward",
                ("uint256", "uint256"),
                (int(action["reward_id"]), int(action["amount_wei"])),
            )
        if kind == "CLAIM":
            return _call_data("claim", ("uint256",), (int(action["amount_wei"]),))
        raise AnvilRpcError(f"cannot rebuild calldata for {kind!r}")

    def _replacement_record(
        self, action: dict[str, Any], submission: dict[str, Any], state: str
    ) -> dict[str, Any]:
        updated = dict(action)
        stored_chain = updated.get("chain_id")
        old_tx = updated.get("tx_hash")
        superseded = updated.setdefault("superseded_tx_hashes", [])
        if old_tx and old_tx not in superseded:
            superseded.append(old_tx)
        updated.update(self._submission_fields(submission))
        if stored_chain is not None:
            # The stored chain ID is part of the frozen intent; no send or
            # replacement path may rewrite it.
            updated["chain_id"] = stored_chain
        updated.update({"state": state, "reason": None, "resubmit_ready": False})
        updated.pop("recovery", None)
        updated.pop("detail", None)
        return updated

    def _replace_locked(
        self, action: dict[str, Any], *, fresh_nonce: bool = False
    ) -> dict[str, Any]:
        """Decide, sign, record and broadcast a replacement as one serialized act."""
        data = action.get("data") or self._action_data(action)
        signing_key = self._signing_key(action)
        stored_nonce = action.get("nonce")
        if fresh_nonce or stored_nonce is None:
            pending, _latest = self._sender_nonces(action)
            nonce = pending
        else:
            nonce = int(stored_nonce)
        previous_gas = action.get("gas_price")
        gas_price = None
        if previous_gas is not None:
            gas_price = max(
                int(previous_gas) * 125 // 100 + 1, int(previous_gas) + 1
            )
        gas = int(action.get("gas") or 250_000)
        try:
            submission = self._prepare_and_send(
                signing_key,
                self.vault,
                0,
                data,
                gas=gas,
                nonce=nonce,
                gas_price=gas_price,
                before_broadcast=lambda signed: self._remember(
                    self._replacement_record(action, signed, "SUBMITTED")
                ),
                expected_chain_id=action.get("chain_id"),
            )
        except AnvilRpcError as exc:
            submission = getattr(exc, "submission", None)
            failed = (
                self._replacement_record(action, submission, "SUBMITTED")
                if submission is not None
                else dict(action)
            )
            return self._reconcile_send_failure(failed, exc)
        updated = self._replacement_record(action, submission, "PENDING")
        self._remember(updated)
        return updated

    def _replace(
        self, action: dict[str, Any], *, fresh_nonce: bool = False
    ) -> dict[str, Any]:
        with self._send_lock:
            pending = self._replace_locked(action, fresh_nonce=fresh_nonce)
        if pending.get("state") in ("PENDING", "SUBMITTED"):
            return self._remember(self._await_and_finalize(pending))
        return pending

    def _transaction_in_flight(self, tx_hash: str) -> bool:
        try:
            return (
                self.rpc.call("eth_getTransactionByHash", [tx_hash]) is not None
            )
        except AnvilRpcError:
            # If in-flight status cannot be excluded, never broadcast.
            return True

    def _rebroadcast_identical(
        self, action: dict[str, Any]
    ) -> dict[str, Any]:
        """Replay the frozen signed transaction, preserving its identity."""
        stored_hash = str(action.get("tx_hash") or "").lower()

        def verify(signed: dict[str, Any]) -> None:
            if str(signed.get("tx_hash", "")).lower() != stored_hash:
                raise AnvilRpcError(
                    "recovery changed the frozen transaction identity"
                )

        submission = self._prepare_and_send(
            self._signing_key(action),
            self.vault,
            0,
            action.get("data") or self._action_data(action),
            gas=int(action.get("gas") or 250_000),
            nonce=int(action["nonce"]),
            gas_price=(
                int(action["gas_price"])
                if action.get("gas_price") is not None
                else None
            ),
            before_broadcast=verify,
            expected_chain_id=action.get("chain_id"),
        )
        updated = dict(action)
        stored_chain = updated.get("chain_id")
        updated.update(self._submission_fields(submission))
        if stored_chain is not None:
            updated["chain_id"] = stored_chain
        updated.update({"state": "PENDING", "reason": None})
        updated.pop("recovery", None)
        self._remember(updated)
        return updated

    def _confirmed_identity_drift(
        self, action: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Surface a later identity drift beside a preserved confirmation."""
        identity = self.bound_identity_snapshot()
        if identity.problem != "MISMATCH":
            return None
        incoming = dict(action)
        incoming.update(
            {
                "state": core.MISMATCH_STATE,
                "reason": "WRONG_CHAIN_ID",
                "observed_chain_id": identity.live_chain_id,
            }
        )
        return self._remember(incoming)

    def _verify_confirmed(self, action: dict[str, Any]) -> dict[str, Any]:
        block_number = action.get("block_number")
        block_hash = action.get("block_hash")
        if block_number is None or block_hash is None:
            return dict(action)
        drift = self._confirmed_identity_drift(action)
        if drift is not None:
            return drift
        try:
            canonical = self.rpc.call(
                "eth_getBlockByNumber", [hex(int(block_number)), False]
            )
        except AnvilRpcError:
            return dict(action)
        canonical_hash = (
            str(canonical.get("hash", "")).lower() if canonical is not None else ""
        )
        if canonical is not None and canonical_hash == str(block_hash).lower():
            return dict(action)
        # The block that carried the frozen confirmation is no longer canonical.
        # The transaction identity is part of the frozen intent, so the reorg
        # handler looks for that same transaction before deciding any outcome.
        return self._reconcile_reorged_confirmation(
            action, int(block_number), str(block_hash)
        )

    def _strict_receipt_evidence(
        self, receipt: dict[str, Any] | None
    ) -> core.ReceiptEvidence | None:
        if receipt is None:
            return None
        block_number = int(receipt["blockNumber"], 16)
        tx_hash = str(receipt.get("transactionHash") or "")
        status = int(_hex_value(receipt["status"]))
        block_hash = str(receipt.get("blockHash") or "")
        if status == 0:
            # Reverted evidence is complete without depth/canonicality.
            return core.ReceiptEvidence(
                present=True,
                tx_hash=tx_hash,
                status=0,
                block_number=block_number,
                block_hash=block_hash,
                summary=self._receipt_summary(receipt),
            )
        try:
            depth = self._confirmation_depth(block_number)
            block = self.rpc.call(
                "eth_getBlockByNumber", [receipt["blockNumber"], False]
            )
        except AnvilRpcError:
            return core.ReceiptEvidence(
                present=True,
                tx_hash=tx_hash,
                status=status,
                block_number=block_number,
                block_hash=block_hash,
                error="RPC_UNAVAILABLE",
                summary=self._receipt_summary(receipt),
            )
        canonical = block is not None and str(block.get("hash", "")).lower() == (
            block_hash.lower()
        )
        return core.ReceiptEvidence(
            present=True,
            tx_hash=tx_hash,
            status=status,
            block_number=block_number,
            block_hash=block_hash,
            confirmations=depth,
            canonical=canonical,
            summary=self._receipt_summary(receipt),
        )

    def _decide_reorg_record(
        self,
        stored: dict[str, Any],
        *,
        receipt: dict[str, Any] | None,
        receipt_check_failed: bool = False,
        pending_since: float | None = None,
    ) -> tuple[core.ActionDecision, dict[str, Any]]:
        """Gather the complete reorg evidence once, then apply the core decision."""
        record = dict(stored)
        problem = self._chain_identity_problem(record)
        identity_code = None
        identity_detail = None
        verified_chain_id = None
        if problem is not None:
            state, reason, detail = problem
            identity_code = "MISMATCH" if state == "MISMATCH" else reason
            identity_detail = detail
        else:
            try:
                verified_chain_id = int(record.get("chain_id"))
            except (TypeError, ValueError):
                verified_chain_id = None
        event_problem = None
        event_outcome = None
        event_detail = None
        extra: dict[str, Any] = {}
        if receipt is not None and "logs" in receipt and identity_code is None:
            probe = dict(record)
            probe["receipt"] = self._receipt_summary(receipt)
            probe["block_number"] = int(receipt["blockNumber"], 16)
            probe["block_hash"] = receipt["blockHash"]
            try:
                mismatch = self._verify_expected_event(probe, receipt)
            except AnvilRpcError as exc:
                mismatch = ("RPC_UNAVAILABLE", {"detail": str(exc)})
            if mismatch is not None:
                event_problem, extra = mismatch
                event_outcome = extra.get("chain_outcome")
                event_detail = extra.get("detail")
        receipt_evidence = self._strict_receipt_evidence(receipt)
        if identity_code is None:
            drift = self._bound_reorg_identity_problem(record, verified_chain_id)
            if drift is not None:
                state, reason, detail = drift
                identity_code = "MISMATCH" if state == "MISMATCH" else reason
                identity_detail = detail
        evidence = core.ReorgEvidence(
            stored=record,
            receipt=receipt_evidence,
            receipt_check_failed=receipt_check_failed,
            required_confirmations=self.confirmations,
            identity_problem=identity_code,
            identity_detail=identity_detail,
            event_problem=event_problem,
            event_outcome=event_outcome,
            event_detail=event_detail,
            invalidated_block_hash=record.get("invalidated_block_hash"),
            invalidated_block_number=record.get("invalidated_block_number"),
            now=time.time(),
            horizon_seconds=self.reorg_recovery_horizon,
            pending_since=(
                pending_since
                if pending_since is not None
                else record.get("reorg_pending_since")
            ),
        )
        decision = core.decide_action(
            core.ActionEvidence(
                stored=evidence.stored,
                receipt=evidence.receipt,
                receipt_check_failed=evidence.receipt_check_failed,
                required_confirmations=evidence.required_confirmations,
                identity_problem=evidence.identity_problem,
                identity_detail=evidence.identity_detail,
                event_problem=evidence.event_problem,
                event_outcome=evidence.event_outcome,
                event_detail=evidence.event_detail,
                invalidated_block_hash=evidence.invalidated_block_hash,
                invalidated_block_number=evidence.invalidated_block_number,
                now=evidence.now,
                horizon_seconds=evidence.horizon_seconds,
                pending_since=evidence.pending_since,
            )
        )
        merged = dict(decision.mutation or record)
        if merged.get("state") == "CONFIRMED":
            origin = record.get("invalidated_block_hash")
            if origin is not None:
                merged["_reorg_restore_origin"] = origin
        for key, value in extra.items():
            if key not in ("chain_outcome", "detail"):
                merged[key] = value
        return decision, merged

    def _reconcile_reorged_confirmation(
        self,
        action: dict[str, Any],
        invalidated_block_number: int,
        invalidated_block_hash: str,
    ) -> dict[str, Any]:
        """Apply the reorg/re-mine exception table to a stored confirmation.

        The original record is the preserved payload; the core decides the
        typed transition and the callers apply it verbatim.
        """
        original = dict(action)
        original["invalidated_block_hash"] = str(invalidated_block_hash)
        original["invalidated_block_number"] = int(invalidated_block_number)
        pending_since = time.time()
        try:
            _found, receipt = self._receipt_for_action(original)
            check_failed = False
        except AnvilRpcError:
            receipt = None
            check_failed = True
        _decision, record = self._decide_reorg_record(
            original,
            receipt=receipt,
            receipt_check_failed=check_failed,
            pending_since=pending_since,
        )
        return self._remember(record)

    def _reconcile_reorg_pending(self, action: dict[str, Any]) -> dict[str, Any]:
        """Wait for the same transaction; never rebroadcast a reorged record."""
        current = dict(action)
        try:
            _found, receipt = self._receipt_for_action(current)
            check_failed = False
        except AnvilRpcError:
            receipt = None
            check_failed = True
        _decision, record = self._decide_reorg_record(
            current, receipt=receipt, receipt_check_failed=check_failed
        )
        return self._remember(record)

    def _restore_confirmed_payload(
        self, preserved: dict[str, Any], receipt: dict[str, Any]
    ) -> dict[str, Any]:
        """Restore CONFIRMED only after the full canonical checks pass.

        The preserved payload supplies every behavioural fact; the receipt only
        moves the block identity. The top-level and nested transaction identity
        are made coherent by the core.
        """
        _decision, record = self._decide_reorg_record(preserved, receipt=receipt)
        if record.get("state") == "CONFIRMED":
            record["_reorg_restore"] = True
        return record

    def _serialized_region(self, operation_key: str):
        """One serialized region per logical ID around guard, send and register.

        Guard checks may only run while this region is held, so a second key
        carrying the same logical ID cannot pass the lookup and broadcast its
        own transaction before the first registers its in-flight action.
        """
        return self._send_lock

    def _replay_guard(self, operation_key: str) -> dict[str, Any] | None:
        """Return the cached result a replay must honour, or None to retry."""
        existing = self._actions.get(operation_key)
        if existing is None or existing.get("state") == "FAILED":
            return None
        if existing.get("state") in core.OPERATOR_STATES:
            return dict(existing)
        if existing.get("state") in _IN_FLIGHT_STATES:
            if self._has_reorg_payload(existing):
                return self._reconcile_reorg_pending(existing)
            return self._reconcile_in_flight(existing)
        if existing.get("state") == _REORG_PENDING or self._has_reorg_payload(
            existing
        ):
            return self._reconcile_reorg_pending(existing)
        return dict(existing)

    def _logical_replay_guard(
        self,
        kind: str,
        field: str,
        value: Any,
        operation_key: str,
    ) -> dict[str, Any] | None:
        """Return the recorded action a logical-ID replay must honour.

        One state table applies to every action surface:

        - an in-flight record (PENDING/SUBMITTED/UNCERTAIN) is reconciled and
          returned with its existing hash, never re-broadcast;
        - a terminal FAILED record allows an honest retry;
        - every other recorded state (CONFIRMED, MISMATCH, operator-review
          stops) is returned verbatim, so the first final result is never lost.
        """
        for key, action in self._actions.items():
            if key == operation_key or action.get("kind") != kind:
                continue
            if str(action.get(field)) != str(value):
                continue
            state = action.get("state")
            if state == "FAILED":
                continue
            if state in core.OPERATOR_STATES:
                return dict(action)
            if state in _IN_FLIGHT_STATES:
                if self._has_reorg_payload(action):
                    return self._reconcile_reorg_pending(action)
                return self._reconcile_in_flight(action)
            if state == _REORG_PENDING or self._has_reorg_payload(action):
                return self._reconcile_reorg_pending(action)
            return dict(action)
        return None

    @staticmethod
    def _action_tx_hashes(action: dict[str, Any]) -> list[str]:
        """The full frozen identity set: active hash then every superseded one."""
        hashes: list[str] = []
        active = action.get("tx_hash")
        if active:
            hashes.append(str(active))
        for value in action.get("superseded_tx_hashes") or []:
            if value and str(value) not in hashes:
                hashes.append(str(value))
        return hashes

    def _receipt_for_action(
        self, action: dict[str, Any]
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Look up a receipt under the active hash and all superseded hashes."""
        for tx_hash in self._action_tx_hashes(action):
            receipt = self.rpc.call("eth_getTransactionReceipt", [tx_hash])
            if receipt is not None:
                return tx_hash, receipt
        return None, None

    def _finalize_with_identity(
        self, action: dict[str, Any], receipt: dict[str, Any]
    ) -> dict[str, Any]:
        """Finalize a receipt and keep tx identity coherent with what mined.

        A re-mined superseded original is the frozen intent; when its receipt
        is the one that exists it becomes the active identity and the abandoned
        replacement moves to the superseded set.
        """
        updated = dict(action)
        receipt_hash = str(receipt.get("transactionHash") or "")
        active = str(updated.get("tx_hash") or "")
        if receipt_hash and receipt_hash.lower() != active.lower():
            superseded = [
                str(value) for value in updated.get("superseded_tx_hashes") or []
            ]
            if active and active not in superseded:
                superseded.append(active)
            updated["superseded_tx_hashes"] = [
                value
                for value in superseded
                if value.lower() != receipt_hash.lower()
            ]
            updated["tx_hash"] = receipt_hash
        return self._finalize(updated, receipt)

    def _refresh_decision_inputs(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, int | None, int | None]:
        """Clause 5: re-read receipt and nonce at the send decision point."""
        try:
            _found, receipt = self._receipt_for_action(action)
        except AnvilRpcError:
            return None, None, None
        try:
            _pending, latest = self._sender_nonces(action)
        except AnvilRpcError:
            return None, None, None
        stored = action.get("nonce")
        return receipt, int(latest), (int(stored) if stored is not None else None)

    def _awaiting(
        self, current: dict[str, Any], reason: str | None = None
    ) -> dict[str, Any]:
        current["recovery"] = "AWAITING_RECONCILIATION"
        if reason is not None:
            current["reason"] = reason
        return dict(current)

    def _reconcile_in_flight(self, action: dict[str, Any]) -> dict[str, Any]:
        operation_key = action.get("operation_key")
        with self._send_lock:
            current = dict(
                self._actions.get(operation_key, action)
                if operation_key is not None
                else action
            )
            if current.get("state") not in _IN_FLIGHT_STATES:
                return current
            if self._has_reorg_payload(current):
                # A preserved reorg payload is reclaimed by reorg recovery, never
                # by the ordinary in-flight path.
                return self._reconcile_reorg_pending(current)
            tx_hash = current.get("tx_hash")
            if tx_hash:
                # Clause 7: the full identity set, active and superseded.
                try:
                    _found, receipt = self._receipt_for_action(current)
                except AnvilRpcError:
                    return self._awaiting(current)
                if receipt is not None:
                    try:
                        return self._remember(
                            self._finalize_with_identity(current, receipt)
                        )
                    except AnvilRpcError:
                        return self._awaiting(current)
                try:
                    _pending, latest = self._sender_nonces(current)
                except AnvilRpcError:
                    return self._awaiting(current)
                stored_nonce = current.get("nonce")
                if stored_nonce is None:
                    # Without a recorded nonce a replacement could consume a
                    # second nonce and double-send; keep it visible as uncertain.
                    return self._awaiting(current)
                stored_nonce = int(stored_nonce)
                if latest > stored_nonce:
                    # Clause 5: the nonce is consumed by a mined original; the
                    # core says reconcile, never retryable-FAILED.
                    try:
                        reconciled = self._reconcile_without_receipt(current)
                    except AnvilRpcError:
                        reconciled = None
                    if reconciled is not None:
                        return self._remember(reconciled)
                    # The nonce is consumed but the evidence is not visible
                    # yet: unknown outcome, never a retryable FAILED.
                    return self._remember(
                        self._awaiting(
                            current, current.get("reason") or "NO_RECEIPT"
                        )
                    )
                if self._transaction_in_flight(tx_hash):
                    return self._awaiting(current)
                # Clause 5: the send decision re-reads live receipt and nonce
                # state inside this serialized region, at the moment of the
                # decision.
                decision_receipt, decision_nonce, _decision_stored = (
                    self._refresh_decision_inputs(current)
                )
                if decision_receipt is not None:
                    try:
                        return self._remember(
                            self._finalize_with_identity(
                                current, decision_receipt
                            )
                        )
                    except AnvilRpcError:
                        return self._awaiting(current)
                if decision_nonce is None:
                    # The decision inputs could not be read: never send on stale
                    # evidence.
                    return self._awaiting(current)
                decision = core.decide_action(
                    core.ActionEvidence(
                        stored=current,
                        receipt=None,
                        latest_nonce=latest,
                        stored_nonce=stored_nonce,
                        tx_in_flight=False,
                        decision_receipt=None,
                        decision_nonce=decision_nonce,
                        decision_nonce_available=True,
                        now=time.time(),
                        replacement_after=self.replacement_after,
                    )
                )
                if decision.kind == core.RECONCILE:
                    try:
                        reconciled = self._reconcile_without_receipt(current)
                    except AnvilRpcError:
                        reconciled = None
                    if reconciled is not None:
                        return self._remember(reconciled)
                    return self._remember(
                        self._awaiting(
                            current, current.get("reason") or "NO_RECEIPT"
                        )
                    )
                if decision.kind == core.REBROADCAST:
                    # Signed but not known to be on the chain: reproduce the
                    # identical transaction, never a new hash.
                    try:
                        pending = self._rebroadcast_identical(current)
                    except AnvilRpcError as exc:
                        return self._reconcile_send_failure(current, exc)
                    return self._remember(self._await_and_finalize(pending))
                if decision.kind == core.REPLACE:
                    # The documented replacement path: the original is neither
                    # mined nor in flight, so a superseding hash is recorded.
                    pending = self._replace_locked(current)
                    if pending.get("state") in ("PENDING", "SUBMITTED"):
                        return self._remember(self._await_and_finalize(pending))
                    return self._remember(pending)
                return self._awaiting(current)
            # Clause 8: every persisted record has a recovery path. A hashless
            # record cannot have been broadcast (submission evidence is written
            # before broadcast), so reconcile any on-chain effect by event or
            # identity reconstruction, and otherwise make the intent retryable
            # instead of leaving it permanently stuck.
            try:
                reconciled = self._reconcile_without_receipt(current)
            except AnvilRpcError:
                return self._remember(self._awaiting(current))
            if reconciled is not None:
                return self._remember(reconciled)
            decision = core.decide_action(
                core.ActionEvidence(
                    stored=current,
                    receipt=None,
                    now=time.time(),
                    replacement_after=self.replacement_after,
                )
            )
            if decision.kind == core.REPLACE_FRESH_NONCE:
                pending = self._replace_locked(current, fresh_nonce=True)
                if pending.get("state") in ("PENDING", "SUBMITTED"):
                    return self._remember(self._await_and_finalize(pending))
                return self._remember(pending)
            current.update(
                {"state": "FAILED", "reason": "NO_SUBMISSION_EVIDENCE"}
            )
            current.pop("recovery", None)
            return self._remember(current)

    def _remember(self, result: dict[str, Any]) -> dict[str, Any]:
        """The sole write funnel; the decision core owns the write-once table.

        CONFIRMED is immutable outside the reorg/re-mine exception table. The
        core also protects preserved reorg payloads and operator stops from
        delayed timeouts, and keeps one coherent transaction identity.
        """
        with self._state_lock:
            incoming = dict(result)
            existing = self._stored_confirmation(incoming)
            if existing is None:
                existing = self._actions.get(incoming.get("operation_key"))
            decision = core.decide_action(
                core.ActionEvidence(
                    existing=existing,
                    incoming=incoming,
                    now=time.time(),
                )
            )
            if decision.is_noop and existing is not None:
                return dict(existing)
            record = dict(decision.mutation or {})
            record.pop("_reorg_restore", None)
            record.pop("_reorg_restore_origin", None)
            key = (
                existing.get("operation_key")
                if existing is not None
                else record.get("operation_key")
            )
            self._actions[key] = record
            self._persist()
            return dict(record)

    @staticmethod
    def _has_reorg_payload(record: dict[str, Any]) -> bool:
        """Whether a record carries a preserved reorg payload to recover."""
        return bool(
            record.get("invalidated_block_hash")
            or record.get("reorg_receipt")
            or record.get("reorg_pending_since")
        )

    def _stored_confirmation(
        self, result: dict[str, Any]
    ) -> dict[str, Any] | None:
        existing = self._actions.get(result.get("operation_key"))
        if existing is not None and existing.get("state") == "CONFIRMED":
            return existing
        kind = result.get("kind")
        field = _LOGICAL_ID_FIELDS.get(kind)
        if field is None:
            return None
        value = str(result.get(field))
        for action in self._actions.values():
            if action.get("kind") != kind or action.get("state") != "CONFIRMED":
                continue
            if str(action.get(field)) == value:
                return action
        return None

    def _persist(self) -> None:
        if self.state_path is None:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(
                {"actions": self._actions, "claims": self._claims},
                sort_keys=True,
            ),
            encoding="utf-8",
        )

    def _load_state(self) -> None:
        if self.state_path is None or not self.state_path.exists():
            return
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self._actions = payload.get("actions", {})
        self._claims = {key: int(value) for key, value in payload.get("claims", {}).items()}


def deploy_vault(
    rpc_url: str,
    *,
    depositor: str,
    payee: str,
    settler_key: str,
    depositor_key: str,
    deployer_key: str,
    abi: list | None = None,
    bytecode: str | None = None,
    project_root: Path | str | None = None,
    state_path: Path | str | None = None,
    confirmations: int = CONFIRMATION_DEPTH,
    receipt_timeout: float = DEFAULT_RECEIPT_TIMEOUT,
    confirmation_timeout: float = DEFAULT_CONFIRMATION_TIMEOUT,
    replacement_after: float = DEFAULT_REPLACEMENT_AFTER,
    reorg_recovery_horizon: float = DEFAULT_REORG_RECOVERY_HORIZON,
) -> AnvilChainPort:
    if abi is None or bytecode is None:
        abi, bytecode = load_vault_artifact(project_root)
    settler = Account.from_key(settler_key).address
    encoded = abi_encode(["address", "address", "address"], [depositor, payee, settler]).hex()
    data = bytecode + encoded

    rpc = JsonRpc(rpc_url)
    account = Account.from_key(deployer_key)
    chain_id = _hex_value(rpc.call("eth_chainId"))
    nonce = _hex_value(
        rpc.call("eth_getTransactionCount", [account.address, "pending"])
    )
    gas_price = _hex_value(rpc.call("eth_gasPrice"))
    signed = Account.sign_transaction(
        {
            "nonce": nonce,
            "gasPrice": gas_price,
            "gas": 4_000_000,
            "value": 0,
            "data": data,
            "chainId": chain_id,
        },
        deployer_key,
    )
    raw = getattr(signed, "raw_transaction", None)
    if raw is None:
        raw = signed.rawTransaction
    tx_hash = rpc.call("eth_sendRawTransaction", ["0x" + raw.hex()])

    deadline = time.time() + 15
    receipt = None
    while time.time() < deadline:
        receipt = rpc.call("eth_getTransactionReceipt", [tx_hash])
        if receipt is not None:
            break
        time.sleep(0.05)
    if receipt is None or _hex_value(receipt["status"]) != 1:
        raise AnvilRpcError("vault deployment did not confirm")
    return AnvilChainPort(
        rpc_url=rpc_url,
        vault=receipt["contractAddress"],
        depositor_key=depositor_key,
        settler_key=settler_key,
        payee=payee,
        abi=abi,
        state_path=state_path,
        confirmations=confirmations,
        receipt_timeout=receipt_timeout,
        confirmation_timeout=confirmation_timeout,
        replacement_after=replacement_after,
        reorg_recovery_horizon=reorg_recovery_horizon,
    )
