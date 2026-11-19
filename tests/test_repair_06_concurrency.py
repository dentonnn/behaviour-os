from __future__ import annotations

import threading

from behaviour_os.anvil_chain import AnvilChainPort
from tests.anvil_support import rpc_call
from tests.repair_06_support import (
    PAYEE,
    chain_env,
    claimable,
    deploy,
    fund_round,
    settle_round,
)

WAIT = 10.0
NO_SECOND_SEND_GRACE = 0.4


class NonSharingReplacementPort(AnvilChainPort):
    """Deliberately non-serialized reference for the replacement decision.

    It differs from the repaired port only in that nonce selection, broadcast and
    the durable record are not one serialized region, so the same concurrency
    scenario must observe a second withdrawal.
    """

    def _reconcile_in_flight(self, action):
        updated = dict(action)
        if updated.get("resubmit_ready") or updated.get("reason") == "REORG_ROLLBACK":
            data = updated.get("data") or self._action_data(updated)
            pending, _latest = self._sender_nonces(updated)
            previous_gas = updated.get("gas_price")
            gas_price = None
            if previous_gas is not None:
                gas_price = max(
                    int(previous_gas) * 125 // 100 + 1, int(previous_gas) + 1
                )
            gas = int(updated.get("gas") or 250_000)
            with self._send_lock:
                submission = self._prepare_and_send(
                    self._signing_key(updated),
                    self.vault,
                    0,
                    data,
                    gas=gas,
                    nonce=pending,
                    gas_price=gas_price,
                )
            old_tx = updated.get("tx_hash")
            if old_tx:
                updated.setdefault("superseded_tx_hashes", []).append(old_tx)
            updated.update(self._submission_fields(submission))
            updated.update(
                {"state": "PENDING", "reason": None, "resubmit_ready": False}
            )
            updated.pop("recovery", None)
            updated.pop("detail", None)
            self._remember(updated)
            return self._await_and_finalize(updated)
        return super()._reconcile_in_flight(updated)


def _set_automine(url: str, enabled: bool) -> None:
    rpc_call(url, "evm_setAutomine", [enabled])


def _run_replacement_scenario(url, abi, bytecode, port_class=AnvilChainPort):
    port = deploy(
        url,
        abi,
        bytecode,
        confirmations=1,
        receipt_timeout=0.2,
        replacement_after=30.0,
        port_class=port_class,
    )
    fund_round(port, url, 1, 100)
    settle_round(port, 1, "HIT")
    fund_round(port, url, 2, 100)
    settle_round(port, 2, "HIT")
    assert claimable(port) == 200

    snapshot = rpc_call(url, "evm_snapshot", [])
    claimed = port.claim("claim-once", "claim:1:refund", PAYEE)
    assert claimed["state"] == "CONFIRMED"
    assert claimable(port) == 100
    assert rpc_call(url, "evm_revert", [snapshot]) is True
    assert claimable(port) == 200

    _set_automine(url, False)
    try:
        armed = port.action_status("claim-once")
        assert armed["state"] == "UNCERTAIN"
        assert armed.get("resubmit_ready") is True

        original_call = port.rpc.call
        counts = {"broadcasts": 0}
        count_lock = threading.Lock()
        second_send = threading.Event()

        def counting_call(method, params=None):
            result = original_call(method, params)
            if method == "eth_sendRawTransaction":
                with count_lock:
                    counts["broadcasts"] += 1
                    number = counts["broadcasts"]
                if number >= 2:
                    second_send.set()
            return result

        port.rpc.call = counting_call

        original_fields = port._submission_fields
        gate_entered = threading.Event()
        release_gate = threading.Event()
        gate = {"armed": True}

        def gated_fields(submission):
            if gate["armed"]:
                gate["armed"] = False
                gate_entered.set()
                if not release_gate.wait(WAIT):
                    raise AssertionError(
                        f"release_gate.wait timed out after {WAIT}s: the delayed "
                        "replacement path never resumed"
                    )
            return original_fields(submission)

        port._submission_fields = gated_fields

        errors: list[BaseException] = []
        results: list[dict] = []

        def worker() -> None:
            try:
                results.append(port.action_status("claim-once"))
            except BaseException as exc:  # noqa: BLE001 - surfaced after join
                errors.append(exc)

        first = threading.Thread(target=worker)
        second = threading.Thread(target=worker)
        first.start()
        assert gate_entered.wait(WAIT), (
            f"gate_entered.wait timed out after {WAIT}s: the first replacement "
            "never reached the durable-record boundary"
        )
        second.start()
        second_send.wait(NO_SECOND_SEND_GRACE)
        release_gate.set()
        first.join(WAIT)
        second.join(WAIT)
        assert not first.is_alive(), "first replacement worker did not finish in time"
        assert not second.is_alive(), "second replacement worker did not finish in time"
        assert errors == []
    finally:
        rpc_call(url, "evm_mine", [])
        _set_automine(url, True)

    return counts["broadcasts"], claimable(port)


def test_concurrent_replacement_withdraws_only_once(chain_env):
    url, abi, bytecode = chain_env
    broadcasts, remaining = _run_replacement_scenario(url, abi, bytecode)

    assert broadcasts == 1, "overlapping retries broadcast more than one replacement"
    assert remaining == 100, "one 100-wei claim withdrew more than once"


def test_replacement_concurrency_splits_sharing_from_non_sharing(chain_env):
    url, abi, bytecode = chain_env
    sharing = [
        _run_replacement_scenario(url, abi, bytecode) for _ in range(10)
    ]
    non_sharing = [
        _run_replacement_scenario(
            url, abi, bytecode, port_class=NonSharingReplacementPort
        )
        for _ in range(10)
    ]

    assert sharing == [(1, 100)] * 10, sharing
    assert non_sharing == [(2, 0)] * 10, non_sharing
