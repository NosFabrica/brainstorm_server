"""merge heads: ai_usage (main) and login_client (staging)

Both were written on e5b7a9c1d3f2, one on each branch. Joining them leaves one
head, so `alembic upgrade head` runs wherever either has already been applied.

Revision ID: 3ece6bb95c1a
Revises: 68c5bddada4c, a3e7c1f9d2b4
Create Date: 2026-12-16 16:40:21.644264
"""

revision = "3ece6bb95c1a"
down_revision = ("68c5bddada4c", "a3e7c1f9d2b4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
