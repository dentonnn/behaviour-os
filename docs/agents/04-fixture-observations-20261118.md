# Behaviour OS — COROS fixture observations (2026-11-18)

Fixture captured live via the authenticated `coros_queryDailyHealthData {days:7}`
call (task BOS-FIXTURE-001-r2). Raw response and full observations are retained in
the orchestration workspace — they contain Denton's personal health data and are
never committed to this repository:
`/Users/dentonsmacbookair/Projects/Hermes Orchestration/work/behaviour-os-spikes-20261118/spikes/001-coros-mcp-steps/fixture/`
(`queryDailyHealthData-days7-20261118.json`, `tools-list-20261118.json`,
`OBSERVATIONS.md`).

This record carries FORMAT facts only. It resolves the field-mapping half of spec
OPEN item O1; the freshness half remains open (see below). Ticket 03's parser
contract is pinned to these observations, not to catalogue prose.

## Response format (observed)

1. **The response is plain prose text, not JSON.** One flat string, optional header
   line, optional note line, then `--- yyyyMMdd ---` day blocks. Any JSON-based
   parser fails; a segment/regex parser is required.
2. Per-day fields: `Steps` (comma thousands separator), `Calories ... kcal`,
   `Exercise` in TWO formats (`N min` and `Hh Mmin`), optional `Floors`, optional
   `Stress: Avg N` on its own line. Field presence is not guaranteed beyond
   Steps/Calories/Exercise; parse per-block, tolerating absence.
3. `Steps` is always present in emitted blocks, including explicit zero days.
4. Dates are compact `yyyyMMdd`, no timezone token, no offset, no time.

## Zero vs missing (observed, critical)

A zero day is an emitted block with `Steps: 0`. A missing day is an ABSENT block
(observed: one date inside the 7-day window had no block at all). The parser must
materialize the expected 7-date window itself, join observed blocks onto it, and
mark non-emitted dates as `missing` — never inferring "no data" from a zero value
or "zero" from absence. The engine's VOID-on-missing-data rule (D15) keys off
this distinction.

## Freshness (observed absence)

There is NO sync timestamp, `updated_at`, device id or completeness marker anywhere
in the response. Today's all-zero block is indistinguishable from an unsynced
today. Consequence: the spec's conservative rule stands — automatic
wearable-derived MISS stays disabled until freshness can be resolved by other
means (e.g. a device/sync signal from another tool such as `coros_queryDevices`,
which exists in the 27-tool catalogue but was not exercised). The O1 freshness
gate remains OPEN with a named next probe.

## Data-quality outlier (RESOLVED by Denton, 2026-11-18)

One day in the captured window was internally consistent (steps/calories/exercise/
floors all ~8x a plausible ordinary day) but flagged as implausible. Denton
confirmed it was the **TransLantau 50** race day — genuine recorded data, not an
aggregation artefact. Consequence: the COROS daily pipeline is trustworthy even at
extreme values; the engine consumes recorded truth as-is (already the contract),
and no v1 anomaly handling is required. Extreme-value tolerance still belongs to
future rule versions if ever needed.

## Disposition

- Field mapping half of O1: RESOLVED (pinned to observed evidence).
- Freshness half of O1: OPEN — named next probe: exercise the device/sync tool
  for a staleness signal before enabling automatic wearable-derived MISS.
- O2 (Dell unattended OAuth): unchanged, exercised at ticket 09.
- Fixture files are throwaway-adjacent reference evidence: local, private,
  never committed, superseded by the next capture if the COROS response format
  changes (parser version field guards this).
