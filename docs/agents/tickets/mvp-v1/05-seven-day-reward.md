# 05: Unlock the accepted seven-day reward without double allocation

**What to build:** Denton can see a seven-day hit streak unlock half the then-available pot as a fixed-wallet claim, with the rule and allocation traceable from the daily evaluation to the local vault and status/history. Apply D21, which settles the spec's historical O3 placeholder; introduce no additional reward or yield promise.

**Blocked by:** 04 — Enforce daily stake outcomes with a fresh local pull-claim vault. Gate: the accepted D21 rule must be configured and snapshotted/versioned before reward allocation is enabled. Any genuinely unresolved interpretation of repeat milestone eligibility is a coordinator decision gate before enabling that case; do not invent a cadence.

**Status:** ready-for-agent

**PROPOSED risk tier:** R2 — reward accounting, contract allocation and claim settlement; Hermes ratifies at Gate A.

Ruling: compute half the available pot by integer division, leaving an odd wei in the pot — ledger values must remain exact integer wei and allocation must not exceed the agreed fraction — cost if wrong: revise the future rule version's rounding, with at most one wei difference per odd-pot allocation.

- [ ] The engine/SQLite and actual MCP status/history seams show the committed reward-rule version, streak eligibility, unique milestone allocation ID, pot at allocation and resulting claim separately from principal refunds.
- [ ] A local-anvil engine walkthrough reaches the seven-day milestone, allocates half the then-available pot, and withdraws only to the fixed wallet. VOID neither extends nor breaks the streak; MISS resets it. No allocation occurs while the rule is unconfigured or a relevant interpretation gate is unresolved.
- [ ] Retries/restarts and repeated allocation IDs cannot credit the reward twice; no unsupported repeat cadence is silently enabled. Zero, odd and even pot balances have exact observable accounting, with no other unlock in v1.
- [ ] Foundry tests reject unauthorized, replayed and overdrawn reward allocation; an allocation cannot spend open-round principal or an outstanding claim, and unsolicited surplus cannot increase reward entitlement.
- [ ] Fresh Foundry and full project suites finish with final summaries and exit 0, covering allocation failure/retry without changing frozen daily outcomes or losing claims.
