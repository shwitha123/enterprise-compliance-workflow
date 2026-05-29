
f# One-Page Summary — Enterprise Compliance Workflow System

**Candidate**: Ashwitha Alladi  
**Assignment**: Backend Developer — Enterprise Compliance Workflow System

---

## What I Built

A fully functional FastAPI backend implementing a corporate expense-claim approval workflow with:

- **Role-based access control** across three roles: Employee, Finance Reviewer, Finance Controller.
- **State machine** enforcing the full claim lifecycle: DRAFT → SUBMITTED → APPROVED → FINALIZED (and CHANGES_REQUESTED / REJECTED branches).
- **Immutable audit trail** — every state change, evidence upload, comment, and finalization is recorded in an append-only `audit_logs` table. The single write path (`append_audit()`) ensures no code path can update or delete audit entries.
- **Optimistic locking** via a `version` column on the `claims` table. Concurrent reviewer actions on the same claim result in a `409 Conflict` for the second writer, preventing lost updates.
- **Transactional atomicity** — all state changes (claim update + status history + audit log + comment) are wrapped in a single SQLAlchemy transaction. Partial updates are impossible.
- **Evidence sufficiency rules** — a pluggable rule engine (`EVIDENCE_RULES` list) checks evidence before approval. Rules cover: minimum evidence count, receipt requirement for claims >$100, travel/meal-specific requirements.
- **Evidence reuse detection** — SHA-256 content hashing detects when the same file is uploaded to multiple claims. Reuse flags are created automatically and can be assessed by reviewers.
- **Manual finalization policy (Option A)** — Finance Controllers explicitly finalize APPROVED claims, providing clear audit accountability.

**Tech stack**: Python 3.11, FastAPI, SQLAlchemy 2, SQLite (PostgreSQL-ready), Alembic, Pydantic v2.

---

## High-Level Architecture

```
HTTP Request
    │
    ▼
FastAPI Router (app/routes/)
    │  Role guard (dependencies.py)
    │  Request validation (schemas.py / Pydantic)
    ▼
Service Layer (app/services/)
    │  claim_service.py   — state machine, optimistic locking, atomicity
    │  audit_service.py   — append_audit() — single write path
    │  evidence_service.py — sufficiency rule engine
    ▼
SQLAlchemy ORM (app/models.py)
    │  Single transaction: claim + history + audit + comment
    ▼
SQLite / PostgreSQL
```

---

## What I Would Do Differently With More Time

1. **Real file storage**: Integrate with AWS S3 or GCS. Store the object key in `evidence.storage_key`. Stream file downloads via pre-signed URLs.
2. **JWT authentication**: Replace the `X-User-ID` header with proper JWT tokens and a `/auth/login` endpoint.
3. **PostgreSQL + DB-level audit protection**: Apply `REVOKE UPDATE, DELETE ON audit_logs FROM app_user` at the database level. Add a trigger that raises an error on any attempt to modify audit rows.
4. **Audit hash chain**: Hash each audit entry with the hash of the previous entry (like a blockchain). Store the chain hash in `metadata`. On retrieval, verify the chain to detect tampering.
5. **Background job for stale APPROVED claims**: Alert controllers when APPROVED claims have not been finalized within N days.
6. **Comprehensive test suite**: Unit tests for the state machine, evidence rules, and optimistic locking. Integration tests for the full claim lifecycle.
7. **Pagination**: Add `limit`/`offset` to list endpoints for large datasets.
8. **Delegation**: Allow employees to delegate claim visibility to colleagues.

---

## Assumptions & Ambiguities Resolved

| Ambiguity | Resolution |
|-----------|------------|
| File storage for evidence | Metadata only (name, size, hash, MIME). Actual bytes not persisted — noted as a known limitation. |
| Authentication mechanism | Header-based (`X-User-ID`) for evaluator convenience. Documented as a placeholder for JWT. |
| Evidence "deletion" | Soft-delete (`is_deleted=True`) to preserve audit integrity. Hard deletes are never issued. |
| Finalization policy | Option A (manual) chosen for stronger audit accountability. |
| Evidence reuse blocking | Reuse is flagged but not blocked — reviewer decides legitimacy (e.g., group event receipt). |
| CHANGES_REQUESTED → editable | Treated as an editable state (same as DRAFT) so employees can update fields before resubmitting. |
