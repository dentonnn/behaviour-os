from __future__ import annotations

from typing import Any

from behaviour_os.anvil_chain import ANVIL_ACCOUNTS, VAULT_ABI, AnvilChainPort

VAULT = "0x00000000000000000000000000000000000000aa"
CHAIN_ID = 31337
BLOCK_HASH = "0x" + "b1" * 32
NEW_BLOCK_HASH = "0x" + "b2" * 32
OLD_BLOCK_HASH = "0x" + "b0" * 32
ORIGINAL_TX = "0x" + "01" * 32
REPLACEMENT_TX = "0x" + "02" * 32


def static_port() -> AnvilChainPort:
    """A deterministic port whose RPC is replaced per test; never dials out."""
    return AnvilChainPort(
        rpc_url="http://refactor.invalid",
        vault=VAULT,
        depositor_key=ANVIL_ACCOUNTS[0][1],
        settler_key=ANVIL_ACCOUNTS[1][1],
        claimer_key=ANVIL_ACCOUNTS[2][1],
        payee=ANVIL_ACCOUNTS[0][0],
        abi=VAULT_ABI,
        confirmations=1,
        receipt_timeout=0.01,
        confirmation_timeout=0.01,
        replacement_after=0.0,
        reorg_recovery_horizon=30.0,
    )


def receipt_summary(
    tx_hash: str = ORIGINAL_TX,
    *,
    status: str = "0x1",
    block_number: int = 0x40,
    block_hash: str = BLOCK_HASH,
) -> dict[str, Any]:
    return {
        "transactionHash": tx_hash,
        "blockNumber": hex(block_number),
        "blockHash": block_hash,
        "status": status,
        "from": ANVIL_ACCOUNTS[1][0],
        "to": VAULT,
    }


def confirmed_settle_record(
    *,
    operation_key: str = "core-settle-1",
    tx_hash: str = ORIGINAL_TX,
    block_number: int = 0x40,
    block_hash: str = BLOCK_HASH,
    pot_wei: str = "100",
    superseded: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "kind": "SETTLE",
        "operation_key": operation_key,
        "round_nonce": 1,
        "outcome": "MISS",
        "state": "CONFIRMED",
        "reason": None,
        "chain_id": str(CHAIN_ID),
        "tx_hash": tx_hash,
        "superseded_tx_hashes": list(superseded or []),
        "nonce": 3,
        "gas_price": 1,
        "gas": 250_000,
        "data": "0x",
        "block_number": block_number,
        "block_hash": block_hash,
        "confirmations": 1,
        "receipt": receipt_summary(
            tx_hash, block_number=block_number, block_hash=block_hash
        ),
        "pot_wei": pot_wei,
        "confirmed_at": "2030-01-02T00:00:00+00:00",
    }


def reorg_pending_record(
    *,
    operation_key: str = "core-settle-1",
    tx_hash: str = ORIGINAL_TX,
    block_number: int = 0x40,
    block_hash: str = BLOCK_HASH,
    pot_wei: str = "100",
    pending_since: float = 0.0,
) -> dict[str, Any]:
    record = confirmed_settle_record(
        operation_key=operation_key,
        tx_hash=tx_hash,
        block_number=block_number,
        block_hash=block_hash,
        pot_wei=pot_wei,
    )
    record.update(
        {
            "state": "REORG_PENDING",
            "reason": "REORG_PENDING",
            "reorg_pending_since": pending_since,
            "invalidated_block_hash": block_hash,
            "invalidated_block_number": block_number,
        }
    )
    return record


class StaticRecoveryRpc:
    """Deterministic evidence for restore-path tests; never dials out."""

    def __init__(
        self,
        *,
        canonical_hash: str = NEW_BLOCK_HASH,
        chain_id: int = CHAIN_ID,
        latest_block: int = 100,
        logs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.canonical_hash = canonical_hash
        self.chain_id = chain_id
        self.latest_block = latest_block
        self.logs = logs or []

    def call(self, method: str, params=None):
        params = params or []
        if method == "eth_chainId":
            return hex(self.chain_id)
        if method == "eth_blockNumber":
            return hex(self.latest_block)
        if method == "eth_getTransactionCount":
            return "0x5"
        if method == "eth_getTransactionByHash":
            return None
        if method == "eth_getBalance":
            return "0x0"
        if method == "eth_gasPrice":
            return "0x1"
        if method == "eth_getCode":
            return "0x6000"
        if method == "eth_getBlockByNumber":
            return {
                "hash": self.canonical_hash,
                "number": params[0] if params else "0x0",
                "timestamp": "0x1",
            }
        if method == "eth_getTransactionReceipt":
            return None
        if method == "eth_getLogs":
            return list(self.logs)
        if method == "eth_sendRawTransaction":
            return "0x" + "11" * 32
        if method == "eth_call":
            selector = str(params[0].get("data", ""))[:10]
            from eth_abi import encode as abi_encode
            from eth_utils import keccak

            chain_id_selector = "0x" + keccak(text="chainId()")[:4].hex()
            depositor_selector = "0x" + keccak(text="depositor()")[:4].hex()
            payee_selector = "0x" + keccak(text="payee()")[:4].hex()
            settler_selector = "0x" + keccak(text="settler()")[:4].hex()
            if selector == chain_id_selector:
                return "0x" + abi_encode(["uint256"], [self.chain_id]).hex()
            if selector in (depositor_selector, payee_selector, settler_selector):
                return "0x" + abi_encode(
                    ["address"], [ANVIL_ACCOUNTS[0][0]]
                ).hex()
            return "0x" + abi_encode(["uint256"], [0]).hex()
        raise AssertionError(f"unexpected rpc method {method}")

