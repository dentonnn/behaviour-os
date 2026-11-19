No required findings in `49ebcd4..f983a8d`; the round-2 in-flight replay defect is closed within local-Anvil scope.

- **RED verified:** copied repros at `49ebcd4`: `pytest tests/test_anvil_chain_port.py -k in_flight` → **2 failed, 12 deselected**, exit 1. Both failed specifically because replay produced a different transaction hash. Throwaway worktree removed.
- **Replay closure independently verified at `f983a8d`:** automining disabled; claim and settle replays each retained the original hash with exactly one broadcast and nonce increment. Mining withdrew exactly 100 wei once, leaving claims **200 → 100**; round 2 then claimed successfully, leaving **0**. Settlement created exactly one 100-wei entitlement.
- **Reconciliation/cache consistency:** after mining, both operations returned `CONFIRMED` with their original hashes. Status and subsequent replay results matched; stale `NO_RECEIPT` reasons disappeared.
- **FAILED retry honesty:** a rejecting payee produced a real claim receipt status **0**; removing the rejection allowed the same operation key to retry successfully. A real out-of-gas settlement likewise retried successfully. Both probes produced receipt statuses **[0, 1]**, distinct retry hashes and nonce deltas **+2**.
- **Optional limitation — dropped-transaction recovery:** after `anvil_dropTransaction`, three additional mined blocks left the operation `UNCERTAIN / NO_RECEIPT` with its original hash. Initial receipt waiting returned after **10.048 seconds**; replay-plus-status calls returned in **2.6–6.7 ms**, with no resend and entitlement preserved. `_reconcile_in_flight` (`anvil_chain.py:567–573`) has no expiry or recovery transition, so this persists indefinitely while the receipt remains absent. **Non-blocking here:** the state is visible and typed, calls terminate, and funds remain credited. Bounded recovery belongs in ticket 06/07 before real-chain operation.
- **Standing checks:** no new wall-clock timestamp capture/comparison in the production delta; existing block-derived confirmation timestamps were factored into receipt handlers. All four Foundry invariants passed. Live reference: [SEAL Security Testing framework](https://frameworks.securityalliance.org/security-testing/overview).

```text
Intent/design reference: ticket 04 + spec D17-D19 + SEAL-informed design gate.
Technical/functional: PASS — PATH="$HOME/.foundry/bin:$PATH"; forge test:
  25 passed, 0 failed, 0 skipped; .venv/bin/python -m pytest:
  94 passed in 31.22s. Both exited 0. Independent named Anvil probes exited 0.
Product intent/design: PASS — logical withdrawals idempotent across confirmed,
  failed and in-flight states with round isolation, within local-anvil scope.
Decision: ready to integrate — recommendation for f983a8d, ticket-04 local-anvil
  scope only; no integration performed.
Remaining work: required blockers: none. Optional improvements: bounded
  dropped-transaction recovery for ticket 06/07 before real-chain operation.
```