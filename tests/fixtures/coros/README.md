# COROS fixture — synthetic, format-faithful

`queryDailyHealthData-synthetic-7day.txt` is a SYNTHETIC twin of the real
seven-day `coros_queryDailyHealthData` response captured 2026-11-18 (BOS-FIXTURE-001-r2).

- Preserved (format facts, per the privacy ruling in
  `docs/agents/01-concepts-decisions.md`): overall plain-prose text shape; the
  two header lines (summary + wake-up-day note); `--- yyyyMMdd ---` day blocks;
  pipe-separated key/value lines; comma thousands separators; BOTH exercise
  formats (`N min` and `Nh Nmin`); optionality of `Floors` and `Stress`; a
  present-but-zero day (explicit zeros, not missing); a low-single-digit steps
  day; an absent day within the 7-day window (six blocks for "last 7 days");
  no trailing blank line.
- Replaced: every numeric value (steps, kcal, exercise, floors, stress, HR,
  HRV) and all dates (shifted to 2026-03). No real personal values appear here.
- The real capture (with real values) stays in the orchestration workspace
  (`~/Projects/Hermes Orchestration/work/behaviour-os-spikes-20261118/.../fixture/`)
  and is never committed. Its observed format facts are recorded in
  `docs/agents/04-fixture-observations-20261118.md`.
- Gate status: O1 (operator comparison of parsed values against Denton's COROS
  view) is NOT passed by anything in this file; it uses the real capture.
