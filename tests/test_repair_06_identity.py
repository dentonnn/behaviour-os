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


def test_claim_finalization_rejects_changed_chain_identity(chain_env):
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
        confirmation_timeout=0.2,
    )
    stored_chain_id = port.identity()["chain_id"]

    _set_automine(url, False)
    try:
        first = port.claim("claim-once", "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN"
        assert first["tx_hash"]
        rpc_call(url, "evm_mine", [])
        pending = port.action_status("claim-once")
        assert pending["state"] == "PENDING"
        assert pending["confirmations"] == 1
        assert pending["chain_id"] == stored_chain_id

        assert port._identity_mismatch() is None
        rpc_call(url, "anvil_setChainId", [31338])
        assert port._identity_mismatch() == "WRONG_CHAIN_ID"
        rpc_call(url, "evm_mine", [])
        finalized = port.action_status("claim-once")
    finally:
        _set_automine(url, True)

    assert finalized["state"] == "MISMATCH"
    assert finalized["reason"] == "WRONG_CHAIN_ID"
    assert finalized["chain_id"] == stored_chain_id
    assert finalized["confirmations"] >= 1
