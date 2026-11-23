from __future__ import annotations

from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
)


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def test_unavailable_vault_identity_at_the_post_wait_check_is_a_typed_stop(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    operation_key = "claim-identity-unavailable"
    stored_chain_id = port.identity()["chain_id"]

    _set_automine(url, False)
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        assert first["tx_hash"]

        # The send already happened. Now the vault identity lookup fails while
        # the confirmation depth is reached: absence of a chainId() answer must
        # never be read as a pass-by-omission.
        port._vault_chain_id = lambda: None
        rpc_call(url, "evm_mine", [])
        finalized = port.action_status(operation_key)
    finally:
        _set_automine(url, True)

    assert finalized["state"] == "UNCERTAIN", finalized
    assert finalized["state"] != "CONFIRMED"
    assert finalized["reason"] == "IDENTITY_UNAVAILABLE"
    assert finalized["chain_id"] == stored_chain_id
    # The chain effect may exist, but the port must not present it as a
    # verified confirmation without positively verifying the vault identity.
    assert claimable(port) == 0


def test_pre_send_identity_verification_also_fails_closed(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(url, abi, bytecode, confirmations=1, receipt_timeout=0.2)
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")

    port._vault_chain_id = lambda: None
    result = port.claim("claim-identity-unavailable-pre-send", "claim:1:refund", PAYEE)

    assert result["state"] == "FAILED", result
    assert result["reason"] == "VAULT_IDENTITY_UNAVAILABLE"
    assert result.get("tx_hash") is None
    assert claimable(port) == 100
