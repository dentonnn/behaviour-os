"""Recovery-decision input matrix (repair-06 r4).

One parametrized cell per combination of:

  receipt state : PRESENT_1 | PRESENT_0 | ABSENT | HIDDEN
  tx identity   : ACTIVE | SUPERSEDED | NO_HASH
  nonce state   : FREE | CONSUMED_BY_ORIGINAL | CONSUMED_BY_OTHER
  identity      : ALL | VAULT_UNAVAILABLE | LIVE_CHANGED

for each action surface (SETTLE, CLAIM, REWARD). The full 4x3x3x3 cross product
is generated; cells that cannot occur are skipped with the written reason in
``_skip_reason``. The chain is a deterministic scenario RPC so every reachable
decision input is exercised without depending on timing.

Clauses implemented here (repair-06 r4):
  5. the decision window re-reads live receipt and nonce at the decision point;
  6. identity is positive: an unavailable vault chainId() is a typed stop;
  7. receipt lookup covers the active and every superseded hash;
  8. hashless records reconcile from events or become retryable, never stuck.
"""

from __future__ import annotations

import itertools

import pytest
from eth_abi import encode as abi_encode
from eth_utils import keccak

from behaviour_os.anvil_chain import (
    _CLAIM_WITHDRAWN_TOPIC,
    _OUTCOME_CODES,
    _REWARD_ALLOCATED_TOPIC,
    _ROUND_SETTLED_TOPIC,
    _ROUND_TYPE,
    ANVIL_ACCOUNTS,
    VAULT_ABI,
    AnvilChainPort,
    AnvilRpcError,
)

VAULT = "0x00000000000000000000000000000000000000aa"
CHAIN_ID = 31337
LIVE_CHANGED_ID = 31338
BLOCK_NUMBER = 0x40
BLOCK_HASH = "0x" + "b1" * 32

EVENT_TX = "0x" + "e1" * 32
REVERT_TX = "0x" + "d1" * 32
ABSENT_TX = "0x" + "a1" * 32
ACTIVE_ABSENT_TX = "0x" + "a2" * 32

SURFACES = ("SETTLE", "CLAIM", "REWARD")
RECEIPTS = ("PRESENT_1", "PRESENT_0", "ABSENT", "HIDDEN")
TXIDS = ("ACTIVE", "SUPERSEDED", "NO_HASH")
NONCES = ("FREE", "CONSUMED_BY_ORIGINAL", "CONSUMED_BY_OTHER")
IDENTITIES = ("ALL", "VAULT_UNAVAILABLE", "LIVE_CHANGED")
ALL_CELLS = list(itertools.product(SURFACES, RECEIPTS, TXIDS, NONCES, IDENTITIES))

_SELECTORS = {
    "chainId": "0x" + keccak(text="chainId()")[:4].hex(),
    "depositor": "0x" + keccak(text="depositor()")[:4].hex(),
    "payee": "0x" + keccak(text="payee()")[:4].hex(),
    "settler": "0x" + keccak(text="settler()")[:4].hex(),
    "getRound": "0x" + keccak(text="getRound(uint256)")[:4].hex(),
    "rewardAllocated": "0x" + keccak(text="rewardAllocated(uint256)")[:4].hex(),
    "unallocatedPot": "0x" + keccak(text="unallocatedPot()")[:4].hex(),
    "claimable": "0x" + keccak(text="claimable(address)")[:4].hex(),
}


def _skip_reason(
    surface: str, receipt: str, txid: str, nonce: str, identity: str
) -> str | None:
    """Return a clause-derived impossibility, never a description of the code.

    Reachability is derived from clauses 1-8 plus the write-once storage
    dependency. A cell is skipped only when the clauses make that input
    impossible to persist or observe; every other combination is tested.
    """
    if txid == "NO_HASH":
        if surface == "CLAIM":
            if receipt != "ABSENT":
                return (
                    "clause 8: claims have no event-based entitlement "
                    "reconstruction, so a hashless claim cannot have a receipt"
                )
            if nonce != "FREE":
                return (
                    "clause 8: a hashless claim persisted no signed submission "
                    "evidence, so this intent cannot have consumed a sender nonce"
                )
            return None
        if receipt in ("PRESENT_1", "HIDDEN"):
            if nonce != "CONSUMED_BY_ORIGINAL":
                return (
                    "clauses 3/4: a mined receipt necessarily consumed the "
                    "sender nonce; FREE contradicts the receipt"
                )
            # Reachable clause-8 cells: an event-fetch outage leaves a hashless
            # record although the settlement/reward transaction actually mined.
            return None
        if receipt == "PRESENT_0":
            return (
                "clause 8: a reverted transaction emitted no event, so a "
                "hashless record has no evidence to reconcile"
            )
        if nonce != "FREE":
            return (
                "clause 8: a hashless record persisted no signed submission "
                "evidence, so this intent cannot have consumed a sender nonce"
            )
        return None
    if receipt in ("PRESENT_1", "PRESENT_0"):
        if nonce != "CONSUMED_BY_ORIGINAL":
            return (
                "clauses 3/4: a mined receipt necessarily consumed the sender "
                "nonce; FREE or CONSUMED_BY_OTHER contradicts the receipt"
            )
        return None
    if receipt == "HIDDEN":
        if nonce != "CONSUMED_BY_ORIGINAL":
            return (
                "clauses 3/4: a hidden-then-returned receipt means the "
                "transaction was mined, so its nonce is consumed by the original"
            )
        return None
    # ABSENT: every nonce/identity combination is observable. The clauses
    # decide the typed outcome; only the two contradictions above are skipped.
    return None


class ScenarioRpc:
    """Deterministic recovery-decision inputs for one matrix cell."""

    def __init__(self, port, surface, receipt, txid, nonce, identity) -> None:
        self.port = port
        self.surface = surface
        self.receipt = receipt
        self.txid = txid
        self.nonce = nonce
        self.identity = identity
        self.hidden = receipt == "HIDDEN"
        self.broadcasts = 0
        self.receipts: dict[str, dict] = {}
        self.logs: list[dict] = []

        self.effect_exists = (
            receipt in ("PRESENT_1", "HIDDEN")
            or (
                receipt == "ABSENT"
                and (nonce == "CONSUMED_BY_ORIGINAL" or txid == "NO_HASH")
            )
        )
        if surface == "CLAIM":
            # Claims have no event-based entitlement reconstruction.
            self.effect_exists = receipt in ("PRESENT_1", "HIDDEN")

        self.stored_nonce = 10 if nonce != "FREE" or txid == "NO_HASH" else 10
        self.latest_nonce = (
            self.stored_nonce + 1 if nonce != "FREE" else self.stored_nonce
        )

        self.event_log = self._make_event_log() if self.effect_exists else None
        if self.event_log is not None:
            self.logs.append(self.event_log)

        if receipt == "PRESENT_1":
            chosen = EVENT_TX
            self.receipts[EVENT_TX] = self._receipt(EVENT_TX, "0x1", self.logs)
        elif receipt == "PRESENT_0":
            chosen = REVERT_TX
            self.receipts[REVERT_TX] = self._receipt(REVERT_TX, "0x0", [])
        elif receipt == "HIDDEN":
            chosen = EVENT_TX
            self.receipts[EVENT_TX] = self._receipt(EVENT_TX, "0x1", self.logs)
        else:
            chosen = ABSENT_TX

        if self.effect_exists and EVENT_TX not in self.receipts:
            self.receipts[EVENT_TX] = self._receipt(EVENT_TX, "0x1", self.logs)

        self.chosen_hash = chosen

    def _make_event_log(self) -> dict:
        if self.surface == "SETTLE":
            topics = [
                _ROUND_SETTLED_TOPIC,
                "0x" + int(1).to_bytes(32, "big").hex(),
            ]
            data = abi_encode(
                ["uint8", "uint256", "uint256"],
                [_OUTCOME_CODES["HIT"], 100, CHAIN_ID],
            )
        elif self.surface == "REWARD":
            topics = [
                _REWARD_ALLOCATED_TOPIC,
                "0x" + int(1).to_bytes(32, "big").hex(),
            ]
            data = abi_encode(["uint256", "uint256", "uint256"], [100, 0, CHAIN_ID])
        else:
            topics = [
                _CLAIM_WITHDRAWN_TOPIC,
                "0x" + int(0).to_bytes(32, "big").hex(),
                "0x" + int(self.port._payee, 16).to_bytes(32, "big").hex(),
            ]
            data = abi_encode(["uint256"], [100])
        return {
            "address": self.port.vault,
            "transactionHash": EVENT_TX,
            "blockNumber": hex(BLOCK_NUMBER),
            "blockHash": BLOCK_HASH,
            "topics": topics,
            "data": "0x" + data.hex(),
        }

    @staticmethod
    def _receipt(tx_hash: str, status: str, logs: list[dict]) -> dict:
        return {
            "transactionHash": tx_hash,
            "blockNumber": hex(BLOCK_NUMBER),
            "blockHash": BLOCK_HASH,
            "status": status,
            "from": ANVIL_ACCOUNTS[1][0],
            "to": VAULT,
            "logs": logs,
        }

    def action_record(self) -> dict:
        record: dict = {
            "kind": self.surface,
            "operation_key": (
                f"matrix-{self.surface}-{self.receipt}-{self.txid}-"
                f"{self.nonce}-{self.identity}"
            ),
            "chain_id": str(CHAIN_ID),
            "state": "UNCERTAIN",
            "reason": "NO_RECEIPT",
            "submitted_at": 0.0,
            "nonce": self.stored_nonce,
            "gas_price": 1,
            "gas": 250_000,
        }
        if self.surface == "SETTLE":
            record.update({"round_nonce": 1, "outcome": "HIT"})
        elif self.surface == "CLAIM":
            record.update({"claim_id": "claim:1:refund", "payee": self.port._payee})
            record["amount_wei"] = "100"
        else:
            record.update({"reward_id": 1, "amount_wei": "100"})
        record["data"] = self.port._action_data(record)

        if self.txid == "ACTIVE":
            record["tx_hash"] = self.chosen_hash
        elif self.txid == "SUPERSEDED":
            record["tx_hash"] = ACTIVE_ABSENT_TX
            record["superseded_tx_hashes"] = [self.chosen_hash]
        # NO_HASH deliberately records no tx_hash.

        if (
            self.txid != "NO_HASH"
            and self.receipt == "ABSENT"
            and self.nonce == "FREE"
        ):
            # Signed but not mined and not reported in flight: the intent is
            # still recoverable and must be advanced, not failed.
            record["resubmit_ready"] = True
        return record

    def call(self, method: str, params=None):
        params = params or []
        if method == "eth_chainId":
            return hex(
                LIVE_CHANGED_ID if self.identity == "LIVE_CHANGED" else CHAIN_ID
            )
        if method == "eth_blockNumber":
            return hex(BLOCK_NUMBER + 10)
        if method == "eth_getTransactionCount":
            return hex(self.latest_nonce)
        if method == "eth_getTransactionByHash":
            return None
        if method == "eth_gasPrice":
            return "0x1"
        if method == "eth_getCode":
            return "0x6000"
        if method == "eth_getBlockByNumber":
            return {
                "hash": BLOCK_HASH,
                "number": hex(BLOCK_NUMBER),
                "timestamp": "0x1",
            }
        if method == "eth_getTransactionReceipt":
            if self.hidden:
                return None
            return self.receipts.get(params[0])
        if method == "eth_getLogs":
            return [] if self.hidden else list(self.logs)
        if method == "eth_sendRawTransaction":
            self.broadcasts += 1
            raw = bytes.fromhex(str(params[0])[2:])
            return "0x" + keccak(raw).hex()
        if method == "eth_call":
            return self._eth_call(params[0]["data"])
        raise AnvilRpcError(f"scenario does not implement {method}")

    def _eth_call(self, data: str) -> str:
        selector = data[:10]
        if selector == _SELECTORS["chainId"]:
            if self.identity == "VAULT_UNAVAILABLE":
                raise AnvilRpcError("simulated vault chainId() RPC failure")
            return "0x" + abi_encode(["uint256"], [CHAIN_ID]).hex()
        if selector == _SELECTORS["depositor"]:
            return "0x" + abi_encode(["address"], [self.port._depositor]).hex()
        if selector == _SELECTORS["payee"]:
            return "0x" + abi_encode(["address"], [self.port._payee]).hex()
        if selector == _SELECTORS["settler"]:
            return "0x" + abi_encode(["address"], [self.port._settler]).hex()
        if selector == _SELECTORS["getRound"]:
            settled = bool(self.effect_exists and self.surface == "SETTLE")
            outcome = _OUTCOME_CODES["HIT"] if settled else 0
            principal = 100
            round_view = (
                1,
                principal,
                0 if settled else principal,
                self.port._payee,
                outcome,
                settled,
                True,
            )
            return "0x" + abi_encode([_ROUND_TYPE], [round_view]).hex()
        if selector == _SELECTORS["rewardAllocated"]:
            allocated = bool(self.effect_exists and self.surface == "REWARD")
            return "0x" + abi_encode(["bool"], [allocated]).hex()
        if selector == _SELECTORS["unallocatedPot"]:
            return "0x" + abi_encode(["uint256"], [0]).hex()
        if selector == _SELECTORS["claimable"]:
            return "0x" + abi_encode(["uint256"], [0]).hex()
        raise AnvilRpcError(f"scenario does not implement eth_call {selector}")


def _make_port() -> AnvilChainPort:
    return AnvilChainPort(
        rpc_url="http://matrix.invalid",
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
    )


@pytest.mark.parametrize("surface,receipt,txid,nonce,identity", ALL_CELLS)
def test_recovery_input_matrix_cell(surface, receipt, txid, nonce, identity):
    reason = _skip_reason(surface, receipt, txid, nonce, identity)
    if reason is not None:
        pytest.skip(reason)

    port = _make_port()
    scenario = ScenarioRpc(port, surface, receipt, txid, nonce, identity)
    port.rpc = scenario
    record = scenario.action_record()
    port._remember(record)
    operation_key = record["operation_key"]

    def assert_finalized(result):
        if identity == "VAULT_UNAVAILABLE":
            assert result["state"] == "UNCERTAIN", result
            assert result["reason"] == "IDENTITY_UNAVAILABLE"
        elif identity == "LIVE_CHANGED":
            assert result["state"] == "MISMATCH", result
            assert result["reason"] == "WRONG_CHAIN_ID"
        else:
            assert result["state"] == "CONFIRMED", result

    if receipt == "HIDDEN":
        first = port.action_status(operation_key)
        assert first["state"] in ("UNCERTAIN", "PENDING", "MISMATCH"), first
        assert first["state"] != "FAILED", first
        assert first.get("recovery") in (None, "AWAITING_RECONCILIATION")
        scenario.hidden = False
        recovered = port.action_status(operation_key)
        assert_finalized(recovered)
        return

    if txid == "NO_HASH":
        recovered = port.action_status(operation_key)
        if surface == "CLAIM":
            assert recovered["state"] == "FAILED", recovered
            assert recovered["reason"] == "NO_SUBMISSION_EVIDENCE"
        else:
            assert_finalized(recovered)
        return

    recovered = port.action_status(operation_key)

    if receipt == "PRESENT_1":
        assert_finalized(recovered)
        return

    if receipt == "PRESENT_0":
        assert recovered["state"] == "FAILED", recovered
        expected = "TRANSFER_REVERTED" if surface == "CLAIM" else "REVERTED"
        assert recovered["reason"] == expected
        return

    # ABSENT
    if nonce == "CONSUMED_BY_ORIGINAL":
        if surface == "CLAIM":
            assert recovered["state"] == "UNCERTAIN", recovered
            assert recovered["state"] != "FAILED"
        else:
            assert_finalized(recovered)
        return

    if nonce == "FREE":
        if identity == "ALL":
            assert scenario.broadcasts == 1, "the in-flight intent was not re-sent"
            assert recovered["state"] in ("PENDING", "UNCERTAIN"), recovered
            assert recovered["state"] != "FAILED"
        else:
            # Clause 6 extended to sends: identity is verified positively
            # before any replacement/rebroadcast, and failure is a typed stop.
            assert scenario.broadcasts == 0, (
                "a recovery send broadcast after identity verification failed"
            )
            assert recovered["chain_id"] == str(CHAIN_ID)
            if identity == "VAULT_UNAVAILABLE":
                assert recovered["state"] == "UNCERTAIN", recovered
                assert recovered["reason"] == "IDENTITY_UNAVAILABLE", recovered
            else:
                assert recovered["state"] == "MISMATCH", recovered
                assert recovered["reason"] == "WRONG_CHAIN_ID", recovered
        return

    # nonce consumed by another transaction, no evidence for this intent
    assert recovered["state"] == "UNCERTAIN", recovered
    assert recovered["state"] != "FAILED"
    assert recovered.get("recovery") == "AWAITING_RECONCILIATION"
    assert scenario.broadcasts == 0
