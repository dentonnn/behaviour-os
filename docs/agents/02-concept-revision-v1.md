# Behaviour OS — concept revision v1

Date: 2026-11-18. Status: ACCEPTED by Denton, 2026-11-18 (post-review: "ok - lets continue").
Basis: grill decisions D1-D16 + refinements D17-D19 (`01-concepts-decisions.md`);
D20 records the acceptance.
Supersedes: the 2025 vault notes and the Accountable Health Pods repo as the operative
concept (both retained read-only as sources, per D5).

## The system in one paragraph

Behaviour OS is a personal behavioural-accountability system. Your COROS watch and
phone data are the judge; a deterministic engine evaluates each day against a stake
contract; escrow on Base Sepolia (testnet for now) holds the stake and executes the
consequence; you talk to the whole thing through the agent you already use, and
Telegram taps you on the shoulder when it matters. The 2025 notes called this a
"behavioural change operating system"; v1 is the honest working core of that claim:
data in, consequence out — no mock data, no goodwill enforcement.

## What it is

- An accountability engine: wearable data -> conditional evaluation -> stake
  consequence.
- Agent-first: an MCP tool server exposes check / set-target / place-stake / settle /
  status tools to your agent stack; Telegram carries the nudges.
- Built for community later: forfeits recycle into a pot that returns as rewards or
  unlocks; the contract carries pot accounting from day one (D14).

## What it is not (v1)

- Not a prediction platform (D4) — no AI forecasting in the core; the data model
  leaves room for it later.
- Not social — n=1: you are the only user. No pods, no photo accountability, no
  Farcaster (the 2025 build's extras).
- Not a web app first — the 2025 build died exactly there (D5, D10).
- Not real money yet — Base Sepolia testnet; mainnet and real payments stay reserved
  (D8).

## The daily loop (concept level)

1. Ingest — engine pulls daily steps from the COROS MCP (primary) or accepts your
   manual check-in (fallback, until midnight). [D7, D12]
2. Remind — an evening Telegram nudge if the day is at risk ("20:00 — 3,412/8,000
   steps; 0.005 test-ETH at stake").
3. Evaluate — at midnight the engine scores the day: hit / miss / void. [D9, D15]
4. Settle — the settler key resolves the day on-chain: refund on hit, forfeit-to-pot
   on miss (doubled after a prior miss, per never-miss-twice), untouched on void.
   [D8, D11, D14]
5. Report — the outcome lands in the ledger and streak; the agent answers "how am I
   doing" at any time.

## Trust model (stated, not hidden)

The contract cannot read your steps. The engine evaluates off-chain and settles
on-chain under an authorized settler key held on your office Dell. At n=1 self-use
that is acceptable: the only person who can cheat is you. Void-on-missing-data (D15)
means the system never punishes you for its own infrastructure failure.

## Economics

Forfeits ("the honey") accumulate in the pot and return as rewards or unlocks (D14).
On testnet with one user the money sting is symbolic — the mechanism is what is being
proven. The positive-sum economics become real at community scale, and the design
never funds the platform from user failure. MetaMask agent/delegation wallets are a
phase-2 upgrade path for the settler side (D11), verified by name at spec time.

## Road (approved sequence)

1. This concept revision — Denton's review.
2. Spike 1 — live COROS MCP steps pull (auth path, steps coverage).
3. Spike 2 — escrow-settle skeleton on Base Sepolia (deposit -> off-chain evaluation
   -> settle), local-first.
4. Spec + tickets via the Codex lead (stack decision lands there under Hermes
   sign-off), Gate A readiness.
5. Build through the orchestra; two-verdict acceptance.

## Success (MVP acceptance, from the outcome brief)

- A1 — real ingestion without manual friction (no mock data).
- A2 — at least one stake contract executes end-to-end on a real day.
- A3 — you use it daily for >= 2 continuous weeks, with the system enforcing
  consequences.
- A4 — two-verdict review before any acceptance claim.

## Pending verifications

- COROS MCP: daily-steps coverage of the live endpoint; auth flow from the worker
  runtime (spike 1).
- Escrow loop on real Base Sepolia: spike 2 proves it locally first; the real-testnet
  run needs a funded settler address (your operator step).
- MetaMask agent/delegation wallet tooling by exact name (phase 2, D11).
