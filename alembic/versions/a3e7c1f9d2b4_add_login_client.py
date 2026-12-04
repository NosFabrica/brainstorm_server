"""login_client: which client each user logs in from; brainstorm_nsec.signup_client

Revision ID: a3e7c1f9d2b4
Revises: e5b7a9c1d3f2
Create Date: 2026-12-04 12:00:00.000000
"""

import sqlalchemy as sa

from alembic import op

revision = "a3e7c1f9d2b4"
down_revision = "e5b7a9c1d3f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "brainstorm_nsec",
        sa.Column("signup_client", sa.String(length=255), nullable=True),
    )
    op.create_table(
        "login_client",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "pubkey",
            sa.String(),
            sa.ForeignKey("brainstorm_nsec.pubkey", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_tag", sa.String(length=64), nullable=True),
        sa.Column("origin_host", sa.String(length=255), nullable=True),
        sa.Column(
            "client",
            sa.String(length=255),
            sa.Computed("coalesce(client_tag, origin_host)", persisted=True),
        ),
        sa.Column(
            "login_count", sa.Integer(), nullable=False, server_default=sa.text("1")
        ),
        sa.Column("first_seen", sa.DateTime(), nullable=False),
        sa.Column("last_seen", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "pubkey",
            "client",
            name="uq_login_client_pubkey_client",
            postgresql_nulls_not_distinct=True,
        ),
    )


def downgrade() -> None:
    op.drop_table("login_client")
    op.drop_column("brainstorm_nsec", "signup_client")
