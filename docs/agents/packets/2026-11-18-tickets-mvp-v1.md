# BOS-TICKETS-001 — decompose the accepted spec into tracer-bullet tickets (2026-11-18)

```yaml
role: codex_project_lead — ticket decomposition (Stage 3)
parent_role: hermes (orchestrator; Hermes owns risk-tier ratification)
execution_route: mac-interactive
task_id: BOS-TICKETS-001-20261118
model_policy:
  selected: GPT-6.1 Sol
  allowed_pool: [GPT-6.1 Sol, GPT-6 Astra]
  note: >
    Settled by coordinator-verified machine evidence (same basis as BOS-SPEC-001):
    ~/.codex/config.toml sets model = "gpt-6.1-sol"; the launch passes
    -m gpt-6.1-sol explicitly and an invalid identifier aborts at startup.
    Do NOT re-verify the model from inside the sandbox; proceed with the assignment.
scope_and_candidate: ticket files only, under docs/agents/tickets/mvp-v1/, on a new
  branch docs/tickets-mvp-v1 created from CURRENT main (never commit to main; no
  push; no PR; no code; do not modify any other file)
risk_tier: R1 (documentation artifact)
required_skills: to-tickets (delivered inline below — honor it)
allowed_skills: [to-tickets]
communication: coordinator file-readback — the coordinator waits on this background
  job, reads the tickets and your final summary, and verifies the branch state itself
budget_and_stop_conditions: 60 minutes active work. TICKETS ONLY. Something the spec
  leaves genuinely undecidable? Name it in the ticket as a dependency/gate rather
  than inventing scope.
```

## Inputs (read-only, absolute paths)

- `/Users/dentonsmacbookair/repos/behaviour-os/AGENTS.md`
- `/Users/dentonsmacbookair/repos/behaviour-os/docs/agents/10-spec-mvp-v1.md` — the
  ACCEPTED implementation contract (D22); its build-dependency-order section governs
  sequencing
- `/Users/dentonsmacbookair/repos/behaviour-os/docs/agents/01-concepts-decisions.md`
  (D1–D22)
- `/Users/dentonsmacbookair/repos/behaviour-os/docs/agents/03-spike-results-20261118.md`

## Delivered procedure — to-tickets (pinned delivery; the skill cannot be natively
invoked)

Break the work into **tracer-bullet vertical slices**:

- each slice cuts a narrow but COMPLETE path through every layer it touches and is
  demoable/verifiable on its own;
- each fits in a single fresh context window;
- each ticket declares its **blocking edges** (the tickets that must complete
  first); the frontier = tickets with no blockers;
- one ticket per file, numbered in dependency order, using this template:

```
# <NN>: <Ticket title>

**What to build:** the end-to-end behaviour from the user's perspective, not a
layer-by-layer implementation list.

**Blocked by:** the numbers/titles of gating tickets, or "None (can start
immediately)". Operator/evidence dependencies are named as gates explicitly.

**Status:** ready-for-agent

- [ ] Acceptance criterion 1 (observable — a test, a journey, a captured output)
- [ ] Acceptance criterion 2
```

No file paths or code snippets except decision-rich prototype fragments (the escrow
skeleton counts). Workflow adaptation: the skill's "quiz the user" step is replaced
by coordinator review — do NOT wait for or request user input; produce the breakdown
and stop. Do NOT close or modify any parent record.

## Ticket constraints (from the accepted spec)

- Follow the spec's build dependency order as the backbone: (1) engine skeleton with
  injected clock, real SQLite, fake COROS/chain/notifier ports, and MCP
  command-boundary tests; (2) COROS adapter + fixture-pinned parser — the observed
  fixture capture is ALREADY IN FLIGHT by the coordinator (a separate worker), so
  that ticket depends on the fixture landing, not on creating it; (3) the
  multi-round pull-claim vault (Foundry + local-anvil engine walkthrough; spike 002 is
  prior art, never product code); (4) real Base Sepolia wiring — BLOCKED by operator
  settler funding AND the required SEAL/secure-contract review before any
  public-chain deployment: represent these as explicit gates; (5) Telegram reminder
  wiring — blocked on the operator-provided bot token; (6) Dell unattended operation,
  restart recovery, and the 14-day self-use evidence journey, last.
- Each ticket states a PROPOSED risk tier with a one-line basis, using: R0 =
  behaviour-preserving docs/tests only; R1 = business logic, data shapes, user-visible
  behaviour; R2 = anything touching the contract, wallet, keys, signing, settlement,
  deployment or public-chain paths. Unset means R1. The orchestrator ratifies tiers at
  Gate A; you may never lower a tier to make a ticket lighter.
- OPEN items O1 (fixture/freshness) and O2 (Dell unattended OAuth) become ticket-level
  evidence gates where relevant — do not convert them into new product scope.
- Acceptance criteria must be observable and tie back to the spec's seam table; no
  criterion may claim acceptance for operator-only evidence (browser OAuth, funding,
  on-device delivery, host uptime).

## Return

Final message: branch name, commit hash, ticket count, the frontier ticket(s) that
can start immediately, and a one-line-per-ticket tier proposal summary. Stop there —
Gate A readiness review and build dispatch are separate later stages.
