"""REPAIR-06 r8: the seven r7 findings, RED against the unconverted callers.

The r7 review found that ``decide_action`` existed but production still called
the core's individual helpers. These regressions exercise the production sites
that must gather evidence once, ask the single entry point, and apply the
returned mutation verbatim.
"""

from __future__ import annotations

import time

import pytest

from behaviour_os import recovery_core as core
from behaviour_os.anvil_chain import AnvilRpcError
from behaviour_os.engine import Engine
from tests.anvil_support import rpc_call
from tests.refactor_06_support import (
    BLOCK_HASH,
    NEW_BLOCK_HASH,
    OLD_BLOCK_HASH,
    ORIGINAL_TX,
    REPLACEMENT_TX,
    StaticRecoveryRpc,
    confirmed_settle_record,
    reorg_pending_record,
    static_port,
)
from tests.repair_06_r6_support import ReorgRpc
from tests.repair_06_support import chain_env, deploy, fund_round, settle_round

ATTEMPTS = 3
REPLACEMENT_BLOCK_HASH = "0x" + "d4" * 32


# --- finding 1: the finalizer must obtain its decision from the entry point ---


@pytest.mark.parametrize(
    "variant", ("REVERTED", "SHALLOW", "NONCANONICAL")
)
def test_finalizer_decides_through_the_single_entry_point(monkeypatch, variant):
    port = static_port()
    port.rpc = StaticRecoveryRpc(canonical_hash=OLD_BLOCK_HASH)
    monkeypatch.setattr(port, "_chain_identity_problem", lambda result: None)
    monkeypatch.setattr(port, "_verify_expected_event", lambda result, receipt: None)
    monkeypatch.setattr(
        port,
        "_await_confirmations",
        lambda block_number: 0 if variant == "SHALLOW" else 1,
    )

    record = confirmed_settle_record()
    record.update({"state": "PENDING", "reason": None})
    receipt = {
        "transactionHash": ORIGINAL_TX,
        "blockNumber": hex(0x40),
        "blockHash": BLOCK_HASH,
        "status": "0x0" if variant == "REVERTED" else "0x1",
        "from": None,
        "to": None,
    }

    real = core.decide_action
    calls: list[core.ActionEvidence] = []

    def spy(evidence):
        calls.append(evidence)
        return real(evidence)

    monkeypatch.setattr(core, "decide_action", spy)
    result = port._finalize(record, receipt)

    assert calls, "the finalizer obtained its decision without the entry point"
    assert result["state"] != "CONFIRMED", result


# --- finding 2: identity outage must not demote reorg preservation ---


def _confirmed_settlement(url, abi, bytecode):
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "MISS")
    key = "setup-settle-1"
    original = dict(port._actions[key])
    live_receipt = rpc_call(url, "eth_getTransactionReceipt", [original["tx_hash"]])
    reorg = ReorgRpc(
        port,
        block_number=original["block_number"],
        block_hash=original["block_hash"],
        live_receipt=live_receipt,
    ).install()
    return port, key, original, reorg


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_identity_outage_during_reorg_keeps_reverted_remine_typed(chain_env, attempt):
    url, abi, bytecode = chain_env
    port, key, original, reorg = _confirmed_settlement(url, abi, bytecode)
    identity = port._vault_chain_id
    try:
        reorg.reorg("missing")
        assert port.action_status(key)["state"] == "REORG_PENDING"

        port._vault_chain_id = lambda: None
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        outage = port.action_status(key)
        assert outage["state"] in ("REORG_PENDING", "UNCERTAIN"), outage
        assert outage["pot_wei"] == "100"

        port._vault_chain_id = identity
        reorg.remine(status="0x0", block_hash=REPLACEMENT_BLOCK_HASH)
        reverted = port.action_status(key)
    finally:
        port._vault_chain_id = identity
        reorg.restore()

    assert reverted["state"] == "REORG_REVERTED", reverted
    assert reverted["reason"] == "REORG_REVERTED", reverted
    assert reverted["pot_wei"] == "100"


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_identity_outage_during_reorg_never_resamples_the_pot(chain_env, attempt):
    url, abi, bytecode = chain_env
    port, key, original, reorg = _confirmed_settlement(url, abi, bytecode)
    identity = port._vault_chain_id
    try:
        reorg.reorg("missing")
        assert port.action_status(key)["state"] == "REORG_PENDING"

        port._vault_chain_id = lambda: None
        reorg.remine(status="0x1", block_hash=REPLACEMENT_BLOCK_HASH)
        assert port.action_status(key)["state"] in ("REORG_PENDING", "UNCERTAIN")

        port._vault_chain_id = identity
        port.pot_wei = lambda: "107"
        restored = port.action_status(key)
    finally:
        port._vault_chain_id = identity
        reorg.restore()

    assert restored["state"] == "CONFIRMED", restored
    assert restored["pot_wei"] == "100", "the preserved payload was resampled"


# --- finding 3: same-height stale re-mines are generation-stale ---


def test_core_rejects_a_same_height_stale_remine():
    newer = confirmed_settle_record(
        tx_hash=REPLACEMENT_TX,
        block_number=20,
        block_hash=NEW_BLOCK_HASH,
        superseded=[ORIGINAL_TX],
    )
    stale = confirmed_settle_record(
        tx_hash=ORIGINAL_TX, block_number=20, block_hash=OLD_BLOCK_HASH
    )

    decision = core.decide_write(newer, stale)

    assert decision.kind == core.NOOP
    assert decision.record["tx_hash"] == REPLACEMENT_TX
    assert decision.record["block_hash"] == NEW_BLOCK_HASH


def test_remember_rejects_a_same_height_stale_remine():
    port = static_port()
    newer = confirmed_settle_record(
        tx_hash=REPLACEMENT_TX,
        block_number=20,
        block_hash=NEW_BLOCK_HASH,
        superseded=[ORIGINAL_TX],
    )
    port._remember(newer)
    stale = confirmed_settle_record(
        tx_hash=ORIGINAL_TX, block_number=20, block_hash=OLD_BLOCK_HASH
    )

    applied = port._remember(stale)

    assert applied["state"] == "CONFIRMED"
    assert applied["tx_hash"] == REPLACEMENT_TX
    assert applied["block_hash"] == NEW_BLOCK_HASH
    assert applied["block_number"] == 20


# --- finding 4: delayed timeouts never erase any terminal stop ---


def test_core_mismatch_stop_is_not_erased_by_a_delayed_timeout():
    mismatch = reorg_pending_record(pot_wei="100")
    mismatch.update({"state": "MISMATCH", "reason": "ONCHAIN_OUTCOME_MISMATCH"})
    timeout = dict(mismatch)
    timeout.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
    timeout.pop("pot_wei")

    decision = core.decide_write(mismatch, timeout)

    assert decision.kind == core.NOOP
    assert decision.record["state"] == "MISMATCH"
    assert decision.record["pot_wei"] == "100"


def test_remember_does_not_erase_a_mismatch_stop():
    port = static_port()
    mismatch = reorg_pending_record(pot_wei="100")
    mismatch.update({"state": "MISMATCH", "reason": "ONCHAIN_OUTCOME_MISMATCH"})
    port._remember(mismatch)
    timeout = dict(mismatch)
    timeout.update({"state": "UNCERTAIN", "reason": "NO_RECEIPT"})
    timeout.pop("pot_wei")

    applied = port._remember(timeout)

    assert applied["state"] == "MISMATCH", applied
    assert applied["pot_wei"] == "100"
    assert applied["reason"] == "ONCHAIN_OUTCOME_MISMATCH"


# --- finding 5: replay guards route expired horizons through the core ---


def test_operation_key_replay_guard_surfaces_an_expired_horizon():
    port = static_port()
    port.reorg_recovery_horizon = 0.0
    pending = reorg_pending_record(pending_since=time.time() - 10)
    port._remember(pending)

    guarded = port._replay_guard(pending["operation_key"])

    assert guarded["state"] == "REORG_LOST", guarded
    assert guarded["pot_wei"] == "100"


def test_logical_id_replay_guard_surfaces_an_expired_horizon():
    port = static_port()
    port.reorg_recovery_horizon = 0.0
    pending = reorg_pending_record(pending_since=time.time() - 10)
    port._remember(pending)

    guarded = port._logical_replay_guard(
        "SETTLE", "round_nonce", 1, "another-operation-key"
    )

    assert guarded["state"] == "REORG_LOST", guarded
    assert guarded["pot_wei"] == "100"


# --- finding 6: guidance follows the core decision, never a blind retry ---


@pytest.mark.parametrize("state", ("REORG_REVERTED", "REORG_LOST", "MISMATCH"))
def test_settlement_guidance_for_operator_stops_never_retries(state):
    guidance = Engine._settlement_next_action({"state": state, "reason": state})

    lowered = guidance.lower()
    assert "operator" in lowered or "review" in lowered, guidance
    assert "retry" not in lowered, guidance
