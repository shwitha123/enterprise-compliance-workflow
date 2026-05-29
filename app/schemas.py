"""
Pydantic schemas for request/response validation.
"""

from __future__ import annotations
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, EmailStr, Field, field_validator
from app.models import UserRole, ClaimStatus, AuditAction


# ---------------------------------------------------------------------------
# User schemas
# ---------------------------------------------------------------------------

class UserCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    email: EmailStr
    role: UserRole


class UserOut(BaseModel):
    id: str
    name: str
    email: str
    role: UserRole
    created_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Claim schemas
# ---------------------------------------------------------------------------

class ClaimCreate(BaseModel):
    amount: float = Field(..., gt=0, description="Claim amount in USD, must be positive")
    description: str = Field(..., min_length=1, max_length=2000)
    purpose: str = Field(..., min_length=1, max_length=255)


class ClaimUpdate(BaseModel):
    amount: Optional[float] = Field(None, gt=0)
    description: Optional[str] = Field(None, min_length=1, max_length=2000)
    purpose: Optional[str] = Field(None, min_length=1, max_length=255)


class ClaimOut(BaseModel):
    id: str
    employee_id: str
    status: ClaimStatus
    amount: float
    description: str
    purpose: str
    created_at: datetime
    updated_at: datetime
    finalized_at: Optional[datetime]
    version: int

    model_config = {"from_attributes": True}


class ClaimDetailOut(ClaimOut):
    employee: UserOut
    evidence: List[EvidenceOut] = []
    comments: List[CommentOut] = []

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Evidence schemas
# ---------------------------------------------------------------------------

class EvidenceOut(BaseModel):
    id: str
    claim_id: str
    file_name: str
    file_size: int
    content_hash: str
    mime_type: str
    uploaded_by_id: str
    uploaded_at: datetime
    is_deleted: bool
    reuse_flags: List[ReuseFlagOut] = []

    model_config = {"from_attributes": True}


class EvidenceReuseFlagCreate(BaseModel):
    evidence_id: str
    secondary_claim_id: str
    is_legitimate: bool
    reviewer_notes: Optional[str] = None


class ReuseFlagOut(BaseModel):
    id: str
    evidence_id: str
    primary_claim_id: str
    secondary_claim_id: str
    flagged_by_id: str
    flagged_at: datetime
    reviewer_notes: Optional[str]
    resolved: bool
    resolution_notes: Optional[str]
    is_legitimate: Optional[bool]

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Review schemas
# ---------------------------------------------------------------------------

class ReviewDecision(str):
    APPROVED = "APPROVED"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    REJECTED = "REJECTED"


class ReviewRequest(BaseModel):
    decision: str = Field(..., description="APPROVED | CHANGES_REQUESTED | REJECTED")
    remarks: str = Field(..., min_length=1, max_length=2000)

    @field_validator("decision")
    @classmethod
    def validate_decision(cls, v: str) -> str:
        allowed = {"APPROVED", "CHANGES_REQUESTED", "REJECTED"}
        if v not in allowed:
            raise ValueError(f"decision must be one of {allowed}")
        return v


class CommentCreate(BaseModel):
    comment: str = Field(..., min_length=1, max_length=2000)


class CommentOut(BaseModel):
    id: str
    claim_id: str
    reviewer_id: str
    comment_text: str
    created_at: datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Status history schema
# ---------------------------------------------------------------------------

class StatusHistoryOut(BaseModel):
    id: str
    claim_id: str
    old_status: Optional[ClaimStatus]
    new_status: ClaimStatus
    changed_by_id: str
    changed_at: datetime
    reason: Optional[str]

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Audit log schema
# ---------------------------------------------------------------------------

class AuditLogOut(BaseModel):
    id: str
    claim_id: Optional[str]
    actor_id: str
    action: AuditAction
    timestamp: datetime
    old_value: Optional[Dict[str, Any]]
    new_value: Optional[Dict[str, Any]]
    metadata_: Optional[Dict[str, Any]] = Field(None, alias="metadata")

    model_config = {"from_attributes": True, "populate_by_name": True}


# ---------------------------------------------------------------------------
# Finalize schema
# ---------------------------------------------------------------------------

class FinalizeRequest(BaseModel):
    pass  # body is optional / empty for manual finalization


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

class HealthOut(BaseModel):
    status: str
    database: str


# Resolve forward references
ClaimDetailOut.model_rebuild()
EvidenceOut.model_rebuild()
