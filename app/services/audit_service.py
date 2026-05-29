"""
Audit service: centralised helper to append audit log entries.

IMPORTANT: This module ONLY ever calls db.add(AuditLog(...)).
It NEVER issues UPDATE or DELETE against audit_logs.
This is the single place where audit entries are created, making it easy
to audit the auditor.
"""

from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from app.models import AuditLog, AuditAction


def append_audit(
    db: Session,
    *,
    actor_id: str,
    action: AuditAction,
    claim_id: Optional[str] = None,
    old_value: Optional[Dict[str, Any]] = None,
    new_value: Optional[Dict[str, Any]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> AuditLog:
    """
    Create and stage an audit log entry within the current transaction.
    The caller is responsible for committing (or rolling back) the transaction.
    Because this is always called inside the same transaction as the state
    change, atomicity is guaranteed: if the transaction rolls back, the
    audit entry is also rolled back.
    """
    entry = AuditLog(
        claim_id=claim_id,
        actor_id=actor_id,
        action=action,
        old_value=old_value,
        new_value=new_value,
        metadata_=metadata,
    )
    db.add(entry)
    return entry
