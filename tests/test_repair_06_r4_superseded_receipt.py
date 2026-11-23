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


def test_remined_superseded_original_finalizes_like_a_live_hash(chain_env):
    url, abi, bytecode = chain_env
    port = deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        receipt_timeout=0.2,
        replacement_after=0.0,
    )
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    assert claimable(port) == 100
    operation_key = "claim-superseded-original"

    _set_automine(url, False)
    try:
        first = port.claim(operation_key, "claim:1:refund", PAYEE)
        assert first["state"] == "UNCERTAIN", first
        original = {
            key: first[key]
            for key in ("tx_hash", "nonce", "gas_price", "gas", "data")
        }

        # The original is dropped and the documented replacement path records a
        # superseding hash for the same intent and nonce.
        rpc_call(url, "anvil_dropTransaction", [original["tx_hash"]])
        replaced = port.action_status(operation_key)
        assert replaced["tx_hash"].lower() != original["tx_hash"].lower()
        superseded = [
            str(value).lower()
            for value in replaced.get("superseded_tx_hashes", [])
        ]
        assert original["tx_hash"].lower() in superseded

        # The replacement is dropped too, then the identical original is
        # re-mined. Recovery must check the superseded identity set.
        rpc_call(url, "anvil_dropTransaction", [replaced["tx_hash"]])
        submission = port._prepare_and_send(
            port._claimer_key,
            port.vault,
            0,
            original["data"],
            gas=int(original["gas"]),
            nonce=int(original["nonce"]),
            gas_price=int(original["gas_price"]),
        )
        assert submission["tx_hash"].lower() == original["tx_hash"].lower()
        rpc_call(url, "evm_mine", [])
    finally:
        _set_automine(url, True)

    recovered = port.action_status(operation_key)

    assert recovered["state"] == "CONFIRMED", recovered
    assert recovered["tx_hash"].lower() == original["tx_hash"].lower()
    assert claimable(port) == 0, "the original was not recognised as the withdrawal"
