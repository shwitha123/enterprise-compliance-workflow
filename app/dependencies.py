"""
FastAPI dependencies: authentication simulation via X-User-ID header.

In a real system this would be JWT/OAuth2. For this assignment we use a
simple header-based approach so the evaluator can test all roles easily.
"""

from fastapi import Header, HTTPException, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User, UserRole


def get_current_user(
    x_user_id: str = Header(..., description="Authenticated user ID"),
    db: Session = Depends(get_db),
) -> User:
    """
    Resolve the current user from the X-User-ID header.
    Returns the User ORM object or raises 401/404.
    """
    user = db.query(User).filter(User.id == x_user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found or not authenticated")
    return user


def require_employee(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.EMPLOYEE:
        raise HTTPException(status_code=403, detail="Only employees can perform this action")
    return current_user


def require_reviewer(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.REVIEWER:
        raise HTTPException(status_code=403, detail="Only finance reviewers can perform this action")
    return current_user


def require_controller(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.CONTROLLER:
        raise HTTPException(status_code=403, detail="Only finance controllers can perform this action")
    return current_user


def require_employee_or_reviewer(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role not in (UserRole.EMPLOYEE, UserRole.REVIEWER, UserRole.CONTROLLER):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    return current_user
