"""
SQLAlchemy ORM models for the Enterprise Compliance Workflow System.

Key design decisions:
- All timestamps are stored in UTC.
- audit_logs has no update/delete triggers; enforced at application layer + DB permissions.
- claims uses a 'version' column for optimistic locking.
- evidence is immutable after insert (no update/delete in application code).
- reviewer_comments are immutable after insert.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Column, String, Integer, Float, Boolean, Text, DateTime,
    ForeignKey, Enum as SAEnum, JSON, UniqueConstraint, Index
)
from sqlalchemy.orm import relationship

from app.database import Base
import enum


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)  # store naive UTC


def new_uuid():
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class UserRole(str, enum.Enum):
    EMPLOYEE = "EMPLOYEE"
    REVIEWER = "REVIEWER"
    CONTROLLER = "CONTROLLER"


class ClaimStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    RESUBMITTED = "RESUBMITTED"
    APPROVED = "APPROVED"
    FINALIZED = "FINALIZED"
    REJECTED = "REJECTED"


class AuditAction(str, enum.Enum):
    CLAIM_CREATED = "CLAIM_CREATED"
    CLAIM_EDITED = "CLAIM_EDITED"
    CLAIM_SUBMITTED = "CLAIM_SUBMITTED"
    CLAIM_RESUBMITTED = "CLAIM_RESUBMITTED"
    EVIDENCE_ATTACHED = "EVIDENCE_ATTACHED"
    EVIDENCE_REMOVED = "EVIDENCE_REMOVED"
    EVIDENCE_REUSE_FLAGGED = "EVIDENCE_REUSE_FLAGGED"
    CLAIM_REVIEWED = "CLAIM_REVIEWED"
    COMMENT_ADDED = "COMMENT_ADDED"
    CLAIM_FINALIZED = "CLAIM_FINALIZED"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class User(Base):
    __tablename__ = "users"

    id = Column(String(36), primary_key=True, default=new_uuid)
    name = Column(String(255), nullable=False)
    email = Column(String(255), unique=True, nullable=False, index=True)
    role = Column(SAEnum(UserRole), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    # Relationships
    claims = relationship("Claim", back_populates="employee", foreign_keys="Claim.employee_id")
    audit_logs = relationship("AuditLog", back_populates="actor")
    comments = relationship("ReviewerComment", back_populates="reviewer")
    uploaded_evidence = relationship("Evidence", back_populates="uploaded_by")


class Claim(Base):
    __tablename__ = "claims"

    id = Column(String(36), primary_key=True, default=new_uuid)
    employee_id = Column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    status = Column(SAEnum(ClaimStatus), nullable=False, default=ClaimStatus.DRAFT)
    amount = Column(Float, nullable=False)
    description = Column(Text, nullable=False)
    purpose = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    finalized_at = Column(DateTime, nullable=True)

    # Optimistic locking: incremented on every state-changing update.
    # If two reviewers fetch version=3 and both try to update, the second
    # will find version=4 (already incremented by the first) and get a 409.
    version = Column(Integer, nullable=False, default=1)

    # Relationships
    employee = relationship("User", back_populates="claims", foreign_keys=[employee_id])
    status_history = relationship("ClaimStatusHistory", back_populates="claim", order_by="ClaimStatusHistory.changed_at")
    comments = relationship("ReviewerComment", back_populates="claim", order_by="ReviewerComment.created_at")
    audit_logs = relationship("AuditLog", back_populates="claim", order_by="AuditLog.timestamp")
    evidence = relationship("Evidence", back_populates="claim", order_by="Evidence.uploaded_at")


class ClaimStatusHistory(Base):
    """
    Immutable record of every status transition.
    No UPDATE or DELETE is ever issued against this table in application code.
    """
    __tablename__ = "claim_status_history"

    id = Column(String(36), primary_key=True, default=new_uuid)
    claim_id = Column(String(36), ForeignKey("claims.id"), nullable=False, index=True)
    old_status = Column(SAEnum(ClaimStatus), nullable=True)   # null for initial creation
    new_status = Column(SAEnum(ClaimStatus), nullable=False)
    changed_by_id = Column(String(36), ForeignKey("users.id"), nullable=False)
    changed_at = Column(DateTime, default=utcnow, nullable=False)
    reason = Column(Text, nullable=True)

    # Relationships
    claim = relationship("Claim", back_populates="status_history")
    changed_by = relationship("User")


class ReviewerComment(Base):
    """
    Immutable comments added by reviewers.
    No UPDATE or DELETE is ever issued against this table in application code.
    """
    __tablename__ = "reviewer_comments"

    id = Column(String(36), primary_key=True, default=new_uuid)
    claim_id = Column(String(36), ForeignKey("claims.id"), nullable=False, index=True)
    reviewer_id = Column(String(36), ForeignKey("users.id"), nullable=False)
    comment_text = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    # Relationships
    claim = relationship("Claim", back_populates="comments")
    reviewer = relationship("User", back_populates="comments")


class AuditLog(Base):
    """
    Append-only audit trail.
    Application code NEVER issues UPDATE or DELETE against this table.
    In production, DB-level permissions should revoke UPDATE/DELETE on this table.
    """
    __tablename__ = "audit_logs"

    id = Column(String(36), primary_key=True, default=new_uuid)
    claim_id = Column(String(36), ForeignKey("claims.id"), nullable=True, index=True)
    actor_id = Column(String(36), ForeignKey("users.id"), nullable=False)
    action = Column(SAEnum(AuditAction), nullable=False)
    timestamp = Column(DateTime, default=utcnow, nullable=False, index=True)
    old_value = Column(JSON, nullable=True)   # JSON snapshot of prior state
    new_value = Column(JSON, nullable=True)   # JSON snapshot of new state
    metadata_ = Column("metadata", JSON, nullable=True)  # extra context

    # Relationships
    claim = relationship("Claim", back_populates="audit_logs")
    actor = relationship("User", back_populates="audit_logs")


class Evidence(Base):
    """
    Immutable evidence attachments.
    Once inserted, no UPDATE or DELETE is issued in application code.
    content_hash (SHA-256) allows deduplication and tamper detection.
    """
    __tablename__ = "evidence"

    id = Column(String(36), primary_key=True, default=new_uuid)
    claim_id = Column(String(36), ForeignKey("claims.id"), nullable=False, index=True)
    file_name = Column(Text, nullable=False)
    file_size = Column(Integer, nullable=False)   # bytes
    content_hash = Column(String(64), nullable=False, index=True)  # SHA-256 hex
    mime_type = Column(String(128), nullable=False)
    uploaded_by_id = Column(String(36), ForeignKey("users.id"), nullable=False)
    uploaded_at = Column(DateTime, default=utcnow, nullable=False)
    # Soft-delete flag: we never hard-delete evidence; we mark it removed
    # so the audit trail remains intact.
    is_deleted = Column(Boolean, default=False, nullable=False)
    deleted_at = Column(DateTime, nullable=True)

    # Relationships
    claim = relationship("Claim", back_populates="evidence")
    uploaded_by = relationship("User", back_populates="uploaded_evidence")
    reuse_flags = relationship(
        "EvidenceReuseFlag",
        primaryjoin="or_(Evidence.id==EvidenceReuseFlag.evidence_id)",
        foreign_keys="EvidenceReuseFlag.evidence_id",
        back_populates="evidence"
    )


class EvidenceReuseFlag(Base):
    """
    Tracks when the same evidence (same content_hash) appears in multiple claims.
    Reviewer must assess whether the reuse is legitimate or suspicious.
    """
    __tablename__ = "evidence_reuse_flags"

    id = Column(String(36), primary_key=True, default=new_uuid)
    evidence_id = Column(String(36), ForeignKey("evidence.id"), nullable=False, index=True)
    primary_claim_id = Column(String(36), ForeignKey("claims.id"), nullable=False)
    secondary_claim_id = Column(String(36), ForeignKey("claims.id"), nullable=False)
    flagged_by_id = Column(String(36), ForeignKey("users.id"), nullable=False)
    flagged_at = Column(DateTime, default=utcnow, nullable=False)
    reviewer_notes = Column(Text, nullable=True)
    resolved = Column(Boolean, default=False, nullable=False)
    resolution_notes = Column(Text, nullable=True)
    is_legitimate = Column(Boolean, nullable=True)  # True=legitimate, False=fraud

    # Relationships
    evidence = relationship("Evidence", back_populates="reuse_flags", foreign_keys=[evidence_id])
    primary_claim = relationship("Claim", foreign_keys=[primary_claim_id])
    secondary_claim = relationship("Claim", foreign_keys=[secondary_claim_id])
    flagged_by = relationship("User")

    __table_args__ = (
        UniqueConstraint("evidence_id", "secondary_claim_id", name="uq_evidence_secondary_claim"),
    )
