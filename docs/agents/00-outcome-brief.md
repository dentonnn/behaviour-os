# Behaviour OS — outcome brief (Stage 0)

Date: 2026-11-18, revised same day after Denton's steering. Owner: Hermes, for Denton.
Status: active.

Source intent — Denton, 2026-11-18: "I want to revis[e] the concept from start to
finish and actually build a MVP for myself to use", built "with the new agent orchestra
workflow", in the sequence "thorough grill, then prototype then build". Grounded in two
prior sources, both read-only:

1. The 2025 concept notes (vault):
   `Master/01-PROJECTS/Inactive - Projects/Behaviour-OS/Behaviour OS.md` and
   `.../Behaviour OS MVP.md` — the solo, prediction-first "behavioural change OS".
2. The 2025 build attempt: `~/repos/habits accountability v1` — "Accountable Health
   Pods", the social pods + crypto-escrow take. Scaffold only; inspection evidence in
   the decisions record.

## Outcome (current)

Revive Behaviour OS: revise the concept from start to finish, then prototype, then
build an MVP that Denton actually uses himself daily — carried end-to-end by the Agent
Orchestra Workflow v3 (shape -> Gate A -> build -> independent review -> two verdicts
-> Gate B, no manual message-relaying by Denton).

## MVP pillars (confirmed by Denton, 2026-11-18)

1. Wearable data integration — real ingestion from his daily device.
2. A micro-stakes platform.
3. Conditional logic that links wearable data outcomes to stake conditions.

Not named by Denton and therefore out of the MVP core (ruling D4): the predictive/AI
nudge layer; pods/social features (the old project's scope); photo accountability.

## Audience / users

Denton himself, as the daily user. No external users in the MVP; nothing here is
client-, investor- or Jackson-facing.

## Standing

Personal venture (D1, confirmed). Not ABIG work; ABIG rules do not apply to this repo.

## Non-goals for the MVP

- Other users, pods, friend discovery, social feeds — unless Denton reinstates them.
- Prediction/AI nudges (ruling D4).
- No ABIG anything; the vault stays read-only.
- Production hosting for others; real payment rails only per the money decision.

## Acceptance

PENDING — finalized after the Stage-1 grill and the concept revision. The withdrawn
draft acceptance (Telegram tracer slice, manual data, mock stakes) is superseded by
Denton's steering and survives only in git history.

The MVP acceptance will at minimum observe:

- A1: Denton's real device data flows in without manual friction — a real ingestion
  path, not mock data (the old project's fatal shortcut).
- A2: at least one stake contract executes end-to-end: the conditional logic evaluates
  a real day's outcome and the stake consequence follows automatically.
- A3: he uses it daily for a continuous stretch (target >= 2 weeks) with the system,
  not goodwill, enforcing consequences.
- A4: two-verdict review per AGENTS.md before any acceptance claim.

## Authority / risk envelope

- Tier for implementation work: R1 default; R2 the moment real payment rails or any
  non-Denton data appear.
- Reserved acts (Denton only, every case): remote push, deploy, publish, external
  service accounts or spend, real payment integration, collecting any other person's
  data.
- Spend: none new so far; existing subscriptions only. Any external account (wearable
  API, payment provider, Telegram bot token) needs his explicit go-ahead when reached.
- Prototype rule (Workflow v3 / work-orchestration): bounded, separately located,
  throwaway prototype to settle experience-defining choices; originals and rejected
  candidates preserved.

## Open items

- Denton's review of concept revision v1 (02-concept-revision-v1.md).
- Spike results recorded (03-spike-results-20261118.md): COROS MCP PARTIAL —
  one-time OAuth login pending; escrow skeleton VALIDATED on local anvil, real
  Base Sepolia blocked on settler funding.
- Operator steps, in order: (1) COROS login — in the spike directory run
  `opencode mcp auth coros`, complete the browser login; (2) at build time, fund
  a dedicated throwaway settler key with Base Sepolia ETH; (3) Telegram bot token
  when nudges are wired.
- After the COROS login: capture the live queryDailyHealthData fixture, then
  dispatch the Stage-2 spec through the Codex lead (spec decision points: void
  semantics, pull-payments, multi-round escrow, MCP token lifecycle).
- Contract work is R2 (D8): SEAL + secure-contract procedures at design; mainnet
  reserved.
