"""drop observerwhitelist

Revision ID: e5b7a9c1d3f2
Revises: d2c4f6a8b1e3
Create Date: 2026-12-08 00:00:00.000000

The whitelist is read from the Scorecard database. Nothing reads or writes
this table; the downgrade brings it back empty.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "e5b7a9c1d3f2"
down_revision = "d2c4f6a8b1e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("observerwhitelist")


def downgrade() -> None:
    op.create_table(
        "observerwhitelist",
        sa.Column("observer_pubkey", sa.String(), primary_key=True),
        sa.Column(
            "scores",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "last_request_id",
            sa.Integer(),
            sa.ForeignKey("brainstorm_request.private_id"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
    )
