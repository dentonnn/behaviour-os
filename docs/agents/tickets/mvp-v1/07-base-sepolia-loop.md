# 07: Connect the reviewed daily loop to Base Sepolia

**What to build:** Denton can sign an exact daily deposit from his own wallet, observe confirmed testnet escrow, and inspect a real day's engine-driven settlement and fixed-wallet claim on Base Sepolia. Prepare bounded chain wiring and reconciliation; deployment, funding and key-use authority remain operator gates.

**Blocked by:** 03 — Show trustworthy COROS progress through the daily loop; 06 — Recover uncertain transactions without a second consequence. Operator gates: Denton funds a dedicated throwaway settler and his deposit wallet with Base Sepolia ETH, supplies the reviewed chain/vault binding, performs deployment and authorizes the required signing actions. Review gate before ANY public-chain deployment: live SEAL Security Frameworks retrieval, develop-secure-contracts review, full R2 lens set, fresh review and recorded human review of the pinned candidate. No ticket completion or green local test grants deployment authority.

**Status:** ready-for-agent

**PROPOSED risk tier:** R2 — public-chain wiring, wallet deposits, settler credentials, signing and settlement; Hermes ratifies at Gate A.

- [ ] The chain adapter rejects a wrong chain/vault binding and uses chain 84532 with the configured Base Sepolia vault. Local anvil identity/keys cannot be silently reused. The depositor key stays in Denton's wallet; place_stake returns an unsigned deposit for his approval, never automatic deposit signing.
- [ ] The dedicated testnet settler credential is held only under the restricted host runtime identity, excluded from SQLite, repository, prompts, logs and MCP responses. No tool offers arbitrary transactions, outcomes or recipients. Public-chain data contains only wallet, round, amount and outcome, never raw steps/health payloads.
- [ ] After operator gates pass, retain connected evidence of chain/vault identity, Denton's signed deposit and confirmation, a real day's frozen evaluation, settlement receipt, claim and exact wallet/vault balance reconciliation with gas separate. A pending action is never presented as confirmed or paid.
- [ ] Connected recovery evidence distinguishes insufficient settler gas, RPC/signing failure and failed claim; retry reconciles existing intents without a second settlement. Reorg/mismatch protections from the local suite remain active and visible.
- [ ] The fresh full project suite finishes with its final summary and exits 0. Unit/local evidence may establish wiring preparation only; funding, deployment, wallet signing and real-day chain evidence remain BLOCKED/NOT VERIFIED until observed operator receipts exist.
