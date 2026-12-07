"""mcp_grant: a retry within the refresh grace mints a sibling, and every token
a sibling's race invalidated is remembered

Revision ID: c7a1e5f3b902
Revises: b3f8d2e6a1c4
Create Date: 2026-12-03 15:00:00.000000

ADR public-mcp/0001 D15 (revised after the security review). The grace no
longer replaces the live token with a retry's (which let a thief presenting the
previous token twice make the grant forget the client's token); it adds a
second live token beside it:

- `sibling_refresh_hash`: the token one retry within the grace minted. The
  first of it and `refresh_hash` to be used wins; the other is retired.
- `retired_refresh_hashes` (text[], GIN-indexed for `@>`): every token so
  retired, kept while the grant lives; presenting one ends the grant.

`superseded_refresh_hash` (b3f8d2e6a1c4) goes: a value in it is carried into
`retired_refresh_hashes`, which is what it meant.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "c7a1e5f3b902"
down_revision = "b3f8d2e6a1c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mcp_grant",
        sa.Column("sibling_refresh_hash", sa.String(length=64), nullable=True),
    )
    op.create_index(
        op.f("ix_mcp_grant_sibling_refresh_hash"),
        "mcp_grant",
        ["sibling_refresh_hash"],
    )
    op.add_column(
        "mcp_grant",
        sa.Column(
            "retired_refresh_hashes",
            postgresql.ARRAY(sa.String(length=64)),
            nullable=False,
            server_default="{}",
        ),
    )
    op.create_index(
        "ix_mcp_grant_retired_refresh_hashes",
        "mcp_grant",
        ["retired_refresh_hashes"],
        postgresql_using="gin",
    )
    op.execute("""
        UPDATE mcp_grant
        SET retired_refresh_hashes = ARRAY[superseded_refresh_hash]
        WHERE superseded_refresh_hash IS NOT NULL
        """)
    op.drop_index(op.f("ix_mcp_grant_superseded_refresh_hash"), table_name="mcp_grant")
    op.drop_column("mcp_grant", "superseded_refresh_hash")


def downgrade() -> None:
    op.add_column(
        "mcp_grant",
        sa.Column("superseded_refresh_hash", sa.String(length=64), nullable=True),
    )
    op.create_index(
        op.f("ix_mcp_grant_superseded_refresh_hash"),
        "mcp_grant",
        ["superseded_refresh_hash"],
    )
    # The newest retired token; a sibling has no place in the older shape and
    # stops working (its client refreshes into "unknown" and connects again).
    op.execute("""
        UPDATE mcp_grant
        SET superseded_refresh_hash =
            retired_refresh_hashes[array_length(retired_refresh_hashes, 1)]
        WHERE array_length(retired_refresh_hashes, 1) > 0
        """)
    op.drop_index("ix_mcp_grant_retired_refresh_hashes", table_name="mcp_grant")
    op.drop_column("mcp_grant", "retired_refresh_hashes")
    op.drop_index(op.f("ix_mcp_grant_sibling_refresh_hash"), table_name="mcp_grant")
    op.drop_column("mcp_grant", "sibling_refresh_hash")
