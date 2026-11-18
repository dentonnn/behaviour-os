# 08: Deliver an honest evening reminder without blocking midnight

**What to build:** At 20:00 local time, Denton receives a private Telegram reminder when below target or when data/funding is unavailable, with enough facts to act before midnight. Delivery trouble remains separate from the daily result and chain consequence.

**Blocked by:** 07 — Connect the reviewed daily loop to Base Sepolia. Operator gate: Denton provides the bot token and private chat binding and observes delivery on his device; this ticket creates no external account or bot and cannot claim on-device acceptance from a fake success response.

**Status:** ready-for-agent

**PROPOSED risk tier:** R2 — bot credentials and delivery of Denton's private progress/funding facts through an external service; Hermes ratifies at Gate A.

- [ ] At the scheduler/Telegram seam, at-risk, unknown-data and unfunded cases produce the correct 20:00 reminder; absent data is never described as a below-target measurement. A target already met with adequate funding does not receive an at-risk reminder.
- [ ] Message facts show steps/target or unknown, source/data age, cutoff, confirmed stake or funding gap and testnet denomination, using only necessary facts in Denton's configured private chat. Credentials never appear in stored audit output or MCP responses.
- [ ] Duplicate jobs do not resend after acknowledged delivery. Timeout-after-send is recorded as uncertain; bounded retry may produce a labelled duplicate. Failed or uncertain delivery is visible independently of HIT/MISS/VOID and midnight evaluation/settlement proceeds.
- [ ] Restart skips obsolete evening warnings and resumes eligible pending work without claiming exactly-once external delivery. Deterministic tests assert message facts and durable delivery state rather than LLM phrasing.
- [ ] Retain operator-observed device delivery evidence for a real reminder after the token/chat gate is satisfied. Until then mark connected delivery BLOCKED/NOT VERIFIED; the full fresh project suite still must finish with its final summary and exit 0 for the bounded adapter tests.
