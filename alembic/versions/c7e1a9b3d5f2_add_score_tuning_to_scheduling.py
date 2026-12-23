"""scheduling.score_tuning_included

Whether accounts on a Policy may choose their score algorithm and edit their
weights. Off for every existing Policy.

Revision ID: c7e1a9b3d5f2
Revises: b4d2e6f8a1c3
Create Date: 2026-12-23
"""

import sqlalchemy as sa

from alembic import op

revision = "c7e1a9b3d5f2"
down_revision = "b4d2e6f8a1c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "scheduling",
        sa.Column(
            "score_tuning_included",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )


def downgrade() -> None:
    op.drop_column("scheduling", "score_tuning_included")
