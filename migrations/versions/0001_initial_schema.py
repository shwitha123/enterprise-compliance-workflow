"""Initial schema

Revision ID: 0001
Revises:
Create Date: 2026-05-29
"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    # All tables are created via SQLAlchemy metadata in app startup.
    # This migration is a placeholder for Alembic tracking.
    pass


def downgrade():
    pass
