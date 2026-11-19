"""Repair-06 r5: every recovery send decision must verify identity first.

The round-4 reviewer constructed these variants on anvil and reproduced 10/10
each: a replacement or rebroadcast was broadcast after the original was
dropped even though the vault identity was unavailable or the live chain had
changed, and a changed-chain replacement rewrote the stored chain ID.

The twelve variants are the matrix's
ABSENT x (ACTIVE | SUPERSEDED) x FREE x (VAULT_UNAVAILABLE | LIVE_CHANGED)
cells for each action surface. Each is repeated ten times, mirroring the
reviewer's 120 probe failures.
"""

from __future__ import annotations

import pytest

from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
)

ATTEMPTS = 10
STORED_CHAIN_ID = 31337
CHANGED_CHAIN_ID = 31338

SURFACES = ("SETTLE", "CLAIM", "REWARD")
TXID_STATES = ("ACTIVE", "SUPERSEDED")
IDENTITY_FAILURES = ("VAULT_UNAVAILABLE", "LIVE_CHANGED")


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def _drop(url: str, tx_hash: str) -> None:
    rpc_call(url, "anvil_dropTransaction", [tx_hash])


def _setup_in_flight(port, url: str, surface: str) -> dict:
    """Leave one action signed, broadcast and dropped, with no receipt."""
    operation_key = f"r5-send-identity-{surface.lower()}"
    if surface == "CLAIM":
        fund_round(port, url, 1, 100)
        settled = settle_round(port, 1, "HIT")
        assert claimable(port) == 100
        _set_automine(url, False)
        first = port.claim(operation_key, settled["claim_id"], PAYEE)
    elif surface == "REWARD":
        fund_round(port, url, 1, 100)
        settle_round(port, 1, "MISS")
        _set_automine(url, False)
        first = port.allocate_reward(operation_key, 1, 40)
    else:
        fund_round(port, url, 1, 100)
        _set_automine(url, False)
        first = port.settle(operation_key, 1, "MISS")
    assert first["state"] == "UNCERTAIN", first
    assert first.get("tx_hash")
    assert first["chain_id"] == str(STORED_CHAIN_ID)
    return first


def _count_broadcasts(port) -> dict:
    counts = {"value": 0}
    original_call = port.rpc.call

    def counting_call(method, params=None):
        result = original_call(method, params)
        if method == "eth_sendRawTransaction":
            counts["value"] += 1
        return result

    port.rpc.call = counting_call
    return counts


def _unchanged_chain_effect(port, surface: str) -> None:
    if surface == "CLAIM":
        assert claimable(port) == 100
    elif surface == "REWARD":
        assert port.pot_wei() == "100"
    else:
        assert port.pot_wei() == "0"


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("tx_state", TXID_STATES)
@pytest.mark.parametrize("identity_failure", IDENTITY_FAILURES)
def test_recovery_send_verifies_identity_before_broadcast(
    chain_env, surface, tx_state, identity_failure, attempt
):
    url, abi, bytecode = chain_env
    port = deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        receipt_timeout=0.2,
        replacement_after=0.0,
    )
    key = f"r5-send-identity-{surface.lower()}"
    try:
        first = _setup_in_flight(port, url, surface)
        _drop(url, first["tx_hash"])

        if tx_state == "SUPERSEDED":
            # An earlier, identity-intact recovery records a replacement. The
            # original hash moves to the superseded set and is preserved.
            replaced = port.action_status(key)
            assert replaced["state"] == "UNCERTAIN", replaced
            assert replaced["tx_hash"].lower() != first["tx_hash"].lower()
            assert first["tx_hash"].lower() in [
                value.lower()
                for value in replaced.get("superseded_tx_hashes", [])
            ]
            _drop(url, replaced["tx_hash"])
            active_hash = replaced["tx_hash"]
        else:
            active_hash = first["tx_hash"]

        stored_before = dict(port._actions[key])
        assert stored_before["chain_id"] == str(STORED_CHAIN_ID)

        if identity_failure == "VAULT_UNAVAILABLE":
            port._vault_chain_id = lambda: None
        else:
            rpc_call(url, "anvil_setChainId", [CHANGED_CHAIN_ID])

        counts = _count_broadcasts(port)
        recovered = port.action_status(key)

        assert counts["value"] == 0, (
            "a recovery send broadcast after identity verification failed: "
            f"{recovered!r}"
        )
        assert recovered.get("tx_hash") == active_hash
        if identity_failure == "VAULT_UNAVAILABLE":
            assert recovered["state"] == "UNCERTAIN", recovered
            assert recovered["reason"] == "IDENTITY_UNAVAILABLE", recovered
        else:
            assert recovered["state"] == "MISMATCH", recovered
            assert recovered["reason"] == "WRONG_CHAIN_ID", recovered

        # The stored chain ID is immutable across every send/replacement path.
        assert recovered["chain_id"] == str(STORED_CHAIN_ID)
        assert port._actions[key]["chain_id"] == str(STORED_CHAIN_ID)
        _unchanged_chain_effect(port, surface)
    finally:
        rpc_call(url, "anvil_setChainId", [STORED_CHAIN_ID])
        rpc_call(url, "evm_mine", [])
        _set_automine(url, True)
