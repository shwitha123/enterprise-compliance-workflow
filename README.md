# Enterprise Compliance Workflow System

A backend API for a corporate expense-claim approval workflow that enforces strict audit compliance, role-based access control, and immutable decision tracking.

**Stack**: Python 3.11 · FastAPI · SQLAlchemy 2 · SQLite (swappable to PostgreSQL) · Alembic

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Seed the database with test users

```bash
python seed.py
```

This creates four users and prints their IDs. Copy the IDs — you will use them as the `X-User-ID` header in every request.

### 3. Start the server

```bash
uvicorn app.main:app --reload
```

Server runs at `http://localhost:8000`.  
Interactive docs: `http://localhost:8000/docs`

### 4. (Optional) Run Alembic migrations

```bash
alembic upgrade head
```

---

## Authentication

Authentication is simulated via the `X-User-ID` HTTP header. Pass the UUID of the acting user with every request.

```
X-User-ID: <user-uuid>
```

In production this would be replaced with JWT/OAuth2.

---

## Project Structure

```
enterprise/
├── app/
│   ├── main.py              # FastAPI app, router registration, startup
│   ├── database.py          # SQLAlchemy engine, session, Base
│   ├── models.py            # ORM models (all tables)
│   ├── schemas.py           # Pydantic request/response schemas
│   ├── dependencies.py      # Auth dependencies (role guards)
│   ├── routes/
│   │   ├── users.py         # POST /users, GET /users
│   │   └── claims.py        # All claim, evidence, review, finalize endpoints
│   └── services/
│       ├── claim_service.py     # State machine, locking, atomicity
│       ├── audit_service.py     # Append-only audit log helper
│       └── evidence_service.py  # Evidence sufficiency rules
├── migrations/              # Alembic migration scripts
├── seed.py                  # Test data seeder
├── requirements.txt
├── alembic.ini
├── README.md
└── SUMMARY.md
```

---

## API Endpoints

### Users
| Method | Path | Role | Description |
|--------|------|------|-------------|
| POST | `/users` | Any | Create a user (seeding) |
| GET | `/users` | Any | List all users |

### Claims — Employee
| Method | Path | Role | Description |
|--------|------|------|-------------|
| POST | `/claims` | Employee | Create claim (DRAFT) |
| PATCH | `/claims/{id}` | Employee | Edit claim (DRAFT/CHANGES_REQUESTED only) |
| POST | `/claims/{id}/submit` | Employee | Submit claim |
| POST | `/claims/{id}/evidence` | Employee | Upload evidence file |
| DELETE | `/claims/{id}/evidence/{eid}` | Employee | Soft-delete evidence |

### Claims — Reviewer
| Method | Path | Role | Description |
|--------|------|------|-------------|
| GET | `/claims?status=SUBMITTED,RESUBMITTED` | Reviewer | List reviewable claims |
| POST | `/claims/{id}/review` | Reviewer | Approve / Request changes / Reject |
| POST | `/claims/{id}/comment` | Reviewer | Add immutable comment |
| POST | `/claims/{id}/evidence/{eid}/flag-reuse` | Reviewer | Flag evidence reuse |

### Claims — Controller
| Method | Path | Role | Description |
|--------|------|------|-------------|
| POST | `/claims/{id}/finalize` | Controller | Finalize an APPROVED claim |

### General
| Method | Path | Role | Description |
|--------|------|------|-------------|
| GET | `/claims` | All | List claims (employees see own; reviewers/controllers see all) |
| GET | `/claims/{id}` | All | Get claim detail |
| GET | `/claims/{id}/history` | All | Status transition history |
| GET | `/claims/{id}/audit` | All | Immutable audit trail |
| GET | `/claims/{id}/evidence` | All | List evidence |
| GET | `/claims/{id}/evidence/{eid}` | All | Get evidence metadata |
| GET | `/claims/{id}/evidence/{eid}/reuse` | All | Check evidence reuse |
| GET | `/health` | Any | Health check |

---

## Claim State Machine

```
DRAFT
  └─► SUBMITTED          (employee submits)
        ├─► APPROVED      (reviewer approves)
        │     └─► FINALIZED  (controller finalizes — terminal)
        ├─► CHANGES_REQUESTED  (reviewer requests changes)
        │     └─► RESUBMITTED  (employee resubmits)
        │           └─► (same as SUBMITTED — enters review cycle again)
        └─► REJECTED      (terminal)
```

Invalid transitions return `HTTP 409 Conflict`.

---

## Architectural Constraints

### 1. Append-Only Audit Log

**Requirement**: Audit logs must be append-only. No modification or deletion of audit history is permitted.

**Approach chosen**: Application-layer enforcement + single write path.

**Implementation**:

- The `audit_logs` table has no `updated_at` column and no ORM `update()` calls anywhere in the codebase.
- All audit writes go through a single function: `app/services/audit_service.py → append_audit()`. This function only ever calls `db.add(AuditLog(...))`. It never calls `db.query(AuditLog).update(...)` or `db.delete(...)`.
- In production (PostgreSQL), revoke UPDATE and DELETE privileges on the `audit_logs` table from the application database user:
  ```sql
  REVOKE UPDATE, DELETE ON audit_logs FROM app_user;
  GRANT INSERT, SELECT ON audit_logs TO app_user;
  ```
- Optionally, a database trigger can raise an error on any UPDATE/DELETE attempt:
  ```sql
  CREATE RULE no_update_audit AS ON UPDATE TO audit_logs DO INSTEAD NOTHING;
  CREATE RULE no_delete_audit AS ON DELETE TO audit_logs DO INSTEAD NOTHING;
  ```

**Trade-offs**:
- Pros: Simple, auditable, single code path to review.
- Cons: Application-layer enforcement can be bypassed by a DBA with superuser access. In high-security environments, combine with PostgreSQL row-level security and audit the DBA actions separately.

**Edge cases considered**:
- Admin backdoor: Even if an admin has DB access, the application user's permissions prevent modification.
- Accidental schema migration: Alembic migrations are reviewed before running; no `DROP COLUMN` or `UPDATE` on `audit_logs` is permitted.
- Tamper detection (optional extension): Each audit entry's `id` (UUID) and `timestamp` can be chained with a hash of the previous entry to form a verifiable chain. Not implemented here but the schema supports it via the `metadata` JSON column.

---

### 2. Concurrency Safety

**Requirement**: Two reviewers must not simultaneously transition the same claim to conflicting states.

**Approach chosen**: Optimistic Locking via a `version` column.

**Implementation**:

Every `Claim` row has a `version` integer (starts at 1). Every state-changing update uses this pattern in `app/services/claim_service.py → _optimistic_update()`:

```python
rows_updated = (
    db.query(Claim)
    .filter(Claim.id == claim.id, Claim.version == expected_version)
    .update({"status": new_status, "version": expected_version + 1, ...})
)
if rows_updated == 0:
    raise HTTPException(409, "Conflict: claim was modified by another request.")
```

**Scenario**:
1. Reviewer A fetches claim #123 (version=3, status=SUBMITTED).
2. Reviewer B fetches claim #123 (version=3, status=SUBMITTED).
3. Reviewer A approves → `UPDATE ... WHERE version=3` succeeds → version becomes 4.
4. Reviewer B requests changes → `UPDATE ... WHERE version=3` finds 0 rows (version is now 4) → HTTP 409 returned.
5. Reviewer B re-fetches the claim (now APPROVED, version=4) and sees the conflict.

**Trade-offs**:
- Pros: Non-blocking; no lock contention; scales well under read-heavy load.
- Cons: Requires the client to handle 409 and retry. Under very high write contention, retries can accumulate.
- Alternative (pessimistic): `SELECT ... FOR UPDATE` locks the row for the duration of the transaction. Simpler but causes contention. Suitable for PostgreSQL in low-concurrency scenarios.

---

### 3. Transactional Atomicity

**Requirement**: State transitions, status history inserts, and audit log inserts must occur atomically.

**Implementation**:

SQLAlchemy's session is used as the unit of work. All related operations are staged with `db.add()` and `db.flush()` (to get IDs without committing), then committed once with `db.commit()`. If any step raises an exception, the session is rolled back automatically (FastAPI's dependency injection closes the session, which triggers rollback on uncommitted transactions).

Example from `review_claim()`:
```python
# 1. Update claim status (optimistic lock)
_optimistic_update(db, claim, expected_version)
# 2. Insert status history
_insert_status_history(db, claim.id, old_status, target, reviewer.id, reason=remarks)
# 3. Insert reviewer comment
db.add(ReviewerComment(...))
# 4. Insert audit log
append_audit(db, ...)
# All four succeed or all four roll back:
db.commit()
```

**Failure scenario handled**:
- If the audit log insert fails (e.g., DB full), the `db.commit()` raises an exception.
- The session is not committed → the claim status update, status history, and comment are all rolled back.
- The claim remains in its previous state. No partial update occurs.

**Database isolation level**: SQLite default (SERIALIZABLE for writes). For PostgreSQL, use `READ COMMITTED` (default) which is sufficient for optimistic locking.

---

### 4. Evidence Sufficiency

**Requirement**: A claim cannot be approved without evidence meeting minimum requirements.

**Implementation**:

Rules are defined as individual functions in `app/services/evidence_service.py` and registered in `EVIDENCE_RULES`:

| Rule | Condition | Requirement |
|------|-----------|-------------|
| Minimum evidence | Always | At least 1 active evidence file |
| Large claim receipt | Amount > $100 | Receipt or invoice (PDF/image) |
| Travel receipt | Purpose contains "travel" | Receipt (PDF/image) |
| Meal invoice | Purpose contains "meal" | Invoice (PDF) |

Before transitioning to APPROVED, `check_evidence_sufficiency()` runs all rules and collects violations:

```python
violations = check_evidence_sufficiency(claim, claim.evidence)
if violations:
    raise HTTPException(409, {"message": "Cannot approve", "violations": violations})
```

**Extensibility**: Add a new rule function and append it to `EVIDENCE_RULES`. No other code changes needed.

**Submission check**: A claim also cannot be submitted without at least one evidence file (checked in `submit_claim()`).

---

## Finalization Policy

**Choice: Option A — Manual Finalization**

**Reasoning**:
- In a compliance context, explicit controller intent is valuable. An auditor can point to a specific controller action (with timestamp and actor ID) as the moment a claim was locked.
- Automatic finalization (Option B) introduces timing dependencies and requires a background job, adding operational complexity (job failures, missed transitions, duplicate runs).
- The audit log records `CLAIM_FINALIZED` with `actor_id = controller.id`, providing clear accountability.

**Trade-off acknowledged**: Manual finalization requires the controller to act. If the controller is unavailable, APPROVED claims remain in limbo. Mitigation: add a dashboard alert for APPROVED claims older than N days.

**Endpoint**: `POST /claims/{id}/finalize` — only callable by `CONTROLLER` role.

---

## Validation Rules Summary

| Rule | HTTP Code |
|------|-----------|
| Edit claim not in DRAFT/CHANGES_REQUESTED | 409 |
| Employee edits another employee's claim | 403 |
| Submit without evidence | 409 |
| Review a DRAFT claim | 409 |
| Approve without sufficient evidence | 409 |
| Reviewer tries to finalize | 403 |
| Finalize a non-APPROVED claim | 409 |
| Employee views another employee's claim | 403 |
| Invalid state transition | 409 |
| Concurrent modification (version mismatch) | 409 |

---

## Known Limitations & Assumptions

1. **File storage**: Evidence files are not persisted to disk or object storage. The system stores metadata (name, size, hash, MIME type). In production, integrate with S3/GCS and store the object key in the `evidence` table.
2. **Authentication**: Header-based (`X-User-ID`) for simplicity. Replace with JWT in production.
3. **SQLite**: Used for portability. For production, use PostgreSQL and apply DB-level `REVOKE UPDATE, DELETE ON audit_logs`.
4. **Evidence soft-delete**: Evidence is never hard-deleted; `is_deleted=True` is set. This preserves the audit trail even when evidence is "removed" before submission.
5. **Delegation**: Employee claim delegation (viewing another employee's claims) is not implemented.
