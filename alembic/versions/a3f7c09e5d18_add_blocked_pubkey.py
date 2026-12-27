"""add blocked_pubkey

Revision ID: a3f7c09e5d18
Revises: e2c7a4d9f1b6
Create Date: 2026-12-27 12:00:00.000000

Accounts our services don't show, held at rank 0 (app/services/blocked_service.py).
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "a3f7c09e5d18"
down_revision = "e2c7a4d9f1b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        "blocked_pubkey",
        sa.Column("pubkey", sa.String(), primary_key=True),
        sa.Column("case_ref", sa.String(), nullable=True),
        sa.Column("added_by", sa.String(), nullable=True),
        sa.Column(
            "zero_requested_at", sa.DateTime(), nullable=False, server_default=now
        ),
        sa.Column("last_zeroed_at", sa.DateTime(), nullable=True),
        sa.Column("last_zero_report", JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=now),
    )


def downgrade() -> None:
    op.drop_table("blocked_pubkey")
