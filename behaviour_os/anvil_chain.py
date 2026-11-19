from __future__ import annotations

import functools
import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode
from eth_account import Account
from eth_utils import keccak, to_checksum_address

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
_IN_FLIGHT_STATES = ("PENDING", "UNCERTAIN", "SUBMITTED")
_LOGICAL_ID_FIELDS = {
    "SETTLE": "round_nonce",
    "CLAIM": "claim_id",
    "REWARD": "reward_id",
}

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
    ) -> None:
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
        self._send_lock = threading.Lock()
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
        if log is not None:
            tx_hash = log["transactionHash"]
            block = self.rpc.call("eth_getBlockByNumber", [log["blockNumber"], False])
            if block is not None:
                at = datetime.fromtimestamp(int(block["timestamp"], 16), tz=UTC).isoformat()
        return {
            "state": "CONFIRMED",
            "round_nonce": round_nonce,
            "amount_wei": str(round_view["principal"]),
            "tx_hash": tx_hash,
            "at": at,
        }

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
            round_view = self._get_round(round_nonce)
            if not round_view["exists"]:
                result.update({"state": "FAILED", "reason": "UNKNOWN_ROUND"})
                return self._remember(result)
            if round_view["settled"]:
                result.update({"state": "FAILED", "reason": "ALREADY_SETTLED"})
                return self._remember(result)
            if round_view["openPrincipal"] == 0:
                result.update({"state": "FAILED", "reason": "NO_OPEN_PRINCIPAL"})
                return self._remember(result)

            data = _call_data(
                "settle", ("uint256", "uint8"), (round_nonce, _OUTCOME_CODES[outcome])
            )
            try:
                tx_hash = self._send(
                    self._settler_key, self.vault, 0, data, gas=250_000
                )
            except AnvilRpcError as exc:
                result.update(
                    {"state": "FAILED", "reason": "REVERTED", "detail": str(exc)}
                )
                return self._remember(result)

            result["tx_hash"] = tx_hash
            result["state"] = "PENDING"
            self._remember(result)
        receipt = self._wait_receipt(tx_hash)
        if receipt is None:
            result.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return self._remember(result)
        return self._remember(self._settle_receipt(result, receipt))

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
            available = int(self._view("claimable", (self._payee,)))
            if amount == 0 or available < amount:
                result.update({"state": "FAILED", "reason": "NO_OUTSTANDING_CLAIM"})
                return self._remember(result)

            data = _call_data("claim", ("uint256",), (amount,))
            try:
                tx_hash = self._send(
                    self._claimer_key, self.vault, 0, data, gas=250_000
                )
            except AnvilRpcError as exc:
                result.update(
                    {
                        "state": "FAILED",
                        "reason": "TRANSFER_REVERTED",
                        "detail": str(exc),
                    }
                )
                return self._remember(result)

            result["tx_hash"] = tx_hash
            result["amount_wei"] = str(amount)
            result["state"] = "PENDING"
            self._remember(result)
        receipt = self._wait_receipt(tx_hash)
        if receipt is None:
            result.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return self._remember(result)
        return self._remember(self._claim_receipt(result, receipt))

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
            if self._view("rewardAllocated", (reward_id,)):
                result.update(
                    {"state": "FAILED", "reason": "REWARD_ALREADY_ALLOCATED"}
                )
                return self._remember(result)
            if amount_wei > int(self._view("unallocatedPot")):
                result.update({"state": "FAILED", "reason": "REWARD_EXCEEDS_POT"})
                return self._remember(result)

            data = _call_data(
                "allocateReward", ("uint256", "uint256"), (reward_id, amount_wei)
            )
            try:
                tx_hash = self._send(
                    self._settler_key, self.vault, 0, data, gas=250_000
                )
            except AnvilRpcError as exc:
                result.update(
                    {"state": "FAILED", "reason": "REVERTED", "detail": str(exc)}
                )
                return self._remember(result)

            result["tx_hash"] = tx_hash
            result["state"] = "PENDING"
            self._remember(result)
        receipt = self._wait_receipt(tx_hash)
        if receipt is None:
            result.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
            return self._remember(result)
        return self._remember(self._reward_receipt(result, receipt))

    def action_status(self, operation_key: str) -> dict[str, Any]:
        action = self._actions.get(operation_key)
        if action is None:
            return {"state": "MISSING", "operation_key": operation_key}
        if action.get("state") in _IN_FLIGHT_STATES:
            return self._reconcile_in_flight(action)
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

    def _identity_mismatch(self) -> str | None:
        try:
            if _hex_value(self.rpc.call("eth_chainId")) != ANVIL_CHAIN_ID:
                return "WRONG_CHAIN_ID"
            code = self.rpc.call("eth_getCode", [self.vault, "latest"])
            if code in (None, "0x", "0x0"):
                return "VAULT_IDENTITY_MISMATCH"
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

    def _send(
        self,
        private_key: str,
        to: str,
        value: int,
        data: str,
        gas: int = 500_000,
    ) -> str:
        account = Account.from_key(private_key)
        chain_id = _hex_value(self.rpc.call("eth_chainId"))
        nonce = _hex_value(
            self.rpc.call("eth_getTransactionCount", [account.address, "pending"])
        )
        gas_price = _hex_value(self.rpc.call("eth_gasPrice"))
        transaction = {
            "nonce": nonce,
            "gasPrice": gas_price,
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
        return self.rpc.call("eth_sendRawTransaction", ["0x" + raw.hex()])

    def _wait_receipt(self, tx_hash: str, timeout: float = 10.0) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            receipt = self.rpc.call("eth_getTransactionReceipt", [tx_hash])
            if receipt is not None:
                return receipt
            time.sleep(0.02)
        return None

    def _block_time(self, block_number: str) -> str | None:
        block = self.rpc.call("eth_getBlockByNumber", [block_number, False])
        if block is None:
            return None
        return datetime.fromtimestamp(int(block["timestamp"], 16), tz=UTC).isoformat()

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
        if existing.get("state") in _IN_FLIGHT_STATES:
            return self._reconcile_in_flight(existing)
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
            if state in _IN_FLIGHT_STATES:
                return self._reconcile_in_flight(action)
            return dict(action)
        return None

    def _reconcile_in_flight(self, action: dict[str, Any]) -> dict[str, Any]:
        tx_hash = action.get("tx_hash")
        if not tx_hash:
            return dict(action)
        receipt = self.rpc.call("eth_getTransactionReceipt", [tx_hash])
        if receipt is None:
            return dict(action)
        updated = dict(action)
        if updated.get("kind") == "SETTLE":
            updated = self._settle_receipt(updated, receipt)
        elif updated.get("kind") == "CLAIM":
            updated = self._claim_receipt(updated, receipt)
        elif updated.get("kind") == "REWARD":
            updated = self._reward_receipt(updated, receipt)
        elif _hex_value(receipt["status"]) != 1:
            updated.update({"state": "FAILED", "reason": "REVERTED"})
        else:
            updated["state"] = "CONFIRMED"
            updated.pop("reason", None)
            updated["confirmed_at"] = self._block_time(receipt["blockNumber"])
        return self._remember(updated)

    def _settle_receipt(
        self, result: dict[str, Any], receipt: dict[str, Any]
    ) -> dict[str, Any]:
        if _hex_value(receipt["status"]) != 1:
            result.update({"state": "FAILED", "reason": "REVERTED"})
            return result
        result["state"] = "CONFIRMED"
        result.pop("reason", None)
        result["confirmed_at"] = self._block_time(receipt["blockNumber"])
        if result["outcome"] in ("HIT", "VOID"):
            claim_id = f"claim:{result['round_nonce']}:refund"
            amount = self._get_round(result["round_nonce"])["principal"]
            self._claims[claim_id] = amount
            result["claim_id"] = claim_id
            result["claim_amount_wei"] = str(amount)
        else:
            result["pot_wei"] = str(self.pot_wei())
        return result

    def _reward_receipt(
        self, result: dict[str, Any], receipt: dict[str, Any]
    ) -> dict[str, Any]:
        if _hex_value(receipt["status"]) != 1:
            result.update({"state": "FAILED", "reason": "REVERTED"})
            return result
        result["state"] = "CONFIRMED"
        result.pop("reason", None)
        result["confirmed_at"] = self._block_time(receipt["blockNumber"])
        amount = int(result["amount_wei"])
        claim_id = f"claim:reward:{result['reward_id']}:{amount}"
        self._claims[claim_id] = amount
        result["claim_id"] = claim_id
        result["claim_amount_wei"] = str(amount)
        result["pot_wei"] = str(self._view("unallocatedPot"))
        return result

    def _claim_receipt(
        self, result: dict[str, Any], receipt: dict[str, Any]
    ) -> dict[str, Any]:
        if _hex_value(receipt["status"]) != 1:
            result.update({"state": "FAILED", "reason": "TRANSFER_REVERTED"})
            return result
        result["state"] = "CONFIRMED"
        result.pop("reason", None)
        result["confirmed_at"] = self._block_time(receipt["blockNumber"])
        return result

    def _remember(self, result: dict[str, Any]) -> dict[str, Any]:
        """Store an action unless it would rewrite an already-confirmed result.

        CONFIRMED is write-once. Every writer of action state funnels through
        here, so a late finalization, a stale receipt timeout, a reconciliation
        or a recovery sweep touching a confirmed action returns the stored
        confirmation verbatim instead of resampling or downgrading it. In-flight
        actions still finalize normally; only confirmed results are frozen.
        """
        with self._state_lock:
            existing = self._stored_confirmation(result)
            if existing is not None:
                return dict(existing)
            self._actions[result["operation_key"]] = dict(result)
            self._persist()
            return dict(result)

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
    )
