from __future__ import annotations

from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    PAYEE,
    chain_env,
    deploy,
    fund_round,
    reconnect,
    settle_round,
)


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def test_chain_identity_change_at_the_confirmation_boundary_stops_the_claim(
    chain_env,
):
    url, abi, bytecode = chain_env
    external = deploy(url, abi, bytecode, confirmations=1)
    fund_round(external, url, 1, 100)
    settle_round(external, 1, "HIT")
    port = reconnect(
        external,
        url,
        abi,
        confirmations=2,
        receipt_timeout=0.2,
        confirmation_timeout=1.0,
    )
    stored_chain_id = port.identity()["chain_id"]
    operation_key = "claim-confirmation-boundary"

    _set_automine(url, False)
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN"
        assert first["tx_hash"]
        rpc_call(url, "evm_mine", [])

        original_await = port._await_confirmations
        switched = {"done": False}

        def switch_at_the_boundary(block_number):
            if not switched["done"]:
                switched["done"] = True
                # The pre-wait identity check has already passed; the chain
                # changes identity while the confirmation depth is being reached.
                rpc_call(url, "anvil_setChainId", [31338])
                rpc_call(url, "evm_mine", [])
            return original_await(block_number)

        port._await_confirmations = switch_at_the_boundary
        finalized = port.action_status(operation_key)
    finally:
        _set_automine(url, True)

    assert switched["done"] is True
    assert finalized["state"] == "MISMATCH", finalized
    assert finalized["reason"] == "WRONG_CHAIN_ID"
    assert finalized["chain_id"] == stored_chain_id
    assert finalized["confirmations"] >= 2
