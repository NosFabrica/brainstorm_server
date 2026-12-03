"""mcp_client and mcp_grant: the Brainstorm MCP's OAuth clients and grants

Revision ID: e4b7c2a9d1f6
Revises: 8f61c2d4a7e3
Create Date: 2026-12-03 00:00:00.000000

ADR public-mcp/0001. Two new tables, nothing existing touched: dropping them
signs every MCP client out and loses nothing else.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e4b7c2a9d1f6"
down_revision = "8f61c2d4a7e3"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "mcp_client",
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("client_name", sa.String(length=100), nullable=False),
        sa.Column("client_uri", sa.String(length=2048), nullable=True),
        sa.Column("logo_uri", sa.String(length=2048), nullable=True),
        sa.Column(
            "redirect_uris", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        *_timestamps(),
        sa.PrimaryKeyConstraint("client_id"),
    )
    op.create_table(
        "mcp_grant",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("pubkey", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.String(length=2048), nullable=False),
        sa.Column("client_name", sa.String(length=100), nullable=False),
        sa.Column("refresh_hash", sa.String(length=64), nullable=False),
        sa.Column("prev_refresh_hash", sa.String(length=64), nullable=True),
        sa.Column("refresh_expires_at", sa.DateTime(), nullable=False),
        sa.Column("session_version", sa.Integer(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("ended_reason", sa.String(length=32), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("refresh_hash"),
    )
    op.create_index(op.f("ix_mcp_grant_pubkey"), "mcp_grant", ["pubkey"])
    op.create_index(op.f("ix_mcp_grant_client_id"), "mcp_grant", ["client_id"])
    op.create_index(
        op.f("ix_mcp_grant_prev_refresh_hash"), "mcp_grant", ["prev_refresh_hash"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_mcp_grant_prev_refresh_hash"), table_name="mcp_grant")
    op.drop_index(op.f("ix_mcp_grant_client_id"), table_name="mcp_grant")
    op.drop_index(op.f("ix_mcp_grant_pubkey"), table_name="mcp_grant")
    op.drop_table("mcp_grant")
    op.drop_table("mcp_client")
