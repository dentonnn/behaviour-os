# Behaviour OS — concepts and decisions (Stage 1)

Date: 2026-11-18. Owner: Hermes. Revision 3 — grill rounds 1-2 incorporated.

How this record works: Denton's direct answers govern. Where he has not answered,
recorded rulings apply and can be overturned by reply in chat at the cost named.

## Decisions

- **D1 — standing: CONFIRMED by Denton, 2026-11-18.** Personal project; "actually
  build a MVP for myself to use". Not ABIG work; no ABIG audience, disclosure or
  reporting rules apply.

- **D2 — first deliverable: SUPERSEDED by Denton's steering, 2026-11-18.** In force:
  revise the concept from start to finish, then prototype, then build. The earlier
  "tracer slice, concept refresh folded into the spec" ruling is withdrawn; no rework
  cost — nothing was built on it.

- **D3 — MVP shape: SUPERSEDED by Denton's steering, 2026-11-18.** The first stretch
  targets his named pillars: wearable data integration + micro-stakes platform +
  conditional logic linking wearable data outcomes to stake conditions. The earlier
  "manual/seeded data + mock stakes first" default is withdrawn.

> Ruling D4 — predictive/AI layer: out of the MVP core. — Basis: Denton's pillar list
> names ingestion, stakes and conditional logic; prediction was the 2025 notes'
> differentiator but was not named in the revival. — Cost if wrong: a pattern-analysis
> phase is added later; the data model keeps daily observations queryable so nothing
> blocks it.

> Ruling D5 — the old build: preserved read-only as reference; fresh build in this
> repo. — Basis: `~/repos/habits accountability v1` is "Accountable Health Pods", a
> Next.js 14 scaffold (Aug–Sep 2025) of ~988 lines: landing page, a dashboard running
> on `lib/mock-data.ts`, generated Supabase types; no git history, no tests, no
> working auth/health/stake integrations (its own CLAUDE.md says "may be partially
> implemented"). — Cost if wrong: if Denton wants salvage, the schema
> (`types/database.ts`) and design intent port over; nothing else is worth
> transplanting. The original stays byte-untouched in place.

## Grill round 1 — settled by Denton, 2026-11-18

- **D6 — first behaviour: daily steps** (confirmed).

- **D7 — data source: Android Health Connect + COROS MCP** (Denton's answer), with
  Apple/Strava/Garmin as later integrations. Discovery (2026-11-18): the COROS MCP is
  a hosted remote endpoint `https://mcpcn.coros.com/mcp` (COROS Wearables Inc.),
  currently configured in `~/.claude.json` and present in
  `~/.codex/config.toml.before-cloudflare-20261106-164427.bak`; it is ABSENT from the
  current `~/.codex/config.toml` and must be re-added at build time. Denton says he
  already confirmed it works. Catalog text advertises activity/lap detail, sleep,
  heart rate and HRV; exact daily-steps coverage is to be verified against the live
  endpoint at build time.

- **D8 — stakes: real crypto escrow on testnet from day one** (Denton's answer;
  supersedes the tracked-ledger recommendation). Consequences: all contract work is
  R2 — full lens set, fresh review, recorded human review before integration (repo
  already has no auto-merge opt-in). Testnet contract deployment is in-scope build
  work (play money, reversible, reviewed); mainnet deployment, real funds and real
  payments remain reserved acts. Required procedural inputs at contract design:
  `seal-frameworks` (live retrieval from frameworks.securityalliance.org) and
  `develop-secure-contracts`. Oracle reality: the contract cannot read
  Health Connect/COROS data — the deterministic engine evaluates outcomes off-chain
  and settles on-chain under an authorized settler key; n=1 self-use makes that
  trust model acceptable, and it is stated, not hidden.

- **D9 — conditional logic v1: daily threshold + never-miss-twice** (recommendation
  accepted): hit target by midnight or forfeit; after a miss, the next day's miss
  costs double.

## Grill round 2 — settled by Denton, 2026-11-18

- **D10 — interface: agent-first, CONFIRMED by implication.** Hermes recommended
  agent-first (2026-11-18): the Behaviour OS engine is deterministic code surfaced
  through an MCP tool server; Denton converses via his existing agent stack; Telegram
  carries the nudges; a web dashboard is deferred until the core loop is proven.
  Rationale: the 2025 build died spending its effort on a Next.js scaffold and never
  reached the accountability core; enforcement must be deterministic code regardless
  of surface; Denton is agent-native. Denton answered round 2 assuming agent
  operation ("perhaps the agent can have its own wallet access") and raised no
  objection — recorded as confirmed; explicit veto still possible.

- **D11 — chain and wallets: Base Sepolia; deposits from a Denton-controlled wallet
  (Rabby / Ambire).** His open idea: the agent having its own wallet access
  ("metamask agents"). Recorded design direction: v1 settler = a generated key held
  on the host (testnet play money, stored server-side); agent-owned wallets via
  MetaMask's agent/delegation tooling = a phase-2 upgrade path, to be verified by
  exact name and capability at concept/spec time — not assumed from memory.

- **D12 — ingestion v1: COROS MCP primary + manual check-in fallback; Health Connect
  phase 2** (confirmed). Verification gates carried from D7 (daily-steps coverage of
  the live MCP endpoint; auth path).

- **D13 — host: the office Dell (denton_pc, 24/7 tailnet host).** The engine daemon
  and settler key run there (confirmed). Mac-hosted operation is fallback-only
  (sleeps); cloud deferred (spend).

- **D14 — forfeits ("the honey"): accumulate in a pot, returned as extra rewards or
  unlocks** (Denton's design). Implication: the escrow contract needs pot accounting
  plus parameterized reward/refund rules. Honest v1 note: on testnet with n=1 the
  money sting is symbolic (play money returning to him at milestones); the mechanism
  is built for community-scale positive-sum later — the 2025 notes' success-aligned
  economics intent, not a failure-funded revenue model.

## Frontier after round 2 — CLOSED in round 3

## Grill round 3 — settled by Denton, 2026-11-18; grill CLOSED

- **D15 — missing-data policy: VOID** (recommendation accepted). A day with absent
  COROS data at evaluation is void — no stake consequence; manual check-in accepted
  until midnight as fallback. The engine never forfeits on infrastructure failure
  (the failure that killed Pact, per the 2025 notes' own post-mortem). Gameable at
  n=1; the only person harmed by gaming it is the user.

- **D16 — prototype order** (recommendation accepted): two throwaway spikes before
  the real build — spike 1: live COROS MCP steps pull through the agent stack (auth
  path, steps coverage); spike 2: escrow-settle contract skeleton on Base Sepolia
  (deposit -> off-chain evaluation -> settle). Results feed the spec; neither becomes
  product code.

Frontier empty: D1-D16 settled, nothing left silently assumed. Concept revision v1
delivered for Denton's review (`02-concept-revision-v1.md`).

## Spec refinements — 2026-11-18 (Denton: "refine those decisions before implementation")

> Ruling D17 — void semantics: REFUND. A void day returns the stake to the depositor,
> with the VOID outcome recorded distinctly by event/getter. Streak treats a void day
> as neutral — neither broken nor extended. — Basis: hold-until-reopen adds a
> reopen/second-settle path and stranded-funds risk for zero behavioural value at
> n=1; the ledger, not the contract balance, carries the distinction. — Cost if
> wrong: the vault claim model supports delayed payee resolution; switching to
> hold-void is additive.

> Ruling D18 — payments: PULL, not push. Settle records a payee claim; funds are
> withdrawn by the payee, and at n=1 the engine auto-claims for Denton's wallet so
> the UX is unchanged. — Basis: the spike proved a reverting payee bricks push
> settlement; pull removes that failure class entirely; community scale needs a
> claim sweep anyway. — Cost if wrong: none material at n=1.

> Ruling D19 — multi-round escrow: ONE vault contract with round nonces —
> deposit(round) -> settle(round, outcome) — not one contract per day. — Basis:
> daily rounds for years would mean hundreds of deployments under the
> one-stake-per-contract model; a nonce'd vault keeps one address and per-round
> on-chain history, while never-miss-twice amounts stay engine-side (the deposit
> amount varies per day; the contract only ever moves what that round deposited). —
> Cost if wrong: a factory/per-round-contract migration is a known pattern; state
> design is already adjacent.

## Post-review acceptance — 2026-11-18

- **D20 — concept revision v1 ACCEPTED by Denton** (chat, 2026-11-18: "ok - lets
  continue" after the document was opened for his review). The concept doc's status
  line is updated accordingly. Still pending at the time: the one-time COROS OAuth
  login — RESOLVED the same evening (token present, `opencode mcp list` shows
  connected).

- **D21 — O3 settled: the reward rule.** A 7-day hit streak unlocks half the
  then-available pot (Denton, 2026-11-18: "go with your recommendation"). The rule
  is snapshotted/versioned like every other commitment; live reward allocation
  stays disabled until the rule is configured at build time; no other unlock
  exists in v1.

- **D22 — spec v1 accepted as the implementation contract.** Denton engaged the
  five sanity-check items and settled the only open decision (O3 -> D21); the
  Hermes ratifications (stack, bounded 2x doubling, funding-coordination,
  fixed-payee claims) drew no objection. O1 (COROS payload/freshness) and O2
  (Dell unattended OAuth) remain evidence gates at build time, not decisions.
  The spec branch `docs/spec-mvp-v1` (f1172fa) merges to main on acceptance.

- **D23 — ticket decomposition accepted; tiers RATIFIED.** Ten tracer-bullet tickets
  (branch `docs/tickets-mvp-v1`, 3994ad0) reviewed by Hermes against the spec:
  vertical slices, correct blocking edges, operator/evidence gates explicit, D21
  folded into ticket 05 (seven-day half-pot unlock; integer-division odd-wei ruling
  accepted). Tiers ratified as proposed: 01-02 R1; 03-10 R2 (credential,
  personal-data, contract, signing, public-chain and host-operation subjects — the
  conservative reading stands). After 02, tickets 03 and 04 may run in parallel
  within the two-writer limit; ticket 03 additionally gates on the in-flight
  fixture. Route ruling: each ticket is one self-contained packet, so the direct
  small-task route (Hermes -> OpenCode worker -> fresh Codex review) applies per
  ticket; the repo's docs/agents record carries project state.

- **D24 — continuous-execution route: the Linux home machine.** Denton authorized
  (2026-11-18): the GitHub private remote and Linear mirroring proceed, and the
  ticket queue's continuous execution host is the Linux machine
  `denton-linux-m720q` (Herdr core `m720q`, Tailscale 100.78.49.33). Verified this
  session: Ubuntu, Python 3.14.4, OpenCode 1.19.6, git/node/gh present, 14 GB RAM,
  ~185 GB free, up 15h, load ~0; no codex CLI (not needed for the OpenCode worker
  route). Standing rule from the same message: **Windows WSL is never a default
  execution route anywhere in the workflow**; the Windows box keeps its existing
  nightly jobs only. Sequencing: BOS issues stay OUT of "Ready for Agent" until
  the Linux runner (or an explicitly confirmed interim host) owns pickup, so the
  Windows 22:00 crew cannot grab the queue by accident.

- **D25 — ticket 01 integrated (Gate B receipt).** Merge approved by Denton (chat,
  2026-11-18: "merge"). main @ 891349a merges `ticket/01-manual-daily-loop`
  (e142146); pushed to origin and verified by readback. Record: tier R1 assigned by
  Hermes (D23); verdict pair PASS/PASS from the fresh round-2 reviewer (lenses
  L1+L3 over repair delta e672ec9..e142146; round-1 review L1+L3+spec-compliance
  base); suite `pytest -q` = 32 passed, exit 0 — verified independently by
  builder, coordinator, and both fresh reviewers; destination main + private
  remote `dentonnn/behaviour-os`, authorized by Denton (D24 + explicit merge word).
  Non-blocking latent item carried forward: legacy-timestamp normalization +
  mixed-format regression before any pre-fix database reuse (home: ticket 06).

- **D26 — ticket 02 integrated (Gate B receipt).** Approved by Denton (chat,
  2026-11-19: "great" + instruction to unlock the queue and dispatch 03/04,
  which presupposes the merge; interpretation stated openly to Denton). main @
  84b0169 merges `ticket/02-multiday` (f5495f5); pushed to origin. Record: tier
  R1 assigned by Hermes (D23); review cycle r1–r5 (fresh reviewer each round):
  r1 five reproduced blockers (incl. double-settlement) → repaired; r2 5/5
  closed, fix-introduced manual/auto claim race → repaired (operation-lock
  serialization); r3 implementation CLOSED, regression flaky → deterministic
  rewrite; r4 silent-timeout false-pass → loud timeouts; r5 all false-pass
  paths audited closed (8 wait sites), residual finding — non-daemon test
  workers can hang process exit IF the engine deadlocks — classified by Hermes
  as non-blocking improvement (no false verdict possible, no production
  defect), home: next test-infrastructure touch. Effective verdict pair
  PASS/PASS under that ruling; suite 77 tests exit 0 verified by builder,
  coordinator and five fresh reviewers.

- **D27 — queue unlocked (Denton, 2026-11-19: "unlock those linear tickets, and
  delegate to the workers on the linux machine the run the same process").**
  Releases D24's sequencing hold: BOS-03/BOS-04 → "Ready for Agent"; the Linux
  runner owns queue pickup. The Linear write hold from the AutoX mirror issue
  is released by this instruction (mirror risk accepted by Denton pending his
  integration scope check); coordinator verifies mirror state after writes and
  reports. O2 outlier gate resolved by Denton (2026-11-18: the 74,218-step day
  was the TransLantau 50 — real data, legitimate outlier). O1 freshness gate
  remains open pending the queryDevices probe; ticket 03 ships with
  freshness-gated automatic MISS disabled until O1 lands. Tickets 03 and 04
  dispatch in parallel to the Linux host; 04 requires the SEAL design gate
  (live retrieval, cited) before build.

  - **D28 — ticket 03 integrated (Gate B receipt).** Denton's word: "merge,
  push" (chat, 2026-11-19). main @ dda06d2 merges
  `ticket/03-coros-observed-adapter` (9415009). Review cycle r1–r5, fresh
  reviewer each round: r1 six reproduced blockers (incl. CONNECTED overwrite
  of DISCONNECTED; post-midnight receipt admitted to settlement) →
  repaired; r2 three (diagnosis: literal-repro fixes instead of
  class-general — task revised) → repaired; r3 two (reconnect auth
  boundary; clean-Steps preservation) → repaired; r4 one (reconnect
  bypassing `_write_state`) → repaired; r5 PASS/PASS with RED verified at
  base, sole-source authority confirmed, tests append-only. Suite 149
  tests exit 0 verified by builder, coordinator and fresh reviewers. O1
  watch-sync freshness and O2 unattended host OAuth remain BLOCKED — live
  ingestion stays operator-gated by design.

  - **D29 — ticket 04 integrated (Gate B receipt).** Same word. main @
  48ffd5b merges `ticket/04-local-multiround-vault` (f983a8d) after
  resolving a `.gitignore` union conflict (Foundry artifacts + ignore
  families; no code conflict). Review r1 two blockers (logical claim replay
  consuming a second round's credit; deposit test racing mining) →
  repaired; r2 one (in-flight/unmined replay double-send) → repaired with
  the class-general `_replay_guard`; r3 PASS/PASS incl. FAILED-retry
  honesty verified against real status-0 receipts and the dropped-tx state
  judged visible/typed/non-blocking with reasoning. SEAL design gate
  applied live (invariant fuzzing 4096 calls, Slither clean, OpenZeppelin
  library-first). Dropped-tx bounded recovery homed to tickets 06/07.
  Merged-main verification after the resolved conflict, coordinator-run:
  forge 25 tests (4 invariants) + pytest 166, both exit 0.

- **D31 — ticket 06 incremental repair SUSPENDED; architectural decision
  requested from Denton (2026-11-20, ~05:00 HKT).** State: 27 findings
  over six rounds; rounds 1-4 converged (6→5→4→4) but rounds 5-6
  REVERSED (6→7) — each fix in the reorg/re-mine × write-once subsystem
  now generates as many new boundaries as it closes, and all seven r6
  findings are scattered decision sites disagreeing (a restore path
  skipping canonical checks; stale writers overwriting newer
  confirmations; timeouts erasing preserved payloads; an MCP view hiding
  operator stops; conflicting hash identity). Per the standing
  commitment, the consolidation refactor — one evidence-in/decision-out
  function for every action-state decision, with the 324-cell matrix
  executed against it — goes to Denton as a flagged decision, not a
  dispatch. Options prepared: (A) the consolidation refactor
  (coordinator recommendation); (B) one more incremental round (the
  data says it thrashes); (C) accept the current state as
  local-anvil-MVP-good-enough with the seven findings documented as
  limitations, wire the launcher, and let real usage drive the
  hardening. Ticket 05 remains at Gate B (PASS/PASS @ d464020) awaiting
  Denton's merge word — unaffected by this decision. Review-hygiene
  lesson recorded: review worktrees must be cleaned of prior reviewer
  artifacts (a reviewer disclosed inherited notes tainting its own
  fresh-context claim); the filter-sensitivity drift lesson also
  recorded.

- **D32 — ticket 05 integrated (Gate B receipt).** Denton's word: "ticket 5
  - merge" (chat, 2026-11-20). main @ 6691432 merges
  `ticket/05-seven-day-reward` (d464020) — clean merge, no conflicts;
  pushed and verified by readback. Review cycle r1–r6 (fresh reviewer each
  round, r5 corroborated by two independent reviewers): findings 6→3→2→1→1→0,
  closed by two structural specification upgrades — the complete replay
  STATE TABLE (r4) and the WRITE-ONCE clause with `_remember` as sole
  writer under a state lock (r5, corroborated). Suites verified by builder,
  coordinator and fresh reviewers; merged-main fresh run by coordinator:
  forge 26 (4 invariants) + pytest 252, both exit 0. First-milestone-only
  scope (repeat cadence DISABLED, typed) per the build ruling — the
  repeat-cadence operator decision remains open.

- **D33 — ticket 06 Option A authorized (Denton, chat 2026-11-20: "ticket 6
  - option A").** The consolidation refactor proceeds: one
  evidence-in/decision-out core function for every action-state decision,
  the 324-cell matrix executed against it, and the seven r6 findings as
  its first test suite. Per the D31 flag: this is a mid-flight rewrite of
  the decision layer, explicitly authorized. The full corpus (clauses
  1–8, write-once, the exception table) is the binding specification;
  behavior is preserved where the spec is met and fixed where the seven
  findings demand. All existing regressions (633 pytest / forge) must stay
  green.

- **D34 — the replay-guidance ruling (coordinator, 2026-11-20).** The
  replay contract governs the recorded OUTCOME: a same-ID settle/claim
  replay returns the recorded outcome verbatim — idempotency, one
  consequence, inviolable. Guidance and `recovery_state` are DERIVED
  views, not recorded payload: every response, including a replayed
  one, derives its guidance from the CURRENT record state at response
  time (a later operator-review annotation must surface even in a
  replay response). A cached stale guidance is a presentation defect,
  never an idempotency feature. Consistent with the corpus's own
  distinction (write-once payloads vs derived views) and the r10
  annotation semantics. Also recorded: the r14 reviewer honestly
  disclosed inherited prior-reviewer notes (the worktree .venv was not
- **D35 — ticket 06 Gate B reached (2026-11-20).** Review arc r1–r16: 27
  findings on scattered code over six rounds → D31 suspension → D33
  Option A (the consolidation) → the completed decision core (r7 found
  the entry-point gap; r8 closed it with a mechanical grep gate) →
  identity class closed via the bound-identity snapshot primitive
  (r9–r10) → operator-review annotations preserving write-once payloads
  (r10) → surfaces reconciled one seam at a time (r11–r15) → D34
  replay ruling → the claim replay closed (r15). Final verdict:
  cross-runtime reviewer (Linux OpenCode GLM 5.3 — the freshness
  requirement is structurally unsatisfiable on a long-lived review
  runtime whose session state becomes prior exposure; codex reviewers
  honestly BLOCKED themselves on it twice, and the final verdict went
  to a genuinely unexposed reviewer in a clean detached worktree at
  fc5fbcf): Technical PASS / Product PASS, all probes clean with
  self-generated evidence, RED re-verified in a throwaway worktree,
  zero adaptations, suites 1045 pytest + forge 23 twice consecutively,
  decision ready to integrate. Candidate `fc5fbcf` on
  `ticket/06-local-chain-recovery` holds for Denton's merge word.

- **D36 — ticket 06 integrated (Gate B receipt).** Denton's word:
  "merge and go" (chat, 2026-11-20). main @ ce76d1c merges
  `ticket/06-local-chain-recovery` (fc5fbcf) — clean merge, pushed and
  readback-verified. Coordinator fresh verification on merged main:
  forge 26 (4 invariants) + pytest 1045 passed / 390 skipped, both exit
  0. The MVP core (tickets 01–06) is complete on main: the daily loop,
  multiday consequences, trustworthy COROS ingestion, the verified
  vault, the seven-day reward, and hardened one-consequence recovery
  through a single decision core. Ticket 07 (Base Sepolia wiring
  preparation) dispatches immediately; operator gates (settler funding,
  deposit wallet, deployment, real signing) remain BLOCKED by design.

- **D30 — O1 freshness probe resolved (negative).** Coordinator probe
  2026-11-19 (live `coros_queryDevices` via the Mac's authenticated MCP;
  fixture `queryDevices-20261119.json` in the orchestration workspace,
  never committed): two bound devices, plain-prose format, NO
  sync/last-sync/freshness field — and the daily tool already confirmed
  none. Ruling: automatic wearable-derived MISS stays disabled in v1
  (ticket 03's freshness gate is already correct and permanent); manual
  check-in / manual-fallback remains the primary ingestion path. The only
  open half of O1 is the operator comparison of parsed values against
  Denton's COROS view. Probe hygiene note: the one-shot ran without an
  explicit model flag (defaulted) — task-verified, but the explicit-model
  rule stands.

## Concept reconciliation (dated 2026-11-18; the concept revision must honour this)

The 2025 notes are advisory/paste-through text with unsourced figures. Never carry as
fact: "94% success" (Forfeit), "78%" (StickK), "20% better outcomes", "25% higher
adherence", the Atlanta initiative's numbers, the $2.3M healthcare-savings figure,
revenue/pricing numbers ($29/month, 5% of stake volume). Keep as intent: one behaviour
first; pattern evidence transparent to the user; stakes with robust verification;
"never miss twice"-style recovery; privacy as a first-class constraint;
success-aligned (not failure-funded) economics. The notes' "why now (2025)" rationale
is stale in parts; nothing downstream depends on it.

## Prior art (inspection evidence, 2026-11-18)

Two 2025 takes on the same idea:

1. **Vault notes (read-only):** solo, prediction-first "behavioural change OS" — AI
   predicts slumps from wearable data and intervenes proactively; micro-stakes as one
   mechanism; Telegram bot MVP; lean metrics stack.
2. **Accountable Health Pods repo:** social, multi-user — friend pods, crypto escrow
   stakes via Commit.wtf, Privy embedded wallets, Supabase, Farcaster discovery,
   Google Fit + Apple Health (manual export), GPT-4o photo accountability, compliance
   scoring. Reached scaffold-with-mock-data only; never a working product.

Denton's revival deliberately sits between: personal-use, real ingestion, real stakes
with conditional logic — neither the speculative prediction platform nor the social
crypto pods.

## Method note

The first clarification form (D1–D3 defaults) timed out unanswered; Denton answered in
chat on 2026-11-18 with the steering above and asked to retry the form. The grill ran
as chat rounds instead (forms time out on his end): round 1 settled D6-D9, round 2
settled D10-D14. His answers reshape this record; open questions live in the outcome
brief.

## Workflow bookkeeping

- Orchestrator session: Hermes on glm-5.3 (provider opencode-go) — model switched by
  Denton from gpt-6.1-sol on 2026-11-18; role unchanged. Codex lead pool per Workflow
  v3 §1 is GPT-6.1 Sol / GPT-6 Astra; verify the exact runtime identifier at dispatch
  (codex-cli 0.170.0 installed at ~/.local/bin/codex).
- Project route: normal route per Workflow v3 §1 — Hermes -> Codex lead -> bounded
  workers, fresh Codex reviewer, Denton holds reserved acts.
- Implementation tier: R1 default; contract/wallet work is R2 per D8. The repo is not
  opted into delegated integration.
- Sources (read-only): the two vault notes under
  `Master/01-PROJECTS/Inactive - Projects/Behaviour-OS/`; `~/repos/habits
  accountability v1`.
