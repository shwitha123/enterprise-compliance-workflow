"""
Core claim business logic: state transitions, locking, atomicity.

Concurrency strategy: OPTIMISTIC LOCKING via the `version` column.
- Every state-changing update increments `version`.
- The UPDATE WHERE clause includes `version = expected_version`.
- If 0 rows are affected, another transaction already modified the claim
  → raise HTTP 409 Conflict so the client can re-fetch and retry.

Transactional atomicity:
- All operations (claim update, status_history insert, audit_log insert,
  comment insert) happen inside a single SQLAlchemy session transaction.
- The caller commits once at the end; any failure triggers a full rollback.
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import (
    Claim, ClaimStatus, ClaimStatusHistory, ReviewerComment,
    AuditAction, User, UserRole
)
from app.services.audit_service import append_audit
from app.services.evidence_service import check_evidence_sufficiency


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Valid state transitions
# ---------------------------------------------------------------------------

VALID_TRANSITIONS = {
    ClaimStatus.DRAFT: {ClaimStatus.SUBMITTED},
    ClaimStatus.SUBMITTED: {ClaimStatus.APPROVED, ClaimStatus.CHANGES_REQUESTED, ClaimStatus.REJECTED},
    ClaimStatus.CHANGES_REQUESTED: {ClaimStatus.RESUBMITTED},
    ClaimStatus.RESUBMITTED: {ClaimStatus.APPROVED, ClaimStatus.CHANGES_REQUESTED, ClaimStatus.REJECTED},
    ClaimStatus.APPROVED: {ClaimStatus.FINALIZED},
    ClaimStatus.FINALIZED: set(),   # terminal
    ClaimStatus.REJECTED: set(),    # terminal
}

EDITABLE_STATES = {ClaimStatus.DRAFT, ClaimStatus.CHANGES_REQUESTED}
REVIEWABLE_STATES = {ClaimStatus.SUBMITTED, ClaimStatus.RESUBMITTED}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _assert_valid_transition(current: ClaimStatus, target: ClaimStatus):
    allowed = VALID_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot transition claim from {current} to {target}. "
                   f"Allowed transitions: {[s.value for s in allowed]}",
        )


def _optimistic_update(db: Session, claim: Claim, expected_version: int) -> Claim:
    """
    Perform an optimistic-lock update.
    Issues: UPDATE claims SET ... WHERE id=? AND version=?
    If 0 rows updated → conflict.
    """
    new_version = expected_version + 1
    rows_updated = (
        db.query(Claim)
        .filter(Claim.id == claim.id, Claim.version == expected_version)
        .update(
            {
                "status": claim.status,
                "amount": claim.amount,
                "description": claim.description,
                "purpose": claim.purpose,
                "updated_at": utcnow(),
                "finalized_at": claim.finalized_at,
                "version": new_version,
            },
            synchronize_session="fetch",
        )
    )
    if rows_updated == 0:
        raise HTTPException(
            status_code=409,
            detail="Conflict: the claim was modified by another request. "
                   "Please re-fetch the claim and retry.",
        )
    claim.version = new_version
    return claim


def _insert_status_history(
    db: Session,
    claim_id: str,
    old_status: Optional[ClaimStatus],
    new_status: ClaimStatus,
    changed_by_id: str,
    reason: Optional[str] = None,
):
    history = ClaimStatusHistory(
        claim_id=claim_id,
        old_status=old_status,
        new_status=new_status,
        changed_by_id=changed_by_id,
        reason=reason,
    )
    db.add(history)
    return history


# ---------------------------------------------------------------------------
# Public service functions
# ---------------------------------------------------------------------------

def create_claim(db: Session, employee: User, amount: float, description: str, purpose: str) -> Claim:
    """Create a new claim in DRAFT state. Atomic: claim + status_history + audit_log."""
    claim = Claim(
        employee_id=employee.id,
        status=ClaimStatus.DRAFT,
        amount=amount,
        description=description,
        purpose=purpose,
    )
    db.add(claim)
    db.flush()  # get claim.id without committing

    _insert_status_history(db, claim.id, None, ClaimStatus.DRAFT, employee.id)

    append_audit(
        db,
        actor_id=employee.id,
        action=AuditAction.CLAIM_CREATED,
        claim_id=claim.id,
        old_value=None,
        new_value={
            "claim_id": claim.id,
            "status": ClaimStatus.DRAFT.value,
            "amount": amount,
            "description": description,
            "purpose": purpose,
        },
    )

    db.commit()
    db.refresh(claim)
    return claim


def edit_claim(
    db: Session,
    claim: Claim,
    actor: User,
    amount: Optional[float] = None,
    description: Optional[str] = None,
    purpose: Optional[str] = None,
) -> Claim:
    """Edit a DRAFT or CHANGES_REQUESTED claim. Only the owning employee may edit."""
    if claim.status not in EDITABLE_STATES:
        raise HTTPException(
            status_code=409,
            detail=f"Claim cannot be edited in state {claim.status.value}. "
                   f"Only DRAFT and CHANGES_REQUESTED claims are editable.",
        )
    if claim.employee_id != actor.id:
        raise HTTPException(status_code=403, detail="You can only edit your own claims.")

    old_snapshot = {
        "amount": claim.amount,
        "description": claim.description,
        "purpose": claim.purpose,
        "status": claim.status.value,
    }

    expected_version = claim.version
    if amount is not None:
        claim.amount = amount
    if description is not None:
        claim.description = description
    if purpose is not None:
        claim.purpose = purpose

    _optimistic_update(db, claim, expected_version)

    append_audit(
        db,
        actor_id=actor.id,
        action=AuditAction.CLAIM_EDITED,
        claim_id=claim.id,
        old_value=old_snapshot,
        new_value={
            "amount": claim.amount,
            "description": claim.description,
            "purpose": claim.purpose,
            "status": claim.status.value,
        },
    )

    db.commit()
    db.refresh(claim)
    return claim


def submit_claim(db: Session, claim: Claim, actor: User) -> Claim:
    """
    Transition DRAFT → SUBMITTED or CHANGES_REQUESTED → RESUBMITTED.
    Validates: actor is the owning employee, claim has at least one evidence.
    """
    if claim.employee_id != actor.id:
        raise HTTPException(status_code=403, detail="You can only submit your own claims.")

    # Determine target state
    if claim.status == ClaimStatus.DRAFT:
        target = ClaimStatus.SUBMITTED
        action = AuditAction.CLAIM_SUBMITTED
    elif claim.status == ClaimStatus.CHANGES_REQUESTED:
        target = ClaimStatus.RESUBMITTED
        action = AuditAction.CLAIM_RESUBMITTED
    else:
        raise HTTPException(
            status_code=409,
            detail=f"Claim in state {claim.status.value} cannot be submitted. "
                   "Only DRAFT or CHANGES_REQUESTED claims can be submitted.",
        )

    # Evidence check: at least one active evidence required before submission
    active_evidence = [e for e in claim.evidence if not e.is_deleted]
    if len(active_evidence) == 0:
        raise HTTPException(
            status_code=409,
            detail="Cannot submit claim: at least one evidence file must be attached.",
        )

    old_status = claim.status
    expected_version = claim.version
    claim.status = target

    _optimistic_update(db, claim, expected_version)
    _insert_status_history(db, claim.id, old_status, target, actor.id)

    append_audit(
        db,
        actor_id=actor.id,
        action=action,
        claim_id=claim.id,
        old_value={"status": old_status.value},
        new_value={"status": target.value},
    )

    db.commit()
    db.refresh(claim)
    return claim


def review_claim(
    db: Session,
    claim: Claim,
    reviewer: User,
    decision: str,
    remarks: str,
) -> Claim:
    """
    Finance Reviewer transitions SUBMITTED/RESUBMITTED → APPROVED/CHANGES_REQUESTED/REJECTED.

    Concurrency: optimistic locking ensures two reviewers cannot simultaneously
    transition the same claim. The second reviewer gets HTTP 409.

    Evidence sufficiency: APPROVED requires sufficient evidence.
    """
    if reviewer.role != UserRole.REVIEWER:
        raise HTTPException(status_code=403, detail="Only finance reviewers can review claims.")

    if claim.status not in REVIEWABLE_STATES:
        raise HTTPException(
            status_code=409,
            detail=f"Claim in state {claim.status.value} is not reviewable. "
                   "Only SUBMITTED or RESUBMITTED claims can be reviewed.",
        )

    target_map = {
        "APPROVED": ClaimStatus.APPROVED,
        "CHANGES_REQUESTED": ClaimStatus.CHANGES_REQUESTED,
        "REJECTED": ClaimStatus.REJECTED,
    }
    target = target_map.get(decision)
    if target is None:
        raise HTTPException(status_code=400, detail=f"Invalid decision: {decision}")

    _assert_valid_transition(claim.status, target)

    # Evidence sufficiency check before approval
    if target == ClaimStatus.APPROVED:
        violations = check_evidence_sufficiency(claim, claim.evidence)
        if violations:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Cannot approve: evidence is insufficient.",
                    "violations": violations,
                },
            )

    old_status = claim.status
    expected_version = claim.version
    claim.status = target

    # Optimistic lock update
    _optimistic_update(db, claim, expected_version)

    # Status history
    _insert_status_history(db, claim.id, old_status, target, reviewer.id, reason=remarks)

    # Reviewer comment (immutable)
    comment = ReviewerComment(
        claim_id=claim.id,
        reviewer_id=reviewer.id,
        comment_text=remarks,
    )
    db.add(comment)

    # Audit log
    append_audit(
        db,
        actor_id=reviewer.id,
        action=AuditAction.CLAIM_REVIEWED,
        claim_id=claim.id,
        old_value={"status": old_status.value},
        new_value={
            "status": target.value,
            "decision": decision,
            "remarks": remarks,
            "evidence_checked": True,
        },
    )

    db.commit()
    db.refresh(claim)
    return claim


def finalize_claim(db: Session, claim: Claim, controller: User) -> Claim:
    """
    Finance Controller finalizes an APPROVED claim → FINALIZED (terminal).
    Manual finalization policy (Option A): explicit controller action required.
    """
    if controller.role != UserRole.CONTROLLER:
        raise HTTPException(status_code=403, detail="Only finance controllers can finalize claims.")

    if claim.status != ClaimStatus.APPROVED:
        raise HTTPException(
            status_code=409,
            detail=f"Only APPROVED claims can be finalized. Current state: {claim.status.value}",
        )

    old_status = claim.status
    expected_version = claim.version
    claim.status = ClaimStatus.FINALIZED
    claim.finalized_at = utcnow()

    _optimistic_update(db, claim, expected_version)
    _insert_status_history(db, claim.id, old_status, ClaimStatus.FINALIZED, controller.id)

    append_audit(
        db,
        actor_id=controller.id,
        action=AuditAction.CLAIM_FINALIZED,
        claim_id=claim.id,
        old_value={"status": old_status.value},
        new_value={"status": ClaimStatus.FINALIZED.value, "finalized_at": claim.finalized_at.isoformat()},
    )

    db.commit()
    db.refresh(claim)
    return claim


def add_comment(db: Session, claim: Claim, reviewer: User, comment_text: str) -> ReviewerComment:
    """Add an immutable comment to a claim (no status change)."""
    comment = ReviewerComment(
        claim_id=claim.id,
        reviewer_id=reviewer.id,
        comment_text=comment_text,
    )
    db.add(comment)

    append_audit(
        db,
        actor_id=reviewer.id,
        action=AuditAction.COMMENT_ADDED,
        claim_id=claim.id,
        old_value=None,
        new_value={"comment": comment_text},
    )

    db.commit()
    db.refresh(comment)
    return comment
