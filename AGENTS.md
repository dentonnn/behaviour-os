# AGENTS.md — Behaviour OS

Project standing: Denton's personal venture, revived 2026-11-18. This is NOT an
ABIG/AutoX/gAU project: no ABIG audience, no Jackson reporting, no ABIG brand, brand
kits or disclosure rules apply. Do not import ABIG-internal context into this repo.

Governing workflow: "Agent Orchestra — Workflow v3" at
`/Users/dentonsmacbookair/Documents/Obsidian Vault/Master/01-PROJECTS/Software Factory/Hermes Orchestration/Agent Orchestra — Workflow v3.md`.
Stage states (READY -> RUNNING -> REVIEW -> READY-TO-INTEGRATE / BLOCKED), rulings,
review lenses, the two-verdict rule and Gate A/Gate B follow that document. The task
record lives in `docs/agents/`.

## Authority rules for this repo

- Reserved acts (Denton only, in every case): push to any remote, deployment,
  publication, external service accounts or spend, real payment processing, collecting
  any other person's data.
- No auto-merge opt-in. This repo is NOT opted in to R0 delegated integration; every
  integration returns a recommendation for Denton. Unset tier means R1.
- Real money/stakes and any non-Denton user data are R2 subjects. Current slices use
  mock stakes and Denton-as-only-user data kept local.
- The Obsidian vault is read-only for this project's agents: source notes may be read,
  never written.

## Working rules

- Entry point for any worker: read `docs/agents/00-outcome-brief.md` first, then
  `docs/agents/01-concepts-decisions.md`, then your task packet. Do not re-derive the
  outcome from the 2025 vault notes; the dated record governs.
- The 2025 notes contain unsourced market figures. Never carry them into specs, code
  comments or future-facing documents as fact (see the concept-reconciliation section
  of the decisions record).
- Every ordinary ambiguity you resolve gets recorded as: `Ruling: what — why — cost if
  wrong.` A ruling cannot expand scope, spend, risk tier or permissions.
- Tests: the project suite must actually run and exit 0; a green-looking log without
  final summary is not a pass.

## Current phase (2026-11-18)

Stage 1: grill round 3 (expected final round). Settled so far: daily steps; COROS MCP
primary ingestion + manual fallback (Health Connect phase 2); agent-first interface via
an MCP tool server with Telegram nudges; real crypto escrow on Base Sepolia from day
one (R2; SEAL frameworks + secure-contract procedures apply; testnet deploys in scope,
mainnet reserved); daily threshold + never-miss-twice; forfeit pot recycled as
rewards/unlocks; office Dell hosts the engine. Open: missing-data policy, prototype
order. Next: concept revision, then prototype, then build. The 2025 "Accountable
Health Pods" repo is read-only reference (ruling D5). No code yet.
