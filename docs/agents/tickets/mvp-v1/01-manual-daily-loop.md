# 01: Commit, check in and close one day through MCP

**What to build:** Denton can configure a positive daily steps target and integer-wei base stake, submit a manual fallback, and inspect a durable HIT, MISS or VOID after midnight through the local Python MCP service. Establish the deterministic engine with an injected clock, real SQLite and fake COROS, chain and notifier ports. This slice proves the daily loop without claiming wearable ingestion or escrow enforcement.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

**PROPOSED risk tier:** R1 — new deterministic business rules, local data shapes and agent-visible behaviour, exercised with synthetic data and fake external ports; Hermes ratifies at Gate A.

Ruling: start with a complete manual, unfunded day before adding multi-day consequences — this gives the later adapters a verifiable command boundary — cost if wrong: adjust slice boundaries without changing the accepted policy.

- [ ] At the engine/SQLite/injected-clock seam, a configured Asia/Hong_Kong day records UTC instants and immutable target, timezone and rule snapshots; later configuration applies only to the next unopened day. Missing required setup, nonpositive targets/stakes and noninteger ledger amounts are rejected.
- [ ] Actual MCP requests for set_target, check_in, check, status and history produce structured results with effective date, source/freshness, coverage and next action. Request-ID replay returns the existing result; conflicting reuse fails without another write. History has bounded, stable pagination and responses contain no secrets.
- [ ] Below/equal/above threshold, validated zero and missing data produce the specified MISS/HIT/VOID outcomes at cutoff. Service-assigned receipt time controls eligibility; manual corrections append, today's date is required, and post-cutoff input cannot rewrite an evaluation.
- [ ] One evaluation per date is atomically persisted with its selected observation or absence reason. Status distinguishes UNFUNDED coverage from behavioural outcome and does not describe a fake chain action as escrow.
- [ ] Fake COROS observations demonstrate latest usable wearable precedence over manual fallback without summing cumulative counts; unavailable COROS permits the latest eligible manual input. Late backfill is visible without changing the frozen outcome.
- [ ] The fresh project suite exercises actual MCP transport plus the real SQLite boundary, finishes with its final summary and exits 0; retained output identifies this bounded synthetic journey.
