"""The consolidated recovery decision core (BOS-REFACTOR-06).

Every action-state decision in the recovery layer is expressed here as a pure
function: a complete evidence snapshot goes in, one typed decision (plus the
exact record mutation, or a NO-OP) comes out. Callers gather evidence and apply
the mutation; they never interpret it.

The binding specification is the project corpus: clauses 1-8, the write-once
clause and its reorg/re-mine exception table. The seven r6 findings are the
core's first test suite.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

# Decision types (the core's complete vocabulary).
CONFIRM = "CONFIRM"
PENDING = "PENDING"
UNCERTAIN = "UNCERTAIN"
REPLACE = "REPLACE"
REPLACE_FRESH_NONCE = "REPLACE_FRESH_NONCE"
REBROADCAST = "REBROADCAST"
RECONCILE = "RECONCILE"
RETRY = "RETRY"
FAILED = "FAILED"
MISMATCH_STOP = "MISMATCH_STOP"
REORG_PENDING = "REORG_PENDING"
REORG_REVERTED_STOP = "REORG_REVERTED_STOP"
REORG_LOST_STOP = "REORG_LOST_STOP"
NOOP = "NOOP"
APPLY = "APPLY"

# Stored record states (the existing durable vocabulary).
CONFIRMED = "CONFIRMED"
REORG_PENDING_STATE = "REORG_PENDING"
REORG_REVERTED_STATE = "REORG_REVERTED"
REORG_LOST_STATE = "REORG_LOST"
MISMATCH_STATE = "MISMATCH"

IN_FLIGHT_STATES = ("PENDING", "UNCERTAIN", "SUBMITTED")
REORG_STATES = (REORG_PENDING_STATE, REORG_REVERTED_STATE, REORG_LOST_STATE)
OPERATOR_STATES = (REORG_REVERTED_STATE, REORG_LOST_STATE, MISMATCH_STATE)

RETRYABLE_REASONS = frozenset(
    {
        "REVERTED",
        "TRANSFER_REVERTED",
        "GAS_UNFUNDED",
        "RPC_UNAVAILABLE",
        "NO_RECEIPT",
        "AWAITING_CONFIRMATIONS",
        "NONCE_CONSUMED_UNRECONCILED",
    }
)

_CLEAR_MARKERS = (
    "reorg_pending_since",
    "invalidated_block_hash",
    "invalidated_block_number",
    "reorg_receipt",
    "reverted_block_hash",
    "reverted_block_number",
    "resubmit_ready",
    "recovery",
    "detail",
)

_BLOCK_FIELDS = (
    "block_hash",
    "block_number",
    "confirmations",
    "confirmed_at",
    "receipt",
)


def recovery_state(state: str, reason: str | None) -> str:
    """The view mapping, obtained through the single decision entry point."""
    decision = decide_action(ActionEvidence(stored={"state": state, "reason": reason}))
    return action_view(decision, state, reason)


@dataclass(frozen=True)
class ReceiptEvidence:
    """A receipt for one hash in the frozen identity set."""

    present: bool
    tx_hash: str | None = None
    status: int | None = None
    block_number: int | None = None
    block_hash: str | None = None
    confirmations: int | None = None
    canonical: bool | None = None
    error: str | None = None
    summary: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ActionDecision:
    """A typed outcome and the exact record mutation (None means NO-OP)."""

    kind: str
    reason: str | None = None
    mutation: Mapping[str, Any] | None = None
    payload: Mapping[str, Any] | None = None

    @property
    def is_noop(self) -> bool:
        return self.kind == NOOP


_OPERATOR_KINDS = (
    MISMATCH_STOP,
    REORG_REVERTED_STOP,
    REORG_LOST_STOP,
)


def is_operator_stop(decision: ActionDecision) -> bool:
    """Whether a decision is a terminal operator-review stop."""
    return decision.kind in _OPERATOR_KINDS


def _terminal_stop(record: Mapping[str, Any]) -> ActionDecision | None:
    """The one definition of a terminal stop, shared by every decision path."""
    state = record.get("state")
    if state == MISMATCH_STATE:
        return ActionDecision(MISMATCH_STOP, record.get("reason"), dict(record))
    if state == REORG_REVERTED_STATE:
        return ActionDecision(
            REORG_REVERTED_STOP, record.get("reason"), dict(record)
        )
    if state == REORG_LOST_STATE:
        return ActionDecision(REORG_LOST_STOP, record.get("reason"), dict(record))
    return None


OPERATOR_REVIEW_KEY = "operator_review"


def _operator_review_annotation(
    incoming: Mapping[str, Any],
) -> dict[str, Any] | None:
    """The typed stop carried as a review annotation, never as a new payload.

    A stored CONFIRMED record is write-once. A later detected stop (typically an
    identity drift) is recorded beside the preserved payload so the operator can
    see it; the CONFIRMED facts themselves are untouched.
    """
    stop = _terminal_stop(incoming)
    if stop is None:
        return None
    annotation: dict[str, Any] = {
        "kind": stop.kind,
        "state": incoming.get("state"),
        "reason": stop.reason,
    }
    for key in ("detail", "chain_id", "observed_chain_id"):
        value = incoming.get(key)
        if value is not None:
            annotation[key] = value
    return annotation



def action_view(
    decision: ActionDecision, state: str | None = None, reason: str | None = None
) -> str:
    """Present a decision as the single recovery-state vocabulary."""
    if state in ("PENDING", "SUBMITTED"):
        return "AWAITING_CONFIRMATIONS"
    if state == "UNCERTAIN":
        return "AWAITING_RECONCILIATION"
    if decision.kind == CONFIRM:
        return CONFIRMED
    if decision.kind in _OPERATOR_KINDS:
        return "OPERATOR_REVIEW"
    if decision.kind == RETRY:
        return "RETRYABLE"
    if decision.kind == FAILED:
        return "FAILED"
    if decision.kind == REORG_PENDING:
        return "AWAITING_RECONCILIATION"
    if decision.kind == UNCERTAIN:
        return "AWAITING_RECONCILIATION"
    if decision.kind == PENDING and state not in ("UNCERTAIN",):
        return "AWAITING_CONFIRMATIONS"
    if state == "UNCERTAIN":
        return "AWAITING_RECONCILIATION"
    if state == CONFIRMED:
        return CONFIRMED
    if state == "OUTSTANDING":
        return "OUTSTANDING"
    if state == "QUEUED":
        return "QUEUED"
    if state in ("PENDING", "SUBMITTED"):
        return "AWAITING_CONFIRMATIONS"
    if state == "FAILED" and reason in RETRYABLE_REASONS:
        return "RETRYABLE"
    return "FAILED"


def action_guidance(decision: ActionDecision, *, surface: str = "settlement") -> str:
    """Operator guidance derived from the decision, never hand-written per state."""
    state = (decision.mutation or {}).get("state")
    if surface == "claim":
        if decision.kind == CONFIRM or state == CONFIRMED:
            return "All claims are confirmed."
        if is_operator_stop(decision):
            return (
                "Operator review required: a claim is a typed recovery stop "
                "preserved for inspection; it is not retried automatically."
            )
        return "At least one claim remains outstanding; retry claim."
    if decision.kind == CONFIRM or state == CONFIRMED:
        return "Settlement is confirmed; claim outstanding credits."
    if is_operator_stop(decision):
        return (
            "Operator review required: automated settlement is stopped and the "
            "payload is preserved; inspect the round and decide the correction."
        )
    if decision.kind == RETRY:
        if decision.reason == "GAS_UNFUNDED":
            return "Retry after funding the local settler account with gas."
        if decision.reason == "TRANSFER_REVERTED":
            return (
                "The claim transfer failed; the entitlement is preserved and "
                "retry is safe."
            )
        return (
            "Settlement failed; retry the same frozen intent after fixing the "
            "chain or RPC."
        )
    if decision.kind == FAILED:
        return (
            "Settlement failed; retry the same frozen intent after fixing the "
            "chain or RPC."
        )
    return "Settlement is pending reconciliation; retry with the same intent."


def _norm(value: Any) -> str:
    return str(value).lower() if value is not None else ""


def _identity_set(record: Mapping[str, Any]) -> list[str]:
    hashes: list[str] = []
    active = record.get("tx_hash")
    if active:
        hashes.append(str(active))
    for value in record.get("superseded_tx_hashes") or []:
        if value and str(value) not in hashes:
            hashes.append(str(value))
    return hashes


def _generation(record: Mapping[str, Any]) -> int | None:
    candidates = (
        record.get("block_number"),
        record.get("invalidated_block_number"),
    )
    values = [int(value) for value in candidates if value is not None]
    return max(values) if values else None


def _same_intent(existing: Mapping[str, Any], incoming: Mapping[str, Any]) -> bool:
    return bool(
        _norm(existing.get("tx_hash"))
        and _norm(existing.get("tx_hash")) == _norm(incoming.get("tx_hash"))
    )


def _within_identity_set(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> bool:
    incoming_hash = _norm(incoming.get("tx_hash"))
    if not incoming_hash:
        return False
    return incoming_hash in {_norm(value) for value in _identity_set(existing)}


def _coherent_tx_hash(record: Mapping[str, Any]) -> str | None:
    """The receipt's transaction hash always wins over a conflicting top field."""
    receipt = record.get("receipt")
    if isinstance(receipt, Mapping):
        receipt_hash = receipt.get("transactionHash") or receipt.get("tx_hash")
        if receipt_hash:
            return str(receipt_hash)
    return record.get("tx_hash")


def _coherent_block_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    fields = {key: record.get(key) for key in _BLOCK_FIELDS if record.get(key) is not None}
    receipt = record.get("receipt")
    if isinstance(receipt, Mapping):
        if receipt.get("blockHash") is not None:
            fields["block_hash"] = receipt["blockHash"]
        if receipt.get("blockNumber") is not None:
            try:
                fields["block_number"] = int(str(receipt["blockNumber"]), 16)
            except (TypeError, ValueError):
                pass
        if receipt.get("transactionHash") is not None:
            fields["tx_hash"] = receipt["transactionHash"]
    return fields


def _with_coherent_identity(
    merged: dict[str, Any], *, adopt_tx_hash: bool = True
) -> dict[str, Any]:
    """Make the top-level identity agree with the nested receipt exactly once."""
    receipt_hash = _coherent_tx_hash(merged)
    if adopt_tx_hash and receipt_hash:
        active = str(merged.get("tx_hash") or "")
        if receipt_hash and _norm(receipt_hash) != _norm(active):
            superseded = [
                str(value)
                for value in merged.get("superseded_tx_hashes") or []
                if value
            ]
            if active and active not in superseded:
                superseded.append(active)
            merged["superseded_tx_hashes"] = [
                value for value in superseded if _norm(value) != _norm(receipt_hash)
            ]
            merged["tx_hash"] = receipt_hash
    for marker in _CLEAR_MARKERS:
        if merged.get("state") == CONFIRMED:
            merged.pop(marker, None)
    return merged


# ---------------------------------------------------------------------------
# Confirmation: the only way an action becomes CONFIRMED.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfirmationEvidence:
    kind: str
    stored: Mapping[str, Any] = field(default_factory=dict)
    receipt: ReceiptEvidence | None = None
    required_confirmations: int = 1
    identity_problem: str | None = None
    identity_detail: str | None = None
    stored_chain_id: str | int | None = None
    vault_chain_id: int | None = None
    event_problem: str | None = None
    event_outcome: str | None = None
    event_detail: str | None = None


def _confirmation_mutation(
    evidence: ConfirmationEvidence, state: str, reason: str | None
) -> dict[str, Any]:
    receipt = evidence.receipt
    mutation: dict[str, Any] = {
        "state": state,
        "reason": reason,
        "confirmations": (
            receipt.confirmations if receipt is not None else None
        ),
    }
    if evidence.identity_detail is not None:
        mutation["detail"] = evidence.identity_detail
    if evidence.event_detail is not None:
        mutation["detail"] = evidence.event_detail
    if evidence.event_outcome is not None:
        mutation["chain_outcome"] = evidence.event_outcome
    return mutation


def decide_confirmation(evidence: ConfirmationEvidence) -> ActionDecision:
    """Confirm ONLY on full canonical evidence; every path uses this function."""
    receipt = evidence.receipt
    if receipt is None or not receipt.present:
        reason = receipt.error if receipt is not None and receipt.error else "NO_RECEIPT"
        return ActionDecision(UNCERTAIN, reason, _confirmation_mutation(evidence, UNCERTAIN, reason))
    if receipt.error:
        return ActionDecision(
            UNCERTAIN,
            receipt.error,
            _confirmation_mutation(evidence, UNCERTAIN, receipt.error),
        )
    if receipt.status is not None and int(receipt.status) != 1:
        reason = "TRANSFER_REVERTED" if evidence.kind == "CLAIM" else "REVERTED"
        mutation = _confirmation_mutation(evidence, FAILED, reason)
        mutation["confirmations"] = receipt.confirmations
        return ActionDecision(FAILED, reason, mutation)

    if evidence.identity_problem:
        problem = evidence.identity_problem
        if problem in ("MISMATCH", "WRONG_CHAIN_ID"):
            return ActionDecision(
                MISMATCH_STOP,
                "WRONG_CHAIN_ID",
                _confirmation_mutation(evidence, MISMATCH_STATE, "WRONG_CHAIN_ID"),
            )
        reason = (
            "IDENTITY_UNAVAILABLE" if problem == "IDENTITY_UNAVAILABLE" else problem
        )
        return ActionDecision(
            UNCERTAIN,
            reason,
            _confirmation_mutation(evidence, UNCERTAIN, reason),
        )

    if evidence.event_problem:
        problem = evidence.event_problem
        mutation = _confirmation_mutation(evidence, FAILED, problem)
        if problem in ("ONCHAIN_OUTCOME_MISMATCH", "ONCHAIN_REWARD_MISMATCH"):
            return ActionDecision(
                MISMATCH_STOP,
                problem,
                _confirmation_mutation(evidence, MISMATCH_STATE, problem),
            )
        if problem in ("RPC_UNAVAILABLE",):
            return ActionDecision(
                UNCERTAIN,
                problem,
                _confirmation_mutation(evidence, UNCERTAIN, problem),
            )
        return ActionDecision(FAILED, problem, mutation)

    depth = receipt.confirmations if receipt.confirmations is not None else 0
    if depth < int(evidence.required_confirmations):
        return ActionDecision(
            PENDING,
            "AWAITING_CONFIRMATIONS",
            _confirmation_mutation(evidence, "PENDING", "AWAITING_CONFIRMATIONS"),
        )
    if receipt.canonical is False:
        mutation = _confirmation_mutation(evidence, UNCERTAIN, "REORG_ROLLBACK")
        mutation["resubmit_ready"] = True
        return ActionDecision(UNCERTAIN, "REORG_ROLLBACK", mutation)
    if receipt.canonical is None:
        # Canonicality was not gathered: fail closed, never confirm blind.
        return ActionDecision(
            UNCERTAIN,
            "RPC_UNAVAILABLE",
            _confirmation_mutation(evidence, UNCERTAIN, "RPC_UNAVAILABLE"),
        )

    mutation = {
        "state": CONFIRMED,
        "reason": None,
        "block_number": receipt.block_number,
        "block_hash": receipt.block_hash,
        "confirmations": int(evidence.required_confirmations),
        "tx_hash": receipt.tx_hash,
    }
    if receipt.summary is not None:
        mutation["receipt"] = dict(receipt.summary)
    return ActionDecision(
        CONFIRM,
        None,
        mutation,
        payload={
            "tx_hash": receipt.tx_hash,
            "block_number": receipt.block_number,
            "block_hash": receipt.block_hash,
        },
    )


# ---------------------------------------------------------------------------
# Write-once and the reorg/re-mine exception table.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WriteDecision:
    kind: str
    record: Mapping[str, Any]

    @property
    def is_noop(self) -> bool:
        return self.kind == NOOP


def _stale_reorg_generation(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> bool:
    """A reorg event for a generation older than the stored confirmation."""
    if existing.get("state") != CONFIRMED:
        return False
    invalidated = incoming.get("invalidated_block_hash")
    existing_hash = existing.get("block_hash")
    if not invalidated or not existing_hash:
        return False
    invalidated_number = incoming.get("invalidated_block_number")
    existing_number = existing.get("block_number")
    if invalidated_number is not None and existing_number is not None:
        if int(invalidated_number) < int(existing_number):
            return True
        if int(invalidated_number) == int(existing_number):
            return _norm(invalidated) != _norm(existing_hash)
        return False
    return _norm(invalidated) != _norm(existing_hash)


def _restores_invalidated_block(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> bool:
    """Whether the write explicitly restores the stored block identity.

    A reorg restore carries the invalidated block that the stored confirmation
    occupied; that is the only same-height path allowed to move the identity.
    A restore of a different (older) block identity is a stale writer.
    """
    existing_hash = existing.get("block_hash")
    if not existing_hash:
        return bool(incoming.get("_reorg_restore"))
    origins = (
        incoming.get("invalidated_block_hash"),
        incoming.get("_reorg_restore_origin"),
    )
    return any(
        origin and _norm(origin) == _norm(existing_hash) for origin in origins
    )


def _incoming_generation_older(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> bool:
    """Order by full block identity, not block number alone.

    A delayed writer for a superseded identity at the same height is stale too:
    only an explicit reorg restore of the stored block may move the block
    identity at an unchanged height. The transaction hash is not identity
    evidence here: a same-transaction write on another fork is still stale.
    """
    if _restores_invalidated_block(existing, incoming):
        return False
    existing_gen = _generation(existing)
    incoming_gen = _generation(incoming)
    if existing_gen is None or incoming_gen is None:
        return False
    if incoming_gen < existing_gen:
        return True
    if incoming_gen > existing_gen:
        return False
    existing_hash = existing.get("block_hash")
    incoming_hash = incoming.get("block_hash")
    if existing_hash and incoming_hash:
        if _norm(existing_hash) == _norm(incoming_hash):
            return False
        # Same height, different block: a delayed writer for a superseded fork
        # is stale even when it carries the same transaction hash.
        return True
    return False


def _reorg_event_applies(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> bool:
    if _within_identity_set(existing, incoming):
        return True
    invalidated = incoming.get("invalidated_block_hash")
    if invalidated and _norm(invalidated) == _norm(existing.get("block_hash")):
        return True
    # A stale event for another generation must not touch this record.
    if invalidated and existing.get("block_hash"):
        return False
    # No generation evidence and a different transaction: other-tx reorg.
    return False


def _merge_remine(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> dict[str, Any]:
    """Preserve the first confirmed payload; move only the block identity.

    The resulting record has exactly one coherent transaction identity: the
    nested receipt's transaction hash and the top-level hash agree.
    """
    merged = dict(existing)
    coherent = _coherent_block_fields(incoming)
    for key in _BLOCK_FIELDS:
        if key in coherent and coherent[key] is not None:
            merged[key] = coherent[key]
    if coherent.get("receipt") is None and coherent.get("tx_hash") is not None:
        incoming_tx = coherent["tx_hash"]
        old_active = str(merged.get("tx_hash") or "")
        if _norm(incoming_tx) != _norm(old_active):
            superseded = [
                str(value)
                for value in merged.get("superseded_tx_hashes") or []
                if value
            ]
            if old_active and old_active not in superseded:
                superseded.append(old_active)
            merged["superseded_tx_hashes"] = [
                value for value in superseded if _norm(value) != _norm(incoming_tx)
            ]
            merged["tx_hash"] = incoming_tx
    merged.update({"state": CONFIRMED, "reason": None})
    return _with_coherent_identity(merged, adopt_tx_hash=True)


def _merge_reorg(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> dict[str, Any]:
    """Move a confirmed/pending payload into the exception-table state."""
    merged = dict(existing)
    for key in (
        "state",
        "reason",
        "invalidated_block_hash",
        "invalidated_block_number",
        "reorg_pending_since",
        "reorg_receipt",
        "reverted_block_hash",
        "reverted_block_number",
    ):
        if incoming.get(key) is not None:
            merged[key] = incoming[key]
    if merged.get("state") == REORG_PENDING_STATE:
        merged.pop("resubmit_ready", None)
        merged.pop("recovery", None)
    if merged.get("state") in (REORG_REVERTED_STATE, REORG_LOST_STATE):
        merged.pop("reorg_pending_since", None)
        merged.pop("resubmit_ready", None)
        merged.pop("recovery", None)
    return _with_coherent_identity(merged, adopt_tx_hash=False)


def decide_write(
    existing: Mapping[str, Any] | None,
    incoming: Mapping[str, Any],
    *,
    now: float = 0.0,
) -> WriteDecision:
    """The sole write-once funnel: CONFIRMED is immutable outside the table."""
    if existing is None:
        return WriteDecision("APPLY", dict(incoming))

    ex_state = existing.get("state")
    in_state = incoming.get("state")

    if _terminal_stop(existing) is not None:
        # Every terminal stop (reorg-reverted/lost or mismatch) is immutable to
        # automated events and delayed timeouts; the funnel does not enumerate.
        return WriteDecision(NOOP, dict(existing))

    if ex_state == REORG_PENDING_STATE:
        if in_state in (REORG_PENDING_STATE, REORG_REVERTED_STATE, REORG_LOST_STATE):
            return WriteDecision("APPLY", _merge_reorg(existing, incoming))
        if in_state == CONFIRMED:
            if _same_intent(existing, incoming) or _within_identity_set(
                existing, incoming
            ):
                return WriteDecision("APPLY", _merge_remine(existing, incoming))
        reorg_aware = bool(
            incoming.get("reorg_receipt")
            or incoming.get("invalidated_block_hash")
            or incoming.get("_reorg_restore")
        )
        if reorg_aware:
            # A reorg-aware typed stop (identity/mismatch/event) replaces the
            # pending record while preserving the payload.
            return WriteDecision("APPLY", dict(incoming))
        # A delayed timeout / uncertain / failed result never downgrades a
        # preserved reorg payload.
        return WriteDecision(NOOP, dict(existing))

    if ex_state == CONFIRMED:
        if in_state in REORG_STATES:
            if _stale_reorg_generation(existing, incoming):
                return WriteDecision(NOOP, dict(existing))
            if not _reorg_event_applies(existing, incoming):
                return WriteDecision(NOOP, dict(existing))
            return WriteDecision("APPLY", _merge_reorg(existing, incoming))
        if in_state == CONFIRMED:
            coherent_incoming = _coherent_block_fields(incoming)
            coherent_tx = coherent_incoming.get("tx_hash")
            same_intent = _same_intent(existing, incoming)
            in_identity_set = _within_identity_set(existing, incoming)
            explicit_restore = bool(incoming.get("_reorg_restore"))
            if coherent_tx and _norm(coherent_tx) != _norm(existing.get("tx_hash")):
                if not (in_identity_set or explicit_restore):
                    return WriteDecision(NOOP, dict(existing))
            if not (same_intent or in_identity_set or explicit_restore):
                return WriteDecision(NOOP, dict(existing))
            if _incoming_generation_older(existing, incoming):
                return WriteDecision(NOOP, dict(existing))
            return WriteDecision("APPLY", _merge_remine(existing, incoming))
        annotation = _operator_review_annotation(incoming)
        if annotation is not None:
            # The stop is persisted visibly beside the untouched payload; the
            # CONFIRMED write-once guarantee still holds.
            annotated = dict(existing)
            annotated[OPERATOR_REVIEW_KEY] = annotation
            return WriteDecision("APPLY", annotated)
        # Anything not in the exception table is a NO-OP against a confirmation.
        return WriteDecision(NOOP, dict(existing))

    if in_state == CONFIRMED:
        return WriteDecision("APPLY", _with_coherent_identity(dict(incoming)))
    # Non-confirmed records may still move between in-flight/terminal states,
    # but a delayed reorg timeout may not erase preserved payloads.
    if ex_state == REORG_PENDING_STATE and in_state not in REORG_STATES:
        return WriteDecision(NOOP, dict(existing))
    return WriteDecision("APPLY", dict(incoming))


# ---------------------------------------------------------------------------
# Reorg reconciliation and the wall-clock horizon.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReorgEvidence:
    stored: Mapping[str, Any] = field(default_factory=dict)
    receipt: ReceiptEvidence | None = None
    receipt_check_failed: bool = False
    required_confirmations: int = 1
    identity_problem: str | None = None
    identity_detail: str | None = None
    event_problem: str | None = None
    event_outcome: str | None = None
    event_detail: str | None = None
    invalidated_block_hash: str | None = None
    invalidated_block_number: int | None = None
    now: float = 0.0
    horizon_seconds: float | None = None
    pending_since: float | None = None


def _horizon_expired(evidence: ReorgEvidence) -> bool:
    if evidence.pending_since is None or evidence.horizon_seconds is None:
        return False
    return evidence.now - float(evidence.pending_since) >= float(
        evidence.horizon_seconds
    )


def _reorg_pending_record(
    evidence: ReorgEvidence, *, reason: str = REORG_PENDING_STATE
) -> dict[str, Any]:
    record = dict(evidence.stored)
    record.update(
        {
            "state": REORG_PENDING_STATE,
            "reason": reason,
            "invalidated_block_hash": evidence.invalidated_block_hash,
            "invalidated_block_number": evidence.invalidated_block_number,
        }
    )
    if evidence.pending_since is None:
        record["reorg_pending_since"] = evidence.now
    else:
        record["reorg_pending_since"] = evidence.pending_since
    record.pop("resubmit_ready", None)
    record.pop("recovery", None)
    return record


def decide_reorg(evidence: ReorgEvidence) -> ActionDecision:
    """Apply the exception table to a stored confirmation or pending record."""
    receipt = evidence.receipt
    pending_since = evidence.pending_since
    if pending_since is None:
        pending_since = evidence.stored.get("reorg_pending_since")
    effective = ReorgEvidence(
        **{
            **evidence.__dict__,
            "pending_since": pending_since,
        }
    )

    if receipt is not None and receipt.present:
        if receipt.status is not None and int(receipt.status) == 0:
            reverted = dict(evidence.stored)
            reverted.update(
                {
                    "state": REORG_REVERTED_STATE,
                    "reason": REORG_REVERTED_STATE,
                    "reorg_receipt": _receipt_mapping(receipt),
                    "reverted_block_hash": receipt.block_hash,
                    "reverted_block_number": receipt.block_number,
                }
            )
            reverted.pop("reorg_pending_since", None)
            reverted.pop("resubmit_ready", None)
            reverted.pop("recovery", None)
            return ActionDecision(REORG_REVERTED_STOP, REORG_REVERTED_STATE, reverted)
        # A status-1 re-mine must pass every canonical confirmation check; only
        # then does it restore CONFIRMED from the preserved payload.
        confirmation = decide_confirmation(
            ConfirmationEvidence(
                kind=str(evidence.stored.get("kind")),
                stored=evidence.stored,
                receipt=receipt,
                required_confirmations=evidence.required_confirmations,
                identity_problem=evidence.identity_problem,
                identity_detail=evidence.identity_detail,
                event_problem=evidence.event_problem,
                event_outcome=evidence.event_outcome,
                event_detail=evidence.event_detail,
            )
        )
        if confirmation.kind == CONFIRM:
            merged = _merge_remine(evidence.stored, dict(confirmation.mutation or {}))
            merged["_reorg_restore"] = True
            return ActionDecision(CONFIRM, None, merged)
        if confirmation.kind == PENDING:
            pending = _reorg_pending_record(effective)
            pending["reason"] = "AWAITING_CONFIRMATIONS"
            return ActionDecision(REORG_PENDING, "AWAITING_CONFIRMATIONS", pending)
        if confirmation.kind == UNCERTAIN and confirmation.reason == "REORG_ROLLBACK":
            return ActionDecision(
                REORG_PENDING, REORG_PENDING_STATE, _reorg_pending_record(effective)
            )
        # Identity stops, event failures and mismatches are typed and never a
        # blind CONFIRMED. The preserved payload stays for inspection.
        mutation = dict(evidence.stored)
        mutation.update(confirmation.mutation or {})
        mutation.update(
            {
                "invalidated_block_hash": evidence.invalidated_block_hash,
                "invalidated_block_number": evidence.invalidated_block_number,
                "reorg_receipt": _receipt_mapping(receipt),
            }
        )
        return ActionDecision(confirmation.kind, confirmation.reason, mutation)

    if _horizon_expired(effective):
        # The horizon advances on wall time even when receipts are unavailable:
        # expiry is a typed operator stop, never an automated rebroadcast.
        lost = dict(evidence.stored)
        lost.update({"state": REORG_LOST_STATE, "reason": REORG_LOST_STATE})
        lost.pop("reorg_pending_since", None)
        lost.pop("resubmit_ready", None)
        lost.pop("recovery", None)
        return ActionDecision(REORG_LOST_STOP, REORG_LOST_STATE, lost)

    return ActionDecision(
        REORG_PENDING, REORG_PENDING_STATE, _reorg_pending_record(effective)
    )


def _receipt_mapping(receipt: ReceiptEvidence) -> dict[str, Any]:
    return {
        "transactionHash": receipt.tx_hash,
        "blockNumber": (
            hex(receipt.block_number) if receipt.block_number is not None else None
        ),
        "blockHash": receipt.block_hash,
        "status": "0x1" if receipt.status == 1 else "0x0",
        "from": None,
        "to": None,
    }


# ---------------------------------------------------------------------------
# In-flight reconciliation.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InFlightEvidence:
    stored: Mapping[str, Any] = field(default_factory=dict)
    receipt: ReceiptEvidence | None = None
    receipt_check_failed: bool = False
    decision_receipt: ReceiptEvidence | None = None
    decision_nonce: int | None = None
    decision_nonce_available: bool = True
    latest_nonce: int | None = None
    stored_nonce: int | None = None
    tx_in_flight: bool = False
    now: float = 0.0
    replacement_after: float = 30.0
    effect_reconstructable: bool = False


def decide_in_flight(evidence: InFlightEvidence) -> ActionDecision:
    """Choose the one next act for an in-flight record, per clauses 5 and 8."""
    stored = evidence.stored
    state = stored.get("state")
    if state not in IN_FLIGHT_STATES:
        return ActionDecision(NOOP, None, dict(stored))

    receipt = evidence.receipt
    if receipt is not None and receipt.present:
        return ActionDecision(CONFIRM, None, dict(stored))
    if receipt is not None and receipt.error:
        return ActionDecision(UNCERTAIN, receipt.error, dict(stored))
    if evidence.receipt_check_failed:
        return ActionDecision(PENDING, None, dict(stored))

    if not _identity_set(stored):
        # Clause 8: a hashless record cannot have been broadcast. Reconcile by
        # event/identity where an effect exists; otherwise the intent is
        # retryable, never stuck.
        if evidence.effect_reconstructable:
            return ActionDecision(RECONCILE, "NO_RECEIPT", dict(stored))
        if stored.get("resubmit_ready") or stored.get("reason") == "REORG_ROLLBACK":
            return ActionDecision(REPLACE_FRESH_NONCE, None, dict(stored))
        return ActionDecision(FAILED, "NO_SUBMISSION_EVIDENCE", dict(stored))

    if evidence.latest_nonce is None:
        return ActionDecision(PENDING, None, dict(stored))
    if evidence.stored_nonce is None:
        # Without a recorded nonce a replacement could double-send.
        return ActionDecision(PENDING, None, dict(stored))
    if evidence.latest_nonce > evidence.stored_nonce:
        return ActionDecision(RECONCILE, "NO_RECEIPT", dict(stored))
    if evidence.tx_in_flight:
        return ActionDecision(PENDING, None, dict(stored))

    # Clause 5: re-read the live receipt and nonce at the decision point.
    if evidence.decision_receipt is not None and evidence.decision_receipt.present:
        return ActionDecision(CONFIRM, None, dict(stored))
    if not evidence.decision_nonce_available or evidence.decision_nonce is None:
        return ActionDecision(PENDING, None, dict(stored))
    if evidence.decision_nonce > evidence.stored_nonce:
        return ActionDecision(RECONCILE, "NO_RECEIPT", dict(stored))
    if state == "SUBMITTED":
        return ActionDecision(REBROADCAST, None, dict(stored))
    submitted_at = float(stored.get("submitted_at") or 0.0)
    if (
        stored.get("resubmit_ready")
        or stored.get("reason") == "REORG_ROLLBACK"
        or evidence.now - submitted_at >= evidence.replacement_after
    ):
        return ActionDecision(REPLACE, None, dict(stored))
    return ActionDecision(PENDING, None, dict(stored))


# ---------------------------------------------------------------------------
# The send gate: one verified identity per signing region.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SendIdentityEvidence:
    live_chain_id: int | None = None
    vault_chain_id: int | None = None
    expected_chain_id: str | int | None = None
    live_check_failed: bool = False


def decide_send_identity(
    evidence: SendIdentityEvidence,
) -> tuple[str, str, int | None]:
    """Return (state, reason, verified_chain_id) for one signing region."""
    if evidence.live_check_failed or evidence.live_chain_id is None:
        return "UNCERTAIN", "RPC_UNAVAILABLE", None
    if evidence.vault_chain_id is None:
        return "UNCERTAIN", "IDENTITY_UNAVAILABLE", None
    if int(evidence.vault_chain_id) != int(evidence.live_chain_id):
        return "MISMATCH", "WRONG_CHAIN_ID", None
    if evidence.expected_chain_id is not None:
        try:
            stored = int(evidence.expected_chain_id)
        except (TypeError, ValueError):
            return "MISMATCH", "WRONG_CHAIN_ID", None
        if stored != int(evidence.vault_chain_id):
            return "MISMATCH", "WRONG_CHAIN_ID", None
    return "OK", None, int(evidence.vault_chain_id)


# ---------------------------------------------------------------------------
# The single action-state entry point.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionEvidence:
    """The complete snapshot for one action-state decision."""

    stored: Mapping[str, Any] = field(default_factory=dict)
    receipt: ReceiptEvidence | None = None
    receipt_check_failed: bool = False
    required_confirmations: int = 1
    identity_problem: str | None = None
    identity_detail: str | None = None
    event_problem: str | None = None
    event_outcome: str | None = None
    event_detail: str | None = None
    invalidated_block_hash: str | None = None
    invalidated_block_number: int | None = None
    now: float = 0.0
    horizon_seconds: float | None = None
    pending_since: float | None = None
    latest_nonce: int | None = None
    stored_nonce: int | None = None
    tx_in_flight: bool = False
    decision_receipt: ReceiptEvidence | None = None
    decision_nonce: int | None = None
    decision_nonce_available: bool = True
    replacement_after: float = 30.0
    effect_reconstructable: bool = False
    existing: Mapping[str, Any] | None = None
    incoming: Mapping[str, Any] | None = None
    send_identity: SendIdentityEvidence | None = None


def decide_action(evidence: ActionEvidence) -> ActionDecision:
    """One entry point for every action-state decision.

    This is the dispatcher the callers (and the matrix) use: the evidence
    snapshot is complete, so no caller interprets it. Write funnels and the
    send gate enter here too, with their evidence in the same snapshot.
    """
    if evidence.incoming is not None:
        write = decide_write(evidence.existing, evidence.incoming, now=evidence.now)
        return ActionDecision(write.kind, None, dict(write.record))
    if evidence.send_identity is not None:
        state, reason, chain_id = decide_send_identity(evidence.send_identity)
        return ActionDecision(state, reason, payload={"chain_id": chain_id})

    stored = evidence.stored
    state = stored.get("state")

    terminal = _terminal_stop(stored)
    if terminal is not None:
        return terminal

    invalidated_hash = evidence.invalidated_block_hash or stored.get(
        "invalidated_block_hash"
    )
    reorg_marker = bool(
        invalidated_hash
        or stored.get("reorg_receipt")
        or stored.get("reorg_pending_since") is not None
    )
    invalidated_number = (
        evidence.invalidated_block_number
        if evidence.invalidated_block_number is not None
        else stored.get("invalidated_block_number")
    )
    pending_since = (
        evidence.pending_since
        if evidence.pending_since is not None
        else stored.get("reorg_pending_since")
    )
    reorg_evidence = ReorgEvidence(
        stored=stored,
        receipt=evidence.receipt,
        receipt_check_failed=evidence.receipt_check_failed,
        required_confirmations=evidence.required_confirmations,
        identity_problem=evidence.identity_problem,
        identity_detail=evidence.identity_detail,
        event_problem=evidence.event_problem,
        event_outcome=evidence.event_outcome,
        event_detail=evidence.event_detail,
        invalidated_block_hash=invalidated_hash,
        invalidated_block_number=invalidated_number,
        now=evidence.now,
        horizon_seconds=evidence.horizon_seconds,
        pending_since=pending_since,
    )
    if state in REORG_STATES or reorg_marker:
        return decide_reorg(reorg_evidence)

    if state == CONFIRMED:
        if evidence.receipt is not None and evidence.receipt.present:
            return decide_reorg(reorg_evidence)
        return ActionDecision(NOOP, None, dict(stored))

    if state == "FAILED":
        reason = stored.get("reason")
        if reason in RETRYABLE_REASONS:
            return ActionDecision(RETRY, reason, dict(stored))
        return ActionDecision(FAILED, reason, dict(stored))

    if state not in IN_FLIGHT_STATES:
        return ActionDecision(NOOP, None, dict(stored))

    if evidence.receipt is not None and evidence.receipt.present:
        return decide_confirmation(
            ConfirmationEvidence(
                kind=str(stored.get("kind")),
                stored=stored,
                receipt=evidence.receipt,
                required_confirmations=evidence.required_confirmations,
                identity_problem=evidence.identity_problem,
                identity_detail=evidence.identity_detail,
                event_problem=evidence.event_problem,
                event_outcome=evidence.event_outcome,
                event_detail=evidence.event_detail,
            )
        )

    return decide_in_flight(
        InFlightEvidence(
            stored=stored,
            receipt=evidence.receipt,
            receipt_check_failed=evidence.receipt_check_failed,
            decision_receipt=evidence.decision_receipt,
            decision_nonce=evidence.decision_nonce,
            decision_nonce_available=evidence.decision_nonce_available,
            latest_nonce=evidence.latest_nonce,
            stored_nonce=evidence.stored_nonce,
            tx_in_flight=evidence.tx_in_flight,
            now=evidence.now,
            replacement_after=evidence.replacement_after,
            effect_reconstructable=evidence.effect_reconstructable,
        )
    )
