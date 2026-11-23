"""REFACTOR-06 finding 1: a re-mine must pass the full canonical confirmation
checks before it is CONFIRMED.

The r6 restore path rebuilt CONFIRMED from the preserved payload without
re-checking confirmation depth, identity or block canonicality, so insufficient
depth, an unavailable/wrong identity and non-canonical receipts all became
CONFIRMED. The decision core confirms ONLY on full canonical evidence, and every
restore path calls it.
"""

from __future__ import annotations

import itertools

import pytest

from behaviour_os import recovery_core as core
from tests.anvil_support import rpc_call
from tests.repair_06_r6_support import ReorgRpc
from tests.repair_06_support import chain_env, deploy, fund_round, settle_round

ATTEMPTS = 3
REPLACEMENT_BLOCK_HASH = "0x" + "d4" * 32


def _confirmed_settlement(url, abi, bytecode):
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "MISS")
    key = "setup-settle-1"
    original = dict(port._actions[key])
    assert original["state"] == "CONFIRMED"
    live_receipt = rpc_call(url, "eth_getTransactionReceipt", [original["tx_hash"]])
    reorg = ReorgRpc(
        port,
        block_number=original["block_number"],
        block_hash=original["block_hash"],
        live_receipt=live_receipt,
    ).install()
    return port, key, original, reorg


class NonCanonicalReorgRpc(ReorgRpc):
    """The re-mined receipt exists but its block is not canonical."""

    canonical_hash = "0x" + "ff" * 32

    def call(self, method, params=None):
        params = params or []
        if self.mode != "canonical" and method == "eth_getBlockByNumber" and params:
            try:
                number = int(str(params[0]), 16)
            except (TypeError, ValueError):
                number = None
            if number == self.block_number:
                return {
                    "hash": self.canonical_hash,
                    "number": hex(number),
                    "timestamp": "0x1",
                }
        return super().call(method, params)


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_remine_with_insufficient_depth_is_not_confirmed(chain_env, attempt):
    url, abi, bytecode = chain_env
    port, key, original, reorg = _confirmed_settlement(url, abi, bytecode)
    try:
        reorg.reorg("missing")
        assert port.action_status(key)["state"] == "REORG_PENDING"
        port.confirmations = 1000
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        restored = port.action_status(key)
    finally:
        reorg.restore()

    assert restored["state"] != "CONFIRMED", restored
    assert restored["state"] == "REORG_PENDING", restored
    assert restored["pot_wei"] == "100"
    assert reorg.broadcasts == 0


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_remine_with_unavailable_vault_identity_is_not_confirmed(
    chain_env, monkeypatch, attempt
):
    url, abi, bytecode = chain_env
    port, key, original, reorg = _confirmed_settlement(url, abi, bytecode)
    try:
        reorg.reorg("missing")
        assert port.action_status(key)["state"] == "REORG_PENDING"
        monkeypatch.setattr(port, "_vault_chain_id", lambda: None)
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        restored = port.action_status(key)
    finally:
        reorg.restore()

    assert restored["state"] != "CONFIRMED", restored
    assert restored["state"] == "UNCERTAIN", restored
    assert restored["reason"] == "IDENTITY_UNAVAILABLE", restored
    assert restored["pot_wei"] == "100"


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_remine_on_a_changed_live_chain_is_not_confirmed(chain_env, attempt):
    url, abi, bytecode = chain_env
    port, key, original, reorg = _confirmed_settlement(url, abi, bytecode)
    try:
        reorg.reorg("missing")
        assert port.action_status(key)["state"] == "REORG_PENDING"
        rpc_call(url, "anvil_setChainId", [31338])
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        restored = port.action_status(key)
    finally:
        rpc_call(url, "anvil_setChainId", [31337])
        reorg.restore()

    assert restored["state"] != "CONFIRMED", restored
    assert restored["state"] == "MISMATCH", restored
    assert restored["reason"] == "WRONG_CHAIN_ID", restored


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_remine_of_a_noncanonical_block_is_not_confirmed(chain_env, attempt):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "MISS")
    key = "setup-settle-1"
    original = dict(port._actions[key])
    live_receipt = rpc_call(url, "eth_getTransactionReceipt", [original["tx_hash"]])
    reorg = NonCanonicalReorgRpc(
        port,
        block_number=original["block_number"],
        block_hash=original["block_hash"],
        live_receipt=live_receipt,
    ).install()
    try:
        reorg.reorg("missing")
        assert port.action_status(key)["state"] == "REORG_PENDING"
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        restored = port.action_status(key)
    finally:
        reorg.restore()

    assert restored["state"] != "CONFIRMED", restored
    assert restored["state"] == "REORG_PENDING", restored
    assert restored["pot_wei"] == "100"


# --- the pure core is the specification, exercised across the full product ---

RECEIPTS = ("CANONICAL_DEPTH_OK", "SHALLOW", "NONCANONICAL")
IDENTITIES = ("VERIFIED", "UNAVAILABLE", "LIVE_CHANGED", "STORED_CHANGED")
STATUSES = ("0x1", "0x0")


def _confirmation_evidence(receipt_kind, identity, status):
    depth = 1 if receipt_kind != "SHALLOW" else 0
    canonical = False if receipt_kind == "NONCANONICAL" else True
    receipt = core.ReceiptEvidence(
        present=True,
        tx_hash="0xabc",
        status=1 if status == "0x1" else 0,
        block_number=10,
        block_hash="0xblock",
        confirmations=depth,
        canonical=canonical,
    )
    problem = None
    if identity == "UNAVAILABLE":
        problem = "IDENTITY_UNAVAILABLE"
    elif identity == "LIVE_CHANGED":
        problem = "MISMATCH"
    elif identity == "STORED_CHANGED":
        problem = "WRONG_CHAIN_ID"
    return core.ConfirmationEvidence(
        kind="SETTLE",
        stored={"kind": "SETTLE"},
        receipt=receipt,
        required_confirmations=1,
        identity_problem=problem,
    )


@pytest.mark.parametrize(
    "receipt_kind,identity,status", list(itertools.product(RECEIPTS, IDENTITIES, STATUSES))
)
def test_core_confirms_only_on_full_canonical_evidence(receipt_kind, identity, status):
    decision = core.decide_confirmation(
        _confirmation_evidence(receipt_kind, identity, status)
    )
    if status == "0x0":
        assert decision.kind == core.FAILED
        return
    if identity == "UNAVAILABLE":
        assert decision.kind == core.UNCERTAIN
        assert decision.reason == "IDENTITY_UNAVAILABLE"
        return
    if identity in ("LIVE_CHANGED", "STORED_CHANGED"):
        assert decision.kind == core.MISMATCH_STOP
        assert decision.reason == "WRONG_CHAIN_ID"
        return
    if receipt_kind == "SHALLOW":
        assert decision.kind == core.PENDING
        assert decision.reason == "AWAITING_CONFIRMATIONS"
        return
    if receipt_kind == "NONCANONICAL":
        assert decision.kind == core.UNCERTAIN
        assert decision.reason == "REORG_ROLLBACK"
        return
    assert decision.kind == core.CONFIRM
