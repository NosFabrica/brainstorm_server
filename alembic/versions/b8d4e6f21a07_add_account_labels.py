"""add label_campaign, account_label and account_label_history

Revision ID: b8d4e6f21a07
Revises: a3f7c09e5d18
Create Date: 2026-12-27 21:00:00.000000

What accounts are labelled, by whom, and every change (app/services/label_service.py).
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "b8d4e6f21a07"
down_revision = "a3f7c09e5d18"
branch_labels = None
depends_on = None


def _stamps() -> list[sa.Column]:
    now = sa.text("now()")
    return [
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=now),
    ]


def upgrade() -> None:
    op.create_table(
        "label_campaign",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("bot", sa.Boolean(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("examples", JSONB(), nullable=False),
        sa.Column("accounts", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        *_stamps(),
    )
    op.create_table(
        "account_label",
        sa.Column("pubkey", sa.String(), primary_key=True),
        sa.Column("label", sa.String(), primary_key=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("event_ids", JSONB(), nullable=False),
        sa.Column("copies", sa.String(), nullable=True),
        sa.Column("campaign", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("scored", sa.Boolean(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("appeal", sa.Text(), nullable=True),
        sa.Column("appealed_at", sa.DateTime(), nullable=True),
        *_stamps(),
    )
    op.create_index("account_label_state", "account_label", ["state", "label"])
    op.create_index("account_label_campaign", "account_label", ["campaign"])
    op.create_index(
        "account_label_appealed",
        "account_label",
        ["appealed_at"],
        postgresql_where=sa.text("appealed_at IS NOT NULL"),
    )
    op.create_table(
        "account_label_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("pubkey", sa.String(), nullable=True),
        sa.Column("campaign", sa.String(), nullable=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("by", sa.String(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("account_label_history_pubkey", "account_label_history", ["pubkey"])


def downgrade() -> None:
    op.drop_table("account_label_history")
    op.drop_table("account_label")
    op.drop_table("label_campaign")
