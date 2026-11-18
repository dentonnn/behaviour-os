# 03: Show trustworthy COROS progress through the daily loop

**What to build:** Denton can refresh progress through MCP and see normalized daily steps, provenance, freshness and connection state from a deterministic COROS adapter. Invalid or ambiguous data remains unavailable and falls back to manual/VOID rather than becoming zero or a forfeit.

**Blocked by:** 02 — Carry commitments and pending consequences across days and restarts. Evidence gate: the coordinator's already-in-flight authenticated tool discovery and seven-day fixture capture must land; this ticket does not capture a replacement fixture. O1 gate: observed field/date/unit mapping and justified watch-sync freshness evidence are required for parser acceptance and automatic wearable-derived MISS. O2 gate: unattended Dell authorization, refresh and rotated-token persistence must be exercised before enabling unattended live ingestion; adapter implementation and simulated tests can proceed without claiming that gate passed.

**Status:** ready-for-agent

**PROPOSED risk tier:** R2 — authenticated access, credential lifecycle and Denton's wearable data; Hermes ratifies at Gate A.

- [ ] At the observed-fixture normalization seam, the real seven-day queryDailyHealthData response pins parser version, exact fields, units, regional routing, date/timezone interpretation and freshness rule. Record the operator's comparison against Denton's COROS view as external evidence; catalogue prose or recent retrieval alone cannot establish freshness.
- [ ] Bounded alterations of the observed fixture cover missing/invalid steps, explicit zero, empty response, duplicates, cumulative snapshots, ambiguous dates, stale data and schema drift, asserting normalized values or typed unavailable reasons without adding activity steps to daily totals.
- [ ] Through actual MCP check and scheduled reads, the latest usable COROS value takes precedence, manual fallback is explained, late observations cannot reopen frozen days, and unresolved O1 data cannot trigger automatic wearable-derived MISS.
- [ ] At the authenticated adapter seam, simulated 401→one refresh→one retry succeeds; failed refresh or another 401 becomes DISCONNECTED with reconnect guidance and stops invalid-credential polling. Concurrent reads share one refresh; rotated credentials persist through the protected client boundary. Timeout, rate limit and parse failure have bounded retries and distinct reasons, never silent zero.
- [ ] CONNECTED/REFRESHING/DISCONNECTED state, reason and last successful fetch are visible; reconnect resumes reads while old observations still obey freshness. The native authenticated client boundary is reused where viable; if O2 requires a different Python OAuth client, explicit review is a gate before that implementation, not permission to improvise token copying.
- [ ] Store only normalized steps and necessary provenance locally; exclude tokens and unrelated health fields from SQLite, repository, logs and MCP output. The full suite finishes with its summary and exits 0. Fixture/simulated-auth results explicitly leave browser OAuth and Dell unattended access BLOCKED/NOT VERIFIED until operator evidence lands.
