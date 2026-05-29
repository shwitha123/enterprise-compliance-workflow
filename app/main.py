"""
Enterprise Compliance Workflow System — FastAPI application entry point.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.database import engine, Base
from app.routes import users, claims

# Create all tables on startup (in production, use Alembic migrations)
Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="Enterprise Compliance Workflow System",
    description=(
        "Backend API for a corporate expense-claim approval workflow. "
        "Enforces strict audit compliance, role-based access control, "
        "and immutable decision tracking."
    ),
    version="1.0.0",
    contact={
        "name": "Ashwitha Alladi",
        "email": "ashwithaalladi2@gmail.com",
    },
)

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(users.router)
app.include_router(claims.router)


# ---------------------------------------------------------------------------
# Global exception handlers
# ---------------------------------------------------------------------------

@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError):
    return JSONResponse(
        status_code=409,
        content={"detail": "Database integrity error. Possible duplicate or constraint violation."},
    )


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.get("/health", tags=["Health"])
def health_check():
    """Health check endpoint."""
    try:
        from sqlalchemy import text
        from app.database import SessionLocal
        db = SessionLocal()
        db.execute(text("SELECT 1"))
        db.close()
        db_status = "ok"
    except Exception as e:
        db_status = f"error: {str(e)}"

    return {"status": "ok", "database": db_status}


# ---------------------------------------------------------------------------
# Root
# ---------------------------------------------------------------------------

@app.get("/", tags=["Root"])
def root():
    return {
        "message": "Enterprise Compliance Workflow System",
        "docs": "/docs",
        "redoc": "/redoc",
        "health": "/health",
    }
