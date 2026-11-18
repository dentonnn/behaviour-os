# 02: Carry commitments and pending consequences across days and restarts

**What to build:** Denton can follow multiple days through the same MCP interface, see the correct next stake quote, and restart without losing or duplicating a daily consequence. Persist scheduled work and effect intents before fake external attempts; keep behavioural outcomes independent of settlement and reminder failures.

**Blocked by:** 01 — Commit, check in and close one day through MCP.

**Status:** ready-for-agent

**PROPOSED risk tier:** R1 — multi-day policy, durable scheduling and typed command behaviour with fake external effects; Hermes ratifies at Gate A.

- [ ] The engine/SQLite seam shows HIT extending the streak and clearing doubling, MISS resetting the streak and setting 2×, VOID preserving both, MISS→VOID→MISS retaining 2×, and consecutive misses never compounding beyond 2×. Unfunded days retain their behavioural streak effects and coverage warning.
- [ ] Through actual MCP place_stake requests against the fake chain port, Denton receives an exact integer-wei quote and unsigned intent only for an eligible same-day round before cutoff, after the preceding evaluation fixes the multiplier. Unsigned, rejected and pending deposits never appear funded; wrong amounts are an explicit mismatch with reconciliation/recorded VOID refund intent when inadmissible, and late funding shows its actual time.
- [ ] Actual MCP settle and claim requests expose typed queued/submitted/uncertain/confirmed/failed and outstanding-claim states from the fake port. Open-day settlement, caller-chosen outcomes, absent funded rounds, arbitrary payees and generic signing requests are rejected. These tests prove command restrictions, not real transaction execution.
- [ ] Durable work schedules 15-minute ingestion, a final pre-midnight poll, 20:00 reminders and midnight evaluation without an agent conversation. Duplicate due jobs create one evaluation and one intent per operation key; pending settlement never recalculates the result or blocks the next multiplier.
- [ ] Restart/catch-up tests reconcile fake chain actions first, process elapsed dates in order using only pre-cutoff evidence, produce VOID when evidence is absent, resume existing effects and skip obsolete reminders. Crashes between intent persistence and external attempt do not duplicate consequences.
- [ ] Database failure and clock misconfiguration surface as operational blockers without creating a replacement ledger. The full fresh project suite finishes with its summary and exits 0, including engine, MCP and scheduler seams.
