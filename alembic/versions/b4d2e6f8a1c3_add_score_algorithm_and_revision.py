"""brainstorm_nsec.score_algorithm; brainstorm_request.algorithm_revision

Which algorithm an Observer's runs use (everyone starts on `graperank`), and
which revision of it scored a run.

Revision ID: b4d2e6f8a1c3
Revises: 3ece6bb95c1a
Create Date: 2026-12-22 12:00:00.000000
"""

import sqlalchemy as sa

from alembic import op

revision = "b4d2e6f8a1c3"
down_revision = "3ece6bb95c1a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "brainstorm_nsec",
        sa.Column(
            "score_algorithm", sa.String(), nullable=False, server_default="graperank"
        ),
    )
    op.add_column(
        "brainstorm_request",
        sa.Column("algorithm_revision", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("brainstorm_request", "algorithm_revision")
    op.drop_column("brainstorm_nsec", "score_algorithm")
