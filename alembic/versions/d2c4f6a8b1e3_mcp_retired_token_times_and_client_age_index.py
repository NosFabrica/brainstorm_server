"""mcp_grant: when each retired refresh token was retired; mcp_client: an
index on created_at

Revision ID: d2c4f6a8b1e3
Revises: c7a1e5f3b902
Create Date: 2026-12-03 22:00:00.000000

The audit of story public-mcp/1 (ADR public-mcp/0001 D15, D18):

- `mcp_grant.retired_refresh_times` (timestamp[]): when each of
  `retired_refresh_hashes` was retired, in the same order. A retired token
  older than the refresh-token lifetime could no longer refresh anything, so a
  rotation forgets it, and only the rest count toward the retry bound (before,
  sixteen raced retries over a grant's whole life ended it at the next one).
  Tokens retired before this revision are dated at the grant's last rotation,
  the latest they can have been retired.
- `ix_mcp_client_created_at`: the unused-registration cap at /oauth/register
  counts only registrations the sweep hasn't reached yet (a day and one sweep
  interval), a range scan instead of an anti-join over every registration.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "d2c4f6a8b1e3"
down_revision = "c7a1e5f3b902"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mcp_grant",
        sa.Column(
            "retired_refresh_times",
            postgresql.ARRAY(sa.DateTime()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.execute("""
        UPDATE mcp_grant
        SET retired_refresh_times = array_fill(
            COALESCE(refresh_rotated_at, timezone('utc', now()))::timestamp,
            ARRAY[cardinality(retired_refresh_hashes)]
        )
        WHERE cardinality(retired_refresh_hashes) > 0
        """)
    op.create_index(
        "ix_mcp_client_created_at", "mcp_client", ["created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_mcp_client_created_at", table_name="mcp_client")
    op.drop_column("mcp_grant", "retired_refresh_times")
