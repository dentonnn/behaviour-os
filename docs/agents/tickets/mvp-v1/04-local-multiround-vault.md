# 04: Enforce daily stake outcomes with a fresh local pull-claim vault

**What to build:** On local anvil, Denton can prepare and confirm a daily deposit through the engine, close that day and inspect a refund claim or pot credit, then withdraw to the fixed wallet. Build a fresh multi-round Solidity vault with Foundry; the validated throwaway spike is prior art only.

**Blocked by:** 02 — Carry commitments and pending consequences across days and restarts. Required design gate: apply live SEAL Security Frameworks guidance and develop-secure-contracts procedures to the contract design, with the R2 review route recorded. No COROS fixture dependency: this local journey uses explicitly synthetic observations. No public-chain deployment is authorized.

**Status:** ready-for-agent

**PROPOSED risk tier:** R2 — contract, wallet, escrow settlement and pull-claim paths, even on local anvil; Hermes ratifies at Gate A.

- [ ] Foundry tests and an engine/MCP local-anvil walkthrough prove one vault with explicit local chain identity, monotonically increasing round nonces, one mapped round per day, fixed depositor/payee and authorized settler. Events/getters retain round identity, principal, payee and outcome.
- [ ] Deposits require the configured depositor; engine verification admits only the expected round and exact quote after confirmation. HIT and VOID zero open principal and credit a refund claim; MISS credits unallocated pot; settlement never calls the payee or computes steps/multipliers.
- [ ] Anyone may trigger a withdrawal solely to the fixed entitled wallet. Exact-wei balance checks separate gas from principal; rejecting payees cannot block settlement and failed withdrawals preserve entitlement while other rounds continue.
- [ ] Unauthorized settlement, zero/duplicate deposits, unknown rounds, repeated settlement and repeated withdrawals fail or have no duplicate effect without corrupting accounting. Many independent rounds preserve principal, pot and claim isolation.
- [ ] The native balance invariant covers open principal plus unallocated pot plus outstanding claims; ordinary flows preserve equality and unsolicited funds remain reported surplus, not reward entitlement.
- [ ] A fresh Foundry suite and the full project suite both finish with final summaries and exit 0. The walkthrough preserves the spike's eight-scenario behavioural coverage adapted to per-round guards and pull claims; rerunning the spike is not candidate evidence.
