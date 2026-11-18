# Behaviour OS — spike results (2026-11-18)

Task BOS-SPIKES-001. Worker: OpenCode 1.19.3, DeepSeek v4.1 Flash
(`opencode-go/deepseek-v4.1-flash`), one session, both spikes, 60-minute cap.
Throwaway scratch workspace (preserved as evidence):
`/Users/dentonsmacbookair/Projects/Hermes Orchestration/work/behaviour-os-spikes-20261118/`
Transcript: `run-transcript.jsonl` there. Hermes independently verified the findings
below against the raw logs, not the worker's prose.

## Spike 1 — coros-mcp-steps: VERDICT PARTIAL

(the blocker is a named operator step, not a defect)

- Live-verified: `https://mcpcn.coros.com/mcp` is OAuth 2.1 end-to-end — RFC 9728
  resource metadata, RFC 8414 AS metadata, dynamic client registration at
  `/connect/register`, PKCE S256, scopes `openid`, `mcp.tools`, `offline_access`.
  The entire host returns 401 without a bearer token, including `/health`.
  Evidence: `evidence/01-endpoint-401.txt`, `evidence/02-oauth-discovery.json`.
- OpenCode 1.19.3 handles this natively (remote MCP + OAuth). The supplied
  `opencode.json` had a dead `$schema` URL (404), corrected to
  `https://opencode.ai/config.json`; the flat `mcp.<name>` form is deprecated but
  supported. OpenCode's own DCR already obtained client ID
  `1ba4cc54-56ab-4729-a549-c6dcca22a067` from COROS.
- Daily steps ARE documented in the tool surface: `queryDailyHealthData {days:7}`
  ("recent daily summaries of steps, calories, stress, sleep, heart rate") — but
  NOT live-verified (no token). The real parser must be pinned to an observed
  response fixture, never to the docs.
- Region routing: `mcpcn` (China-region account) vs `mcpeu` / `mcpus`; Denton's
  account region determines the endpoint.
- **Operator step (Denton, once):** in the spike directory run
  `opencode mcp auth coros`, complete the browser login with the COROS account;
  token + `offline_access` refresh token land in
  `~/.local/share/opencode/mcp-auth.json`. After that, capture `tools/list` and
  one real `queryDailyHealthData` response as the parser fixture.
- Real-build risks named: refresh-token rotation/lifetime unverified; the engine
  must handle 401 -> one refresh attempt -> mark disconnected and ask for re-auth,
  never silently drop step data.

## Spike 2 — escrow-settle skeleton: VERDICT VALIDATED

(local anvil only; real Base Sepolia BLOCKED until the settler key is funded —
operator step at build time)

- Coordinator verification: `run.log` shows 32/32 assertions with raw `cast`/`forge`
  receipts; balances asserted to the wei (gas-adjusted, no tolerance windows);
  a non-settler `settle` was mined as a failed transaction (`NotSettler`) with no
  state change; double-settle / double-deposit / zero-deposit / empty-settle guards
  all revert correctly.
- Contract is deliberately dumb — the engine computes amounts; the contract only
  moves the deposited stake. Single stake per deployment.
- Decision points carried into the Stage-2 spec: void semantics (the spike's
  refund-on-void is an assumption — refund vs hold-until-reopen must be decided);
  push payments can brick settlement (a reverting payee blocks resolution —
  pull-payments for the real design); multi-round escrow identity (id/nonce, since
  one-stake-per-contract cannot serve daily rounds); settler key custody/rotation.
  SEAL frameworks + `develop-secure-contracts` apply before ANY public-chain deploy.
  This skeleton is evidence that the mechanics work — not a starting codebase.
- **Operator step (at build time):** fund a dedicated throwaway settler key with
  Base Sepolia ETH; deploy to `https://sepolia.base.org` (chain 84532) and re-run
  the same eight scenarios there.

## Process notes (workflow honesty)

- Launch defect, Hermes's: the worker ran WITHOUT `--standalone`; late in the run
  its bash read-back of the scratch directory was auto-rejected as an "external
  directory" (the client appears to have attached to an existing shared OpenCode
  server with a different project root). Work products were written before the
  reject; the worker's final chat message was lost. Lesson recorded in
  `coding-orchestration/references/worker-cli.md`: pass `--standalone` for
  scratch-dir dispatches.
- Both spikes are throwaway by rule; nothing enters the product repo. The corrected
  `opencode.json` pattern and the escrow skeleton are reference material for the
  spec only.

## Disposition

- Gates before Stage-2 spec dispatch: Denton's concept-doc review; the COROS OAuth
  login; (at build time) settler funding on Base Sepolia.
- After the COROS login: one bounded follow-up task — capture the live
  `queryDailyHealthData` fixture and pin the parser fields.
