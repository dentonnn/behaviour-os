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
