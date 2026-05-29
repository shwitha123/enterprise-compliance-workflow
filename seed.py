"""
Seed script: creates sample users for testing all three roles.
Run: python seed.py
"""

import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from app.database import SessionLocal, engine, Base
from app.models import User, UserRole

Base.metadata.create_all(bind=engine)

SEED_USERS = [
    {"name": "Alice Employee", "email": "alice@example.com", "role": UserRole.EMPLOYEE},
    {"name": "Bob Employee",   "email": "bob@example.com",   "role": UserRole.EMPLOYEE},
    {"name": "Carol Reviewer", "email": "carol@example.com", "role": UserRole.REVIEWER},
    {"name": "Dave Controller","email": "dave@example.com",  "role": UserRole.CONTROLLER},
]

db = SessionLocal()
created = []
for u in SEED_USERS:
    existing = db.query(User).filter(User.email == u["email"]).first()
    if not existing:
        user = User(**u)
        db.add(user)
        db.flush()
        created.append(user)

db.commit()

# Print all users
all_users = db.query(User).all()
print("\n=== Seeded Users ===")
for u in all_users:
    print(f"  ID: {u.id}  Name: {u.name:<20}  Role: {u.role.value:<12}  Email: {u.email}")

db.close()
print("\nUse the ID values above as the X-User-ID header in API requests.")
