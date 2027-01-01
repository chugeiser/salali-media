"""Persist queued job payloads.

Revision ID: 3a4f6c0d8e10
Revises: cc2cedaab35d
"""

import sqlalchemy as sa
from alembic import op

revision = "3a4f6c0d8e10"
down_revision = "cc2cedaab35d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("jobs", sa.Column("payload", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("jobs", "payload")
