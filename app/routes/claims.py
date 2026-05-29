"""
Claim endpoints for employees, reviewers, and controllers.
"""

import hashlib
import io
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import (
    get_current_user, require_employee, require_reviewer,
    require_controller, require_employee_or_reviewer,
)
from app.models import (
    Claim, ClaimStatus, Evidence, EvidenceReuseFlag,
    AuditLog, AuditAction, User, UserRole
)
from app.schemas import (
    ClaimCreate, ClaimUpdate, ClaimOut, ClaimDetailOut,
    ReviewRequest, CommentCreate, CommentOut,
    EvidenceOut, EvidenceReuseFlagCreate, ReuseFlagOut,
    StatusHistoryOut, AuditLogOut, FinalizeRequest,
)
from app.services import claim_service
from app.services.audit_service import append_audit
from app.services.evidence_service import check_evidence_sufficiency

router = APIRouter(prefix="/claims", tags=["Claims"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_claim_or_404(db: Session, claim_id: str) -> Claim:
    claim = db.query(Claim).filter(Claim.id == claim_id).first()
    if not claim:
        raise HTTPException(status_code=404, detail=f"Claim {claim_id} not found.")
    return claim


def _assert_can_view_claim(claim: Claim, user: User):
    """Employees can only view their own claims. Reviewers/Controllers see all."""
    if user.role == UserRole.EMPLOYEE and claim.employee_id != user.id:
        raise HTTPException(status_code=403, detail="You do not have permission to view this claim.")


# ---------------------------------------------------------------------------
# Employee: create claim
# ---------------------------------------------------------------------------

@router.post("", response_model=ClaimOut, status_code=201)
def create_claim(
    payload: ClaimCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_employee),
):
    """
    Create a new expense claim in DRAFT state.
    Only employees can create claims.
    """
    claim = claim_service.create_claim(
        db,
        employee=current_user,
        amount=payload.amount,
        description=payload.description,
        purpose=payload.purpose,
    )
    return claim


# ---------------------------------------------------------------------------
# Employee: edit claim
# ---------------------------------------------------------------------------

@router.patch("/{claim_id}", response_model=ClaimOut)
def edit_claim(
    claim_id: str,
    payload: ClaimUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_employee),
):
    """
    Partially update a claim. Only allowed in DRAFT or CHANGES_REQUESTED state.
    Only the owning employee may edit.
    Returns 409 if the claim is not in an editable state.
    """
    claim = _get_claim_or_404(db, claim_id)
    return claim_service.edit_claim(
        db,
        claim=claim,
        actor=current_user,
        amount=payload.amount,
        description=payload.description,
        purpose=payload.purpose,
    )


# ---------------------------------------------------------------------------
# Employee: submit claim
# ---------------------------------------------------------------------------

@router.post("/{claim_id}/submit", response_model=ClaimOut)
def submit_claim(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_employee),
):
    """
    Submit a DRAFT claim (→ SUBMITTED) or resubmit after CHANGES_REQUESTED (→ RESUBMITTED).
    Requires at least one evidence attachment.
    """
    claim = _get_claim_or_404(db, claim_id)
    return claim_service.submit_claim(db, claim=claim, actor=current_user)


# ---------------------------------------------------------------------------
# Evidence: upload
# ---------------------------------------------------------------------------

@router.post("/{claim_id}/evidence", response_model=EvidenceOut, status_code=201)
def upload_evidence(
    claim_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_employee),
):
    """
    Upload evidence (receipt, invoice, etc.) to a claim.
    Only allowed in DRAFT or CHANGES_REQUESTED state.
    Computes SHA-256 content hash for deduplication and tamper detection.
    Automatically flags evidence reuse if the same hash exists in another claim.
    """
    claim = _get_claim_or_404(db, claim_id)

    if claim.employee_id != current_user.id:
        raise HTTPException(status_code=403, detail="You can only upload evidence to your own claims.")

    if claim.status not in {ClaimStatus.DRAFT, ClaimStatus.CHANGES_REQUESTED}:
        raise HTTPException(
            status_code=409,
            detail=f"Evidence can only be added in DRAFT or CHANGES_REQUESTED state. "
                   f"Current state: {claim.status.value}",
        )

    # Read file and compute SHA-256 hash
    content = file.file.read()
    content_hash = hashlib.sha256(content).hexdigest()
    file_size = len(content)

    # Count existing active evidence for audit log
    existing_count = db.query(Evidence).filter(
        Evidence.claim_id == claim_id, Evidence.is_deleted == False
    ).count()

    evidence = Evidence(
        claim_id=claim_id,
        file_name=file.filename or "unknown",
        file_size=file_size,
        content_hash=content_hash,
        mime_type=file.content_type or "application/octet-stream",
        uploaded_by_id=current_user.id,
    )
    db.add(evidence)
    db.flush()  # get evidence.id

    # Check for evidence reuse: same hash used in a different claim
    duplicate_evidence = (
        db.query(Evidence)
        .filter(
            Evidence.content_hash == content_hash,
            Evidence.claim_id != claim_id,
            Evidence.is_deleted == False,
        )
        .all()
    )

    reuse_flags_created = []
    for dup in duplicate_evidence:
        # Avoid duplicate flags
        existing_flag = db.query(EvidenceReuseFlag).filter(
            EvidenceReuseFlag.evidence_id == dup.id,
            EvidenceReuseFlag.secondary_claim_id == claim_id,
        ).first()
        if not existing_flag:
            flag = EvidenceReuseFlag(
                evidence_id=dup.id,
                primary_claim_id=dup.claim_id,
                secondary_claim_id=claim_id,
                flagged_by_id=current_user.id,
                reviewer_notes="Auto-flagged: same content hash detected in multiple claims.",
                resolved=False,
            )
            db.add(flag)
            reuse_flags_created.append(dup.claim_id)

    append_audit(
        db,
        actor_id=current_user.id,
        action=AuditAction.EVIDENCE_ATTACHED,
        claim_id=claim_id,
        old_value={"evidence_count": existing_count},
        new_value={
            "evidence_count": existing_count + 1,
            "new_evidence_id": evidence.id,
            "file_name": evidence.file_name,
            "content_hash": content_hash,
            "reuse_detected_in_claims": reuse_flags_created,
        },
    )

    db.commit()
    db.refresh(evidence)
    return evidence


# ---------------------------------------------------------------------------
# Evidence: list
# ---------------------------------------------------------------------------

@router.get("/{claim_id}/evidence", response_model=List[EvidenceOut])
def list_evidence(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Fetch all evidence attached to a claim (including reuse flags)."""
    claim = _get_claim_or_404(db, claim_id)
    _assert_can_view_claim(claim, current_user)
    return [e for e in claim.evidence if not e.is_deleted]


# ---------------------------------------------------------------------------
# Evidence: get single (download metadata; actual file storage is out of scope)
# ---------------------------------------------------------------------------

@router.get("/{claim_id}/evidence/{evidence_id}", response_model=EvidenceOut)
def get_evidence(
    claim_id: str,
    evidence_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Fetch metadata for a specific evidence file."""
    claim = _get_claim_or_404(db, claim_id)
    _assert_can_view_claim(claim, current_user)

    evidence = db.query(Evidence).filter(
        Evidence.id == evidence_id,
        Evidence.claim_id == claim_id,
        Evidence.is_deleted == False,
    ).first()
    if not evidence:
        raise HTTPException(status_code=404, detail="Evidence not found.")
    return evidence


# ---------------------------------------------------------------------------
# Evidence: soft-delete (only in DRAFT/CHANGES_REQUESTED)
# ---------------------------------------------------------------------------

@router.delete("/{claim_id}/evidence/{evidence_id}")
def delete_evidence(
    claim_id: str,
    evidence_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_employee),
):
    """
    Soft-delete evidence from a claim.
    Only allowed in DRAFT or CHANGES_REQUESTED state.
    We never hard-delete evidence; we mark it as deleted to preserve audit integrity.
    """
    claim = _get_claim_or_404(db, claim_id)

    if claim.employee_id != current_user.id:
        raise HTTPException(status_code=403, detail="You can only remove evidence from your own claims.")

    if claim.status not in {ClaimStatus.DRAFT, ClaimStatus.CHANGES_REQUESTED}:
        raise HTTPException(
            status_code=409,
            detail=f"Evidence can only be removed in DRAFT or CHANGES_REQUESTED state. "
                   f"Current state: {claim.status.value}",
        )

    evidence = db.query(Evidence).filter(
        Evidence.id == evidence_id,
        Evidence.claim_id == claim_id,
        Evidence.is_deleted == False,
    ).first()
    if not evidence:
        raise HTTPException(status_code=404, detail="Evidence not found.")

    from datetime import datetime, timezone
    evidence.is_deleted = True
    evidence.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)

    append_audit(
        db,
        actor_id=current_user.id,
        action=AuditAction.EVIDENCE_REMOVED,
        claim_id=claim_id,
        old_value={"evidence_id": evidence_id, "file_name": evidence.file_name},
        new_value={"evidence_id": evidence_id, "is_deleted": True},
    )

    db.commit()
    return {"message": "Evidence removed successfully.", "evidence_id": evidence_id}


# ---------------------------------------------------------------------------
# Evidence reuse: check
# ---------------------------------------------------------------------------

@router.get("/{claim_id}/evidence/{evidence_id}/reuse")
def check_evidence_reuse(
    claim_id: str,
    evidence_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Check if evidence is reused across claims.
    Returns all claims using evidence with the same content hash.
    """
    claim = _get_claim_or_404(db, claim_id)
    _assert_can_view_claim(claim, current_user)

    evidence = db.query(Evidence).filter(
        Evidence.id == evidence_id,
        Evidence.claim_id == claim_id,
    ).first()
    if not evidence:
        raise HTTPException(status_code=404, detail="Evidence not found.")

    # Find all evidence with the same hash
    same_hash = db.query(Evidence).filter(
        Evidence.content_hash == evidence.content_hash,
        Evidence.is_deleted == False,
    ).all()

    claim_ids = list({e.claim_id for e in same_hash})
    flags = db.query(EvidenceReuseFlag).filter(
        EvidenceReuseFlag.evidence_id == evidence_id
    ).all()

    return {
        "evidence_id": evidence_id,
        "content_hash": evidence.content_hash,
        "primary_claim": claim_id,
        "other_claims": [c for c in claim_ids if c != claim_id],
        "flagged": len(claim_ids) > 1,
        "reuse_flags": [
            {
                "id": f.id,
                "secondary_claim_id": f.secondary_claim_id,
                "resolved": f.resolved,
                "is_legitimate": f.is_legitimate,
                "reviewer_notes": f.reviewer_notes,
            }
            for f in flags
        ],
    }


# ---------------------------------------------------------------------------
# Evidence reuse: flag (reviewer action)
# ---------------------------------------------------------------------------

@router.post("/{claim_id}/evidence/{evidence_id}/flag-reuse", response_model=ReuseFlagOut, status_code=201)
def flag_evidence_reuse(
    claim_id: str,
    evidence_id: str,
    payload: EvidenceReuseFlagCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_reviewer),
):
    """
    Reviewer flags evidence reuse and assesses if it is legitimate or suspicious.
    """
    claim = _get_claim_or_404(db, claim_id)

    evidence = db.query(Evidence).filter(
        Evidence.id == evidence_id,
        Evidence.claim_id == claim_id,
    ).first()
    if not evidence:
        raise HTTPException(status_code=404, detail="Evidence not found.")

    # Check secondary claim exists
    secondary = db.query(Claim).filter(Claim.id == payload.secondary_claim_id).first()
    if not secondary:
        raise HTTPException(status_code=404, detail="Secondary claim not found.")

    # Upsert: update existing flag or create new
    existing = db.query(EvidenceReuseFlag).filter(
        EvidenceReuseFlag.evidence_id == evidence_id,
        EvidenceReuseFlag.secondary_claim_id == payload.secondary_claim_id,
    ).first()

    if existing:
        existing.is_legitimate = payload.is_legitimate
        existing.reviewer_notes = payload.reviewer_notes
        existing.resolved = True
        existing.resolution_notes = "Reviewed by " + current_user.name
        existing.flagged_by_id = current_user.id
        flag = existing
    else:
        flag = EvidenceReuseFlag(
            evidence_id=evidence_id,
            primary_claim_id=claim_id,
            secondary_claim_id=payload.secondary_claim_id,
            flagged_by_id=current_user.id,
            reviewer_notes=payload.reviewer_notes,
            resolved=True,
            resolution_notes="Reviewed by " + current_user.name,
            is_legitimate=payload.is_legitimate,
        )
        db.add(flag)

    append_audit(
        db,
        actor_id=current_user.id,
        action=AuditAction.EVIDENCE_REUSE_FLAGGED,
        claim_id=claim_id,
        old_value={"evidence_id": evidence_id, "used_in_claims": [claim_id]},
        new_value={
            "evidence_id": evidence_id,
            "used_in_claims": [claim_id, payload.secondary_claim_id],
            "flagged": True,
            "is_legitimate": payload.is_legitimate,
            "reviewer_notes": payload.reviewer_notes,
        },
    )

    db.commit()
    db.refresh(flag)
    return flag


# ---------------------------------------------------------------------------
# Reviewer: list reviewable claims
# ---------------------------------------------------------------------------

@router.get("", response_model=List[ClaimOut])
def list_claims(
    status: Optional[str] = Query(None, description="Comma-separated statuses to filter by"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    List claims.
    - Employees see only their own claims.
    - Reviewers/Controllers see all claims, optionally filtered by status.
    """
    query = db.query(Claim)

    if current_user.role == UserRole.EMPLOYEE:
        query = query.filter(Claim.employee_id == current_user.id)

    if status:
        statuses = [s.strip().upper() for s in status.split(",")]
        valid = {s.value for s in ClaimStatus}
        invalid = [s for s in statuses if s not in valid]
        if invalid:
            raise HTTPException(status_code=400, detail=f"Invalid status values: {invalid}")
        query = query.filter(Claim.status.in_(statuses))

    return query.order_by(Claim.created_at.desc()).all()


# ---------------------------------------------------------------------------
# Get single claim
# ---------------------------------------------------------------------------

@router.get("/{claim_id}", response_model=ClaimDetailOut)
def get_claim(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get full claim details including evidence and comments."""
    claim = _get_claim_or_404(db, claim_id)
    _assert_can_view_claim(claim, current_user)
    return claim


# ---------------------------------------------------------------------------
# Reviewer: review claim
# ---------------------------------------------------------------------------

@router.post("/{claim_id}/review", response_model=ClaimOut)
def review_claim(
    claim_id: str,
    payload: ReviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_reviewer),
):
    """
    Finance Reviewer transitions a claim to APPROVED, CHANGES_REQUESTED, or REJECTED.
    Uses optimistic locking to prevent concurrent conflicting reviews.
    Cannot approve without sufficient evidence.
    """
    claim = _get_claim_or_404(db, claim_id)
    return claim_service.review_claim(
        db,
        claim=claim,
        reviewer=current_user,
        decision=payload.decision,
        remarks=payload.remarks,
    )


# ---------------------------------------------------------------------------
# Reviewer: add comment
# ---------------------------------------------------------------------------

@router.post("/{claim_id}/comment", response_model=CommentOut, status_code=201)
def add_comment(
    claim_id: str,
    payload: CommentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_reviewer),
):
    """Add an immutable comment to a claim without changing its status."""
    claim = _get_claim_or_404(db, claim_id)
    return claim_service.add_comment(db, claim=claim, reviewer=current_user, comment_text=payload.comment)


# ---------------------------------------------------------------------------
# Claim history
# ---------------------------------------------------------------------------

@router.get("/{claim_id}/history", response_model=List[StatusHistoryOut])
def get_claim_history(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get the full status transition history for a claim."""
    claim = _get_claim_or_404(db, claim_id)
    _assert_can_view_claim(claim, current_user)
    return claim.status_history


# ---------------------------------------------------------------------------
# Controller: finalize claim
# ---------------------------------------------------------------------------

@router.post("/{claim_id}/finalize", response_model=ClaimOut)
def finalize_claim(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_controller),
):
    """
    Finance Controller finalizes an APPROVED claim → FINALIZED (terminal state).
    Finalization policy: MANUAL (Option A).
    Only a Finance Controller can invoke this endpoint.
    """
    claim = _get_claim_or_404(db, claim_id)
    return claim_service.finalize_claim(db, claim=claim, controller=current_user)


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------

@router.get("/{claim_id}/audit", response_model=List[AuditLogOut])
def get_audit_trail(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Fetch the immutable audit trail for a claim.
    Entries are returned in chronological order.
    """
    claim = _get_claim_or_404(db, claim_id)
    _assert_can_view_claim(claim, current_user)

    logs = (
        db.query(AuditLog)
        .filter(AuditLog.claim_id == claim_id)
        .order_by(AuditLog.timestamp.asc())
        .all()
    )
    return logs
