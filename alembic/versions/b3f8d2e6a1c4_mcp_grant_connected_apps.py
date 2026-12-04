"""mcp_grant: the callback and app URL for Connected apps, and the refresh grace

Revision ID: b3f8d2e6a1c4
Revises: e4b7c2a9d1f6
Create Date: 2026-12-03 12:00:00.000000

ADR public-mcp/0001 D14, D15. Four columns on `mcp_grant`:

- `redirect_uri` (not null) and `client_uri`, so the person's Connected apps
  list can say where each app connects. A grant made before this revision gets
  its client's first registered callback, or, for a metadata-document client,
  its document URL (both on the app's own host); `client_uri` from its
  registration when there is one.
- `refresh_rotated_at` and `superseded_refresh_hash`, for the refresh reuse
  grace (a retry of a refresh whose answer was lost).

A separate revision rather than an edit of e4b7c2a9d1f6, because a branch image
with that revision may already have run somewhere.
"""

import sqlalchemy as sa
from alembic import op

revision = "b3f8d2e6a1c4"
down_revision = "e4b7c2a9d1f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mcp_grant", sa.Column("client_uri", sa.String(length=2048), nullable=True)
    )
    op.add_column(
        "mcp_grant", sa.Column("redirect_uri", sa.String(length=2048), nullable=True)
    )
    op.add_column(
        "mcp_grant", sa.Column("refresh_rotated_at", sa.DateTime(), nullable=True)
    )
    op.add_column(
        "mcp_grant",
        sa.Column("superseded_refresh_hash", sa.String(length=64), nullable=True),
    )
    op.create_index(
        op.f("ix_mcp_grant_superseded_refresh_hash"),
        "mcp_grant",
        ["superseded_refresh_hash"],
    )
    op.execute("""
        UPDATE mcp_grant AS g
        SET redirect_uri = COALESCE(
                (SELECT c.redirect_uris ->> 0 FROM mcp_client AS c
                 WHERE c.client_id = g.client_id),
                g.client_id
            ),
            client_uri = (SELECT c.client_uri FROM mcp_client AS c
                          WHERE c.client_id = g.client_id)
        WHERE g.redirect_uri IS NULL
        """)
    op.alter_column("mcp_grant", "redirect_uri", nullable=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_mcp_grant_superseded_refresh_hash"), table_name="mcp_grant")
    op.drop_column("mcp_grant", "superseded_refresh_hash")
    op.drop_column("mcp_grant", "refresh_rotated_at")
    op.drop_column("mcp_grant", "redirect_uri")
    op.drop_column("mcp_grant", "client_uri")
