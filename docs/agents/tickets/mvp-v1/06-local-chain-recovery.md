# 06: Recover uncertain transactions without a second consequence

**What to build:** Denton can inspect and retry a pending settlement or claim after RPC trouble, restart or a chain reorganization, while the engine preserves the original daily result and exact money projection. Prove this through the local-anvil engine/MCP journey before connecting a public chain.

**Blocked by:** 05 — Unlock the accepted seven-day reward without double allocation.

**Status:** ready-for-agent

**PROPOSED risk tier:** R2 — transaction signing, nonce management, settlement recovery and chain accounting; Hermes ratifies at Gate A.

- [ ] At the vault/local-anvil engine seam, two canonical confirmations, receipt success, expected events/getters, chain/vault identity and retained block hashes are required before an action/projection is confirmed. Accounting reconciles exact integer wei across open principal, pot, refund/reward claims and withdrawals.
- [ ] Fault-injected timeout after broadcast is reported as uncertain. Restart/retry inspects receipts, sender nonce and vault state before resubmission; signer work is serialized, and any stuck-transaction replacement preserves the same intent and nonce.
- [ ] Repeated settle/claim MCP requests reconcile matching completed actions without value movement twice. A settled outcome that differs from the frozen intent stops automated actions for operator review, with a clear reason and next action.
- [ ] Reverted and gas-unfunded settlements remain pending/failed with retry guidance, never turn into behavioural VOID, and never alter the next multiplier. Claim failure is distinguishable from settlement failure and preserves outstanding entitlement.
- [ ] Simulated RPC failures and exercised local reorgs roll back affected projections and reconcile the same intents without changing chosen observations, streak history or evaluations. A crash/restart after submission resumes through durable action evidence.
- [ ] Status/history expose operation key, transaction/receipt identity, attempts and recovery state without keys or a generic signing interface. Fresh Foundry and full project suites finish with final summaries and exit 0; retained receipts are labelled local-only evidence.
