"""brainstorm_request indexes: (pubkey, created_at DESC) and (created_at DESC)

A person's latest run, their quota and block, and the admin lists read these
instead of the whole table. Built CONCURRENTLY, so the server that is still
running keeps writing runs while the next one migrates.

Revision ID: d9b3f1a6c8e4
Revises: c7e1a9b3d5f2
Create Date: 2026-12-24
"""

import sqlalchemy as sa

from alembic import op

revision = "d9b3f1a6c8e4"
down_revision = "c7e1a9b3d5f2"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_brainstorm_request_pubkey_created_at": "(pubkey, created_at DESC)",
    "ix_brainstorm_request_created_at": "(created_at DESC)",
}

_IS_VALID = sa.text(
    "SELECT i.indisvalid FROM pg_index i WHERE i.indexrelid = to_regclass(:name)"
)


def upgrade() -> None:
    # CONCURRENTLY can't run in a transaction. A build that was cut off (the pod
    # was killed) leaves the index behind INVALID: IF NOT EXISTS would accept
    # it, and it is never used, so it is dropped and built again.
    with op.get_context().autocommit_block():
        for name, columns in INDEXES.items():
            valid = op.get_bind().execute(_IS_VALID, {"name": name}).scalar()
            if valid:
                continue
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            op.execute(
                f"CREATE INDEX CONCURRENTLY {name} ON brainstorm_request {columns}"
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in reversed(INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
