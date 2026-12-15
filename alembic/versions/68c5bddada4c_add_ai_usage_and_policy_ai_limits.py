"""add ai_usage and the Policy's AI token limit

Revision ID: 68c5bddada4c
Revises: e5b7a9c1d3f2
Create Date: 2026-12-15 00:00:00.000000

ADR ai-gateway/0001. Every existing Policy is left uncapped (a null
`ai_token_limit`), so applying this changes nothing until an admin sets a
limit. `ai_usage` is new and empty.
"""

import sqlalchemy as sa

from alembic import op

revision = "68c5bddada4c"
down_revision = "e5b7a9c1d3f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "scheduling", sa.Column("ai_token_limit", sa.Integer(), nullable=True)
    )
    op.add_column(
        "scheduling",
        sa.Column(
            "ai_token_window_seconds",
            sa.Integer(),
            nullable=False,
            server_default="2592000",
        ),
    )
    op.create_table(
        "ai_usage",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("pubkey", sa.String(64), nullable=False),
        sa.Column("caller", sa.String(32), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("admission", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("charged_tokens", sa.Integer(), nullable=True),
        sa.Column("estimated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("upstream_status", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "ix_ai_usage_pubkey_started_at", "ai_usage", ["pubkey", "started_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_ai_usage_pubkey_started_at", table_name="ai_usage")
    op.drop_table("ai_usage")
    op.drop_column("scheduling", "ai_token_window_seconds")
    op.drop_column("scheduling", "ai_token_limit")
