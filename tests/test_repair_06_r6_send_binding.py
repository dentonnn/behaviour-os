"""Repair-06 r6 finding 1: the send gate must bind verification to the signed
transaction.

The identity gate currently verifies the live chain, then ``_prepare_and_send``
reads ``eth_chainId`` a second time to sign. A schedule that drifts the live
chain after verification therefore signs (and broadcasts) a different identity
from the one that was verified. Required: identity and signing values are
captured once inside the same serialized region; the verified chain identity is
the value signed, with no re-read between gate and sign.
"""

from __future__ import annotations

import pytest

import behaviour_os.anvil_chain as chain_module
from behaviour_os.anvil_chain import AnvilChainPort
from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    chain_env,
    deploy,
    fund_round,
)

ATTEMPTS = 10
STORED_CHAIN_ID = 31337
CHANGED_CHAIN_ID = 31338
PATHS = ("REPLACE", "REBROADCAST")


class ReReadingSendPort(AnvilChainPort):
    """The pre-fix reference: re-reads the chain after the identity gate."""

    def _signing_chain_id(self, verified_chain_id: int) -> int:
        return int(self.rpc.call("eth_chainId"), 16)


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def _drop(url: str, tx_hash: str) -> None:
    rpc_call(url, "anvil_dropTransaction", [tx_hash])


def _armed_in_flight(url, abi, bytecode, path: str, port_class=AnvilChainPort):
    port = deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        receipt_timeout=0.2,
        replacement_after=0.0,
        port_class=port_class,
    )
    funged = fund_round(port, url, 1, 100)
    assert funged["status"] == "0x1"
    _set_automine(url, False)
    operation_key = f"r6-send-binding-{path.lower()}"
    first = port.settle(operation_key, 1, "MISS")
    assert first["state"] == "UNCERTAIN", first
    assert first["tx_hash"]
    assert first["chain_id"] == str(STORED_CHAIN_ID)
    if path == "REBROADCAST":
        submitted = dict(port._actions[operation_key])
        submitted["state"] = "SUBMITTED"
        port._remember(submitted)
    _drop(url, first["tx_hash"])
    return port, operation_key, first


def _capture_signed_chain(monkeypatch) -> dict:
    captured: dict = {}
    real_sign = chain_module.Account.sign_transaction

    def sign(transaction, private_key):
        captured["chain_id"] = transaction.get("chainId")
        return real_sign(transaction, private_key)

    monkeypatch.setattr(chain_module.Account, "sign_transaction", sign)
    return captured


def _drift_after_verification(port, url: str) -> dict:
    original = port.rpc.call
    state = {"chain_reads": 0}

    def call(method, params=None):
        result = original(method, params)
        if method == "eth_chainId":
            state["chain_reads"] += 1
            if state["chain_reads"] == 1:
                rpc_call(url, "anvil_setChainId", [CHANGED_CHAIN_ID])
        return result

    port.rpc.call = call
    return state


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
@pytest.mark.parametrize("path", PATHS)
def test_send_gate_binds_verified_chain_to_the_signed_transaction(
    chain_env, monkeypatch, path, attempt
):
    url, abi, bytecode = chain_env
    port, key, _first = _armed_in_flight(url, abi, bytecode, path)
    try:
        captured = _capture_signed_chain(monkeypatch)
        reads = _drift_after_verification(port, url)

        port.action_status(key)
    finally:
        rpc_call(url, "anvil_setChainId", [STORED_CHAIN_ID])
        rpc_call(url, "evm_mine", [])
        _set_automine(url, True)

    assert captured.get("chain_id") == STORED_CHAIN_ID, (
        "the transaction was signed for the drifted chain, not the verified one"
    )
    assert reads["chain_reads"] == 1, (
        "the chain identity was re-read between verification and signing"
    )
    assert port._actions[key]["chain_id"] == str(STORED_CHAIN_ID)


@pytest.mark.parametrize("attempt", range(ATTEMPTS))
def test_send_gate_binding_splits_from_a_re_reading_reference(chain_env, monkeypatch, attempt):
    url, abi, bytecode = chain_env
    fixed, fixed_key, _ = _armed_in_flight(url, abi, bytecode, "REPLACE")
    try:
        fixed_capture = _capture_signed_chain(monkeypatch)
        fixed_reads = _drift_after_verification(fixed, url)
        fixed.action_status(fixed_key)
    finally:
        rpc_call(url, "anvil_setChainId", [STORED_CHAIN_ID])
        rpc_call(url, "evm_mine", [])
        _set_automine(url, True)

    reference, reference_key, _ = _armed_in_flight(
        url, abi, bytecode, "REPLACE", port_class=ReReadingSendPort
    )
    try:
        reference_capture = _capture_signed_chain(monkeypatch)
        reference_reads = _drift_after_verification(reference, url)
        reference.action_status(reference_key)
    finally:
        rpc_call(url, "anvil_setChainId", [STORED_CHAIN_ID])
        rpc_call(url, "evm_mine", [])
        _set_automine(url, True)

    assert fixed_capture.get("chain_id") == STORED_CHAIN_ID, fixed_capture
    assert fixed_reads["chain_reads"] == 1, fixed_reads
    assert reference_capture.get("chain_id") == CHANGED_CHAIN_ID, reference_capture
    assert reference_reads["chain_reads"] == 2, reference_reads
