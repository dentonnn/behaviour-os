## Problem Statement

Denton wants to follow through on a daily steps goal without relying on goodwill or
remembering to police himself. His watch already measures the behaviour, but the
measurement does not currently cause an agreed consequence. He needs to know what
he committed to, whether he is at risk tonight, and what happened to his stake when
the day ended. Missing wearable data or a failed transaction must be visible and
recoverable rather than mistaken for personal failure.

This MVP serves Denton alone. It proves personal behavioural accountability through
real wearable ingestion, deterministic conditional logic and escrowed testnet
stakes. It makes no claim about behavioural efficacy or commercial demand.

## Solution

Denton talks to his existing agent to set a daily steps target, check progress,
prepare a stake, and inspect outcomes. COROS MCP supplies daily steps; a manual
check-in before midnight is the fallback. An evening Telegram reminder tells him
when he is below target or when data or funding is missing.

At midnight a deterministic engine records HIT, MISS or VOID. HIT returns the
stake; MISS sends it to the rewards pot; VOID returns the stake without extending
or breaking the streak. After a miss, the next eligible day's stake is twice the
base stake. One vault on Base Sepolia holds daily rounds and records consequences.
Refunds and unlocked rewards become withdrawal claims so a failed transfer cannot
block evaluation or settlement. The engine attempts claims for Denton's fixed
wallet and reports any still pending.

The money is testnet ETH: the consequence is symbolic. The contract trusts the
office Dell's authorized settler to report the engine's result; it does not verify
steps itself. The agent explains and invokes tools but does not decide outcomes.
Successful MVP acceptance still requires real ingestion, a real day's on-chain
consequence, at least two continuous weeks of daily use, and independent technical
and product-intent verdicts.

## User Stories

1. As Denton, I want the agent to explain the watch-to-stake loop, so that I know
   what the system can enforce and what I must still do.
2. As Denton, I want to choose a daily steps target and base stake in testnet ETH,
   so that the commitment is mine and its consequence is clear.
3. As Denton, I want my timezone, wallet and chain shown during setup, so that the
   system uses the right midnight and sends refunds to the right destination.
4. As Denton, I want to complete COROS authorization once and see connection
   status, so that daily data can arrive without a conversation each time.
5. As Denton, I want the system to fetch the recent seven daily summaries through
   COROS MCP, so that progress comes from my actual wearable data.
6. As Denton, I want each steps observation to show its date, source and freshness,
   so that I can spot stale or incorrectly dated data.
7. As Denton, I want to submit or correct a manual steps check-in before midnight
   when wearable data is unavailable, so that a connection failure need not void
   my day.
8. As Denton, I want manual check-ins labelled separately from COROS readings, so
   that history preserves how the result was established.
9. As Denton, I want to ask the agent to check today's progress, so that I can see
   steps, remaining steps, the deadline and the stake at risk together.
10. As Denton, I want target and stake changes to apply to future commitments, so
    that today's consequence cannot quietly change after I commit.
11. As Denton, I want the agent to prepare the exact deposit for my wallet to sign,
    so that I can place a stake without giving the agent my wallet key.
12. As Denton, I want a deposit marked active only after chain confirmation, so
    that an unsigned, rejected or pending transaction is never presented as escrow.
13. As Denton, I want an evening Telegram reminder when I am below target, so that
    I have time to act before midnight.
14. As Denton, I want that reminder to distinguish missing data from low steps and
    missing funding, so that I know which problem to fix.
15. As Denton, I want midnight evaluation to compare the recorded steps with the
    committed threshold, so that outcomes are consistent and explainable.
16. As Denton, I want a miss to make the next eligible stake double the base amount,
    so that never-miss-twice has a concrete consequence.
17. As Denton, I want missing usable data to produce VOID and a refund, so that
    infrastructure failure cannot produce a forfeit.
18. As Denton, I want VOID to leave my streak and pending doubling state unchanged,
    so that a technical interruption neither rewards nor punishes me.
19. As Denton, I want HIT and VOID refunds credited as claims and automatically
    attempted to my wallet, so that payment failure cannot block settlement.
20. As Denton, I want to see a claim still owed and retry it, so that a failed
    withdrawal never looks like lost funds or a second penalty.
21. As Denton, I want MISS stakes to accumulate visibly in the pot, so that I can
    reconcile what was forfeited and what remains available for rewards.
22. As Denton, I want rewards to unlock only under an agreed, recorded rule, so
    that the pot cannot be distributed by an agent's improvised judgment.
23. As Denton, I want status to separate behavioural results, escrow, claims and
    pot balances, so that I understand both progress and money movement.
24. As Denton, I want dated history of commitments, observations, outcomes and
    transaction evidence, so that I can reconstruct any day's consequence.
25. As Denton, I want a COROS 401 to trigger one refresh attempt and then a clear
    reconnect request if unsuccessful, so that authorization failure is visible.
26. As Denton, I want a failed or uncertain settlement retried without duplicating
    it or changing the result, so that temporary RPC or host trouble is recoverable.
27. As Denton, I want restart recovery to catch up missed evaluations and reconcile
    chain state, so that the office Dell can resume without double consequences.
28. As Denton, I want unfunded days and manual-only days identified honestly, so
    that I can judge whether the accountability loop actually worked for two weeks.

## Implementation Decisions

### Status, precedence and decision discipline

Specification v1, dated 2026-11-18; task BOS-SPEC-001-20261118. This is a proposed
implementation contract for review, not product code, Gate A approval, independent
acceptance or deployment authority. Inputs are the outcome brief, decisions
D1–D20, accepted concept revision v1, coordinator-verified spike results, both
spike READMEs, the escrow skeleton and its driver, and Workflow v3. The spikes are
throwaway evidence, not product source.

D17–D19 govern over earlier wording: concept-level "untouched on void" means a
refund claim, not indefinite custody; the spike's push transfer and single stake
per deployment are superseded. The packet explicitly allows specification before
COROS login and fixture capture; those remain early build dependencies despite
older source notes describing them as pre-spec gates. No source record is edited.

All newly resolved ordinary ambiguities are recorded below in the form
"Ruling: what — why — cost if wrong." OPEN items are not silently defaulted or
treated as approved product policy.

### Stack, modules and runtime

Ruling: use Python for the deterministic engine and MCP tool server, SQLite for
local durable state, and Solidity with Foundry for the vault — this matches the
packet's expectation and keeps orchestration and data handling in one language
with one embedded database — cost if wrong: adapter or persistence replacement,
without changing the daily-loop contracts.

The engine is a single authoritative service on the office Dell, denton_pc. The
Mac is the development and local-anvil test environment; Mac operation is an
explicit fallback, not a second active scheduler. Use the Python MCP SDK for tool
transport and a Python EVM client for the chain adapter; select and pin compatible
versions during build rather than asserting untested package versions here.

| Module | Responsibility and boundary |
|---|---|
| Deterministic engine | Goal snapshots, observation selection, daily evaluation, streak/doubling state, settlement intent and reward eligibility; no LLM calls. |
| COROS adapter | Authenticated MCP calls, fixture-pinned normalization and explicit connection/error state; returns typed observations, never outcomes. |
| MCP tool server | Validates agent requests, invokes engine operations and returns structured results; cannot bypass committed policy. |
| Scheduler | Durable due work for ingestion, reminder, midnight evaluation and recovery; delegates all business rules to the engine. |
| SQLite repository | Atomic domain changes, immutable evaluation inputs, durable action queue and audit history. |
| Chain adapter | Deposit preparation/verification, authorized settlement, fixed-payee claims, receipts and event reconciliation. |
| Telegram adapter | Sends deterministic messages to Denton's configured private chat; reports delivery failure independently of outcomes. |
| Vault | One address; deposited principal, round outcomes, pot and claims; trusts settler for outcome and reward instructions. |

Ruling: expose Behaviour OS tools through a local stdio MCP service on the Dell,
sharing the engine's local command boundary; use the existing private operator
access route for agent sessions — this avoids introducing a public service or
additional account — cost if wrong: a separately reviewed private transport adapter.
The unattended scheduler must run without an agent conversation open. There must
be only one active engine writer, scheduler and transaction signer for this ledger.

### Daily identity, commitments and deterministic rules

Ruling: use Asia/Hong_Kong as the initial IANA day timezone, with a day spanning
local 00:00 inclusive to the next 00:00 exclusive — this matches Denton's current
operating timezone and gives midnight one definition — cost if wrong: future-dated
timezone configuration and source-date reconciliation; never rewrite closed days.
Store UTC instants as well as the local date and timezone snapshot.

Ruling: goal, base stake, timezone and rule version are snapshotted per daily
commitment; changes affect the next unopened day only — this prevents retroactive
easing of a funded commitment — cost if wrong: add an explicitly agreed amendment
policy rather than mutating historical commitments.

Numeric target and base stake are required onboarding inputs, not inferred from
illustrative concept numbers. Target is a positive integer steps count; base stake
is a positive integer wei amount. Decimal ETH is presentation only. No float
arithmetic is allowed for ledger values. No day is automatically considered funded.

Ruling: doubling is 2× base after the latest non-VOID evaluated day was MISS,
otherwise 1×; consecutive misses remain 2× rather than compounding to 4× or 8×;
HIT clears the miss flag and VOID preserves it — this is the bounded interpretation
of "next day's miss costs double" and neutral VOID — cost if wrong: revise future
rule versions and their deposit quotes before use.

For base stake B, the engine quotes B or 2B before the wallet deposits. A miss
forfeits that round's entire deposited principal; it cannot create an extra debit
after evaluation. A hit refunds the entire deposited principal, including any
doubling. Evaluate dates in order even if older chain settlements remain pending.
MISS resets the hit streak to zero; HIT adds one; VOID changes neither. An unfunded
day can have a behavioural outcome and streak effect, but has no escrow consequence
and must be labelled UNFUNDED separately from HIT/MISS/VOID.

Ruling: do not fund a future round until the immediately preceding day's evaluation
has fixed the multiplier; permit a same-day deposit only before cutoff — this avoids
underfunding a doubled commitment while retaining Denton's wallet-signing control
— cost if wrong: introduce a separately specified prefunding/reservation mechanism.
Late placement provides only partial-day commitment and is labelled with its actual
funding time; this MVP cannot force Denton to deposit. Refusal or underfunding is
visible coverage failure, never a successfully enforced doubled penalty.

### Ingestion, cutoff and missing-data handling

COROS primary call: `queryDailyHealthData {days:7}` against the account's correct
regional MCP endpoint. The spike characterized `https://mcpcn.coros.com/mcp`;
region must be confirmed by the operator, not guessed from geography. Daily steps
are documented, but no live payload or unattended token lifecycle was observed.

The internal observation contract is: observation ID, source (COROS or MANUAL),
local date, timezone interpretation, nonnegative integer steps, UTC received time,
source timestamp/freshness when available, validation status, and fixture/parser
version. These are proposed internal fields, not claims about COROS field names.
Never add activity steps to daily steps or sum repeated daily cumulative snapshots.
Missing, malformed, ambiguous-date or unusably stale data is unavailable, not zero.
An explicitly validated zero count is real data and may produce MISS.

Ruling: poll every 15 minutes while connected, refresh on a progress check, and
make a final scheduled poll before midnight; only observations received before
cutoff can determine that day's outcome — this bounds scheduling while preserving
the accepted midnight deadline — cost if wrong: tune polling or revise a future
cutoff policy after measuring COROS latency; no retrospective forfeits.

Ruling: use the latest usable COROS daily observation; accept manual fallback only
when no usable COROS observation exists, and take the latest valid manual check-in
received before cutoff — this preserves wearable-primary semantics without adding
the two sources together — cost if wrong: introduce an explicit source-override
policy. A tool must explain when an available COROS reading takes precedence.

Receipt times are assigned by the service clock, never supplied by the agent.
Manual input is restricted to today's date and a nonnegative integer steps count;
corrections append observations rather than erase them. Midnight freezes the chosen
observation, target, multiplier and policy version atomically. A usable count at
or above target is HIT; a usable count below target is MISS; no usable count is
VOID. VOID credits a refund when funded. Late COROS backfill remains visible in
history but cannot alter the frozen outcome or reopen the vault round.

**OPEN O1 — COROS payload, date semantics and data freshness.** Recommendation:
capture authenticated tool discovery and a real seven-day response after login,
then pin exact field mapping, units, timezone/date handling and a justified freshness
rule from observed evidence; do not enable automatic wearable-derived MISS until
that rule can distinguish usable data from unavailable data. Recent retrieval alone
does not prove the watch has synced. Until resolved, ambiguous COROS data is unusable
and manual fallback/VOID applies. This is a live-ingestion acceptance blocker.

Auth lifecycle is CONNECTED, REFRESHING or DISCONNECTED, with a reason and last
successful fetch time. On 401, allow one refresh attempt and one retry of the
original read. Failed refresh or another 401 marks DISCONNECTED and requests
operator re-auth; do not loop refresh or keep polling invalid credentials. A timeout,
rate limit or parse error is a distinct degraded state with bounded read retries,
not an invented zero. Previously usable observations remain subject to the same
freshness rule; disconnection does not erase them or justify using stale data.

**OPEN O2 — unattended OAuth ownership on the Dell.** Recommendation: first verify
the spike's native OpenCode OAuth path after the pending login, including refresh
and rotated-token persistence under the Dell runtime identity; reuse a deterministic
authenticated MCP client boundary without invoking an LLM for ingestion. If native
client access cannot serve the scheduler, explicitly review a Python OAuth-capable
client adapter before implementation. Do not assume copying the Mac's token cache
proves Dell authorization. Engine development can proceed behind the adapter seam;
unattended live-ingestion acceptance remains blocked until this is exercised.

### Persistence, scheduling and recovery

The proposed logical SQLite contracts are:

| Record | Required content / constraint |
|---|---|
| Configuration versions | Target, base wei, timezone, reminder time, wallet, chain/vault identity, rule version and effective date. |
| Observations | Normalized values and provenance above; append-only; no OAuth tokens or unrelated health fields. |
| Daily commitments | Unique local date, immutable goal/rule snapshot, quoted multiplier/principal, round nonce and funding coverage. |
| Evaluations | Unique date, selected observation or missing-data reason, HIT/MISS/VOID, frozen cutoff, before/after streak and miss flag. |
| Chain actions | Unique operation key, round/reward identity, intent, transaction nonce/hash, attempts, receipt block/hash and reconciliation state. |
| Accounting projection | Open principal per round, unallocated pot, outstanding refund/reward claims and confirmed withdrawals, derived from chain events/getters. |
| Integration and delivery state | COROS connection reason/times, durable scheduled work, reminder delivery attempts and last reconciliation position. |

Ruling: use SQLite transactions plus a durable action queue, with one evaluation
per date and one effect per operation key — there is no atomic transaction across
SQLite, Telegram and an EVM chain — cost if wrong: replace the queue implementation
while preserving its idempotency contracts. Persist evaluation and requested effects
before attempting network work. Retries never recalculate a frozen result.

Ruling: send the at-risk reminder at 20:00 local time, once per day on acknowledged
delivery, if below target or if data/funding is unavailable — this follows the
concept's evening example and leaves time to act — cost if wrong: change the future
reminder configuration. Show steps/target or unknown, data age/source, deadline,
confirmed stake or funding gap, and testnet denomination. Telegram failure never
blocks evaluation. Because delivery can time out after sending, record uncertain
delivery and tolerate a labelled duplicate on bounded retry rather than claim
exactly-once external delivery.

At restart, reconcile chain actions first, then process elapsed local dates in order
using only evidence captured before each cutoff. Host downtime cannot be repaired
by pretending later data arrived earlier: absent eligible evidence yields VOID.
Resume pending settlements and claims after reconciliation; skip obsolete evening
reminders rather than deliver yesterday's warning. Surface database failure, clock
misconfiguration and signing/RPC failures as operational blockers, with no silent
replacement ledger. Operator restoration must preserve the database and chain
identity, reconcile events and disable a second active instance before resuming.

### MCP tool contracts

Tool names below describe the intended public interface; exact transport bindings
are build work. All mutating calls require an idempotency/request ID. Responses
include operation status, effective date, source/freshness, relevant round and chain
identity, and a human-readable next action. Validation failures have typed reasons;
tools never return secrets or describe a pending action as complete. Replaying a
request ID with the same normalized arguments returns its existing result/state;
reusing it with different arguments is a conflict, not a new action.

| Tool | Input | Observable result / limits |
|---|---|---|
| check | Optional refresh request | Today's steps/source, target, gap, cutoff, connectivity and stake coverage; refresh failure is explicit. |
| set_target | Positive target; optional future base stake; request ID | Future configuration version/effective date; rejects changes to a committed day. Initial setup also records timezone and fixed wallet. |
| check_in | Today's date, integer steps, request ID | Recorded manual fallback and whether eligible for selection; rejects after cutoff and explains COROS precedence. |
| place_stake | Eligible date, request ID; optional submitted transaction hash | Engine quote and unsigned deposit transaction for Denton's wallet, or verified funding status; no Denton private key or automatic wallet signing. |
| settle | Closed date, request ID | Reconciles/retries the engine's frozen result; rejects an open day, caller-supplied outcome or absent funded round. Scheduler uses the same boundary. |
| claim | Request ID | Attempts outstanding credit to the fixed wallet; reports receipt or outstanding claim; no arbitrary recipient argument. |
| status | Optional date | Goal, streak/miss flag, funded principal, outcome, settlement, claim and pot/reward states separately. |
| history | Date range and bounded page cursor | Chronological commitments, provenance, outcomes, coverage and transaction evidence with stable pagination. |

The agent may request these operations and explain deterministic responses. It
cannot invent steps, settle an arbitrary outcome, change a closed commitment,
approve its own wallet deposit, or choose an unapproved reward rule. Telegram is
outbound reminders only; conversational control remains in the existing agent.

### Vault, amounts, pot and pull-claims

Use one vault on Base Sepolia, RPC `https://sepolia.base.org`, chain ID **84532**.
Local anvil uses its own explicit chain identity. A round is identified by chain
ID, vault address and monotonically increasing nonce; the engine maps exactly one
round to one local day. Reused nonces must never create a new round.

The contract's conceptual interface is deposit with a round nonce and native ETH
value; settle with that nonce and HIT/MISS/VOID; getters/events for round principal,
payee, outcome and resolution; claim for a fixed payee; and a separately identified
pot-to-reward-claim allocation. These are interface contracts, not deployed ABIs.
Persist round identity in events so the ledger can reconcile without inferring an
outcome from balance changes.

Ruling: bind the vault to Denton's depositor/payee wallet and an authorized settler;
permit anyone to trigger a claim only if its destination is that fixed entitled
wallet — this lets the engine auto-claim under D18 without custody of Denton's
deposit key — cost if wrong: add a reviewed delegated claim mechanism. Deposits
must come from the configured depositor; the engine checks the expected round and
exact quoted amount before marking funded. The contract moves the actual deposited
principal, never calculates steps, streaks or multipliers. An incorrectly sized
deposit is an explicit funding mismatch and must not silently qualify as enforcement;
hold that round for reconciliation and use a recorded VOID refund if it cannot
be admitted before evaluation.

For HIT or VOID, settlement zeroes the round's open principal and credits Denton's
claim balance. For MISS, settlement zeroes open principal and increases the vault's
unallocated pot. Settlement calls no payee. A reward allocation decreases pot and
increases a claim by the same amount; only the authorized settler may make that
allocation, under the approved engine rule. A claim withdrawal decreases that claim and
transfers funds to the fixed wallet. A failed withdrawal preserves the claim;
other rounds can still settle. Duplicate settlement, reward allocation or claim
cannot move value twice. Unauthorized settlement, zero/duplicate deposit, unknown
round and overdrawn reward allocation must fail without accounting changes.

Accounting invariant: the vault's actual native balance is at least open deposited
principal plus unallocated pot plus outstanding claims. Ordinary flows preserve
equality; unsolicited funds are reported as surplus and are not automatically
reward entitlement. Maintain exact integer-wei reconciliation; transaction gas is
separate from stake principal. Reward allocation never spends another open round
or an already owed claim.

**OPEN O3 — reward milestone and unlock amount.** D14 commits to recycling the pot
but does not specify the threshold, cadence or amount. Recommendation: Denton
choose a simple hit-streak milestone and a bounded amount from the then-available
pot; snapshot/version that rule and give each milestone allocation a unique ID.
Do not invent a percentage, promise yield or automatically empty the pot. Build
and test accounting/allocation behind the agreed interface, but keep live reward
allocation disabled until the rule is decided. This blocks reward-feature
acceptance, not truthful pot accumulation or refund settlement.

### Transaction recovery and authority

Generate a dedicated throwaway testnet settler key, stored server-side on the Dell
under the engine's restricted runtime identity. The depositor key remains in
Denton's wallet. Do not reuse anvil's published keys, put a private key in SQLite
or prompts, or grant the tool server a generic transaction-signing interface.
Deployment/configuration and any future key replacement remain operator actions;
replacement must reconcile outstanding rounds before switching signer authority.

Ruling: use two canonical confirmations for the initial testnet projection and
retain block hashes for reorg detection — this is a bounded MVP operational policy,
not a finality guarantee — cost if wrong: raise confirmation depth and reconcile
the projection without re-evaluating behaviour. Verify chain ID, vault identity,
receipt success, expected events and getters before marking an action confirmed.

Durable chain states distinguish queued, submitted, uncertain, confirmed and failed.
A timeout after broadcast means uncertain, not failed. Record signer transaction
nonce and hash when known; before retry, inspect receipts, sender nonce and vault
state. A replacement for a stuck transaction must represent the same intent and
nonce, not a new behavioural decision. Already-settled rounds reconcile as complete
only if the on-chain outcome matches the frozen intent; mismatches stop automated
actions for operator review. Serialize signer transactions to avoid nonce races.
Reverted or unfunded-gas settlements remain pending/failed with retry guidance;
they never become VOID merely because payment failed. Claim failure remains distinct
from settlement failure. Reorgs roll back affected chain projections and reconcile
the same intents, not streak history or chosen observations.

### Build dependency order (not task decomposition)

1. Establish engine, injected clock, SQLite and fake adapter contracts; validate
   midnight, doubling, VOID and recovery behaviour without pretending fixtures are
   real ingestion. Prepare MCP command-boundary tests in the same pass.
2. After Denton's COROS login, capture the observed tools and response fixture;
   resolve O1 and verify O2 on the intended unattended host before enabling the live
   parser. Other deterministic work can proceed while those steps are pending.
3. Develop a fresh multi-round, pull-claim vault and local-anvil integration against
   the engine boundary. The throwaway skeleton is prior art only. Resolve O3 before
   enabling reward unlocks.
4. After required design/security review and Denton's deployment action, connect
   the funded Base Sepolia settler and Denton's deposits; reconcile the real chain
   loop. Add the operator-provided Telegram token and verify private delivery.
5. Exercise the daily journey on the Dell, then collect the two-week self-use
   evidence and independent verdicts. No step here creates tickets or assigns
   implementation tiers.

## Testing Decisions

Test externally observable behaviour at the highest useful seam. There is no
product suite yet; the following are proposed acceptance seams, not passing tests.
Do not test private helper layout, ORM internals or LLM phrasing as business logic.

| Seam | Required behavioural evidence |
|---|---|
| Engine daily loop with real SQLite and injected clock; fake COROS, chain and notifier ports | Below/equal/above threshold; valid zero vs missing; manual fallback/precedence; pre/post-midnight inputs; future-only target changes; Asia/Hong_Kong rollover; HIT/MISS/VOID streak transitions; MISS→VOID→MISS retains 2×; consecutive MISS does not compound; HIT clears doubling; no stake vs funded; incorrect deposit; restart/catch-up; pending settlement does not re-evaluate or change the next multiplier. |
| Observed fixture to normalized COROS observations | Real captured payload plus bounded altered cases for missing/invalid steps, date/timezone ambiguity, empty response, duplicates, cumulative snapshots and schema drift; assert values and unavailable reasons. Invented fixtures test only the internal adapter contract until the observed fixture exists. |
| Authenticated COROS adapter boundary | Simulated 401→refresh→success; failed refresh; second 401; single refresh under concurrent requests; rotated token persistence; timeout/rate-limit distinction; no silent zero; reconnect resumes reads. Tests of a fake auth client do not verify Dell OAuth. |
| MCP tool invocation to engine/database with fake external ports | Argument validation; request-ID replay and conflicting reuse; committed-day mutation rejection; unsigned deposit intent; typed connection/funding/settlement/claim states; rejected arbitrary outcome/payee; pagination; secret-free responses. Use actual MCP requests rather than only calling Python functions. |
| Vault via Foundry tests and a local-anvil engine walkthrough | HIT/VOID claim credit; MISS pot credit; exact-wei withdrawals; rejecting payee cannot block settlement; failed claim preserves entitlement; unauthorized/repeated actions; zero/duplicate/unknown round guards; many rounds; reward limits and replay; accounting invariant; fixed-payee claims; mismatch/reorg/RPC-timeout recovery with the engine. |
| Scheduler and Telegram adapter boundary | At-risk/unknown/unfunded reminders at 20:00; no below-target claim from absent data; duplicate jobs; failure/uncertain delivery; no obsolete catch-up nudge; midnight evaluation proceeds through Telegram failure. Assert message facts and durable state. |

Spike 002 is prior art: its local-anvil eight-scenario walkthrough recorded 32/32
assertions, including mined unauthorized settlement and exact balances adjusted for
gas. Preserve that behavioural coverage, adapting push refunds to claim credits
followed by withdrawal, and single-stake guards to per-round guards. Extend it for
multi-round independence, pull-claim failure, reward accounting and invariants. A
fresh suite must actually finish with its final summary and exit 0. Do not rerun a
throwaway spike and present it as proof of the new vault.

Connected and operator-only evidence cannot be replaced by unit tests:

- Denton completes COROS OAuth in a browser. Capture an actual seven-day response,
  verify the steps/date against his COROS view, and demonstrate scheduled access
  and refresh/re-auth recovery on the Dell. This resolves facts absent from the
  spike; no parser mapping is accepted from catalogue prose alone.
- Denton supplies testnet funding and performs the reviewed deployment. Record the
  chain/vault identity, wallet deposit, engine evaluation of a real day, settlement
  receipt, claim and wallet balances. Local-anvil receipts prove only local flows.
- Denton supplies the Telegram bot token and private chat binding; observe the
  actual reminder on his device. A fake HTTP success is not delivery acceptance.
- The Dell must run unattended across midnight and restart recovery; Mac tests do
  not prove host uptime. Observe signing failures and recovery without double
  settlement or fictitious refunds.
- Collect at least 14 consecutive calendar days of use. Show source provenance,
  manual/VOID days, funding coverage, all due outcomes and outstanding failures.
  VOID preserves the hit streak but is not evidence of wearable integration; an
  unfunded day is not escrow enforcement. A1 needs real low-friction ingestion,
  A2 a real-day on-chain consequence, and A3 an honestly observed continuous stretch.

Workflow v3 requires fresh independent review against the pinned candidate. The
reviewer supplies separate technical/functional and product-intent verdicts; missing
live access is BLOCKED/NOT VERIFIED, never an implied pass. Denton retains Gate B
and reserved acts. This authoring session performs no independent acceptance.

## Out of Scope

- Prediction, AI forecasting, adaptive behavioural recommendations and the D4
  predictive nudge layer; the evening reminder is deterministic.
- Other users or anyone else's data, pods, social feeds, friend discovery, photo
  accountability and community-scale reward economics.
- Web dashboard, mobile app and a new agent conversation product.
- Mainnet, real funds, payment rails, fiat, production custody and automatic control
  of Denton's deposit wallet; testnet ETH has no promised financial return.
- Health Connect (phase 2), Apple/Strava/Garmin and additional behaviours.
- MetaMask agent/delegation wallet integration (phase 2); no tooling capability is
  assumed or verified by this spec.
- Salvaging the old scaffold or promoting either throwaway spike into product code.
- Public hosting, new service accounts, new spend, remote publication, push, PR,
  merge, deployment, implementation, schema artifacts and ticket decomposition in
  this assignment.

## Further Notes

The design records contract trust and recovery requirements but does not perform
a security audit. **Before any public-chain deployment, including Base Sepolia,
SEAL Security Frameworks guidance must be retrieved live from
https://frameworks.securityalliance.org and the `develop-secure-contracts` review
must be applied.** These are required design/review inputs, not a substitute for
qualified review or Denton's deployment decision. No such review or live retrieval
is claimed here. The specification's R1 documentation scope does not authorize
implementation of its sensitive subjects; downstream classification and review
belong to the later orchestration stage.

The three named operator steps remain:

1. **COROS OAuth login — pending.** Complete the spike's OpenCode browser-login
   flow, then capture tool discovery and the observed fixture. Verify regional
   routing and the intended Dell runtime separately; never commit bearer tokens.
2. **Base Sepolia settler funding — pending at build time.** Fund a dedicated
   throwaway key with testnet ETH for gas; Denton's deposit wallet also needs the
   selected stake and gas. This authoring task requests no faucet funds, signs
   nothing and deploys nothing.
3. **Telegram bot token — pending.** Denton provides the bot token and private
   chat destination when reminders are wired. This spec creates no account or bot
   and sends no message.

Only Denton's local data is admitted. Keep normalized daily steps and required
provenance locally on the Dell, with a protected operator backup; Mac fixture
capture remains local and must exclude tokens and unrelated health information.
Public-chain state is limited to wallet, round, amount and outcome; do not publish
raw steps or health payloads. Telegram receives only the necessary reminder facts
in Denton's chosen private chat. Restrict runtime credentials to the local adapter
processes and exclude them from tool output, logs and the repository.

Sanity-check before implementation: the Python/SQLite/Foundry stack and module
seams; midnight/freshness semantics and O1/O2; bounded 2× doubling and explicit
wallet-funded coverage; fixed-payee engine-triggered claims; the still-OPEN reward
milestone/amount O3. These choices determine behaviour rather than merely code
organization. OPEN items carry the recommendations above and remain acceptance
limits until resolved by evidence or Denton's decision.

Packet completeness: the missing observed fixture is explicitly anticipated;
unattended credential ownership and reward-unlock policy remain the consequential
unspecified details. They are exposed rather than guessed. No market figures,
efficacy percentages or pricing assertions from the unsourced 2025 notes are used.
Return status is a specification candidate for coordinator readback and subsequent
review; it is not an integrated or operating MVP.
