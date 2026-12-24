"""brainstorm_request partial indexes: runs in the pipeline, and failed runs

The Scheduler's cycle reads both, and they are few: it no longer reads every run
there ever was. Built CONCURRENTLY, as in d9b3f1a6c8e4.

Revision ID: e2c7a4d9f1b6
Revises: d9b3f1a6c8e4
Create Date: 2026-12-24
"""

import sqlalchemy as sa

from alembic import op

revision = "e2c7a4d9f1b6"
down_revision = "d9b3f1a6c8e4"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_brainstorm_request_in_pipeline": (
        "(updated_at) WHERE status IN ('waiting', 'ongoing') OR "
        "(status = 'success' AND status_ta_publication IN ('waiting', 'ongoing'))"
    ),
    "ix_brainstorm_request_failed": (
        "(updated_at) WHERE status = 'failure' OR "
        "(status = 'success' AND status_ta_publication = 'failure')"
    ),
}

_IS_VALID = sa.text(
    "SELECT i.indisvalid FROM pg_index i WHERE i.indexrelid = to_regclass(:name)"
)


def upgrade() -> None:
    # A build that was cut off leaves the index behind INVALID: dropped and built
    # again (d9b3f1a6c8e4 says why).
    with op.get_context().autocommit_block():
        for name, definition in INDEXES.items():
            valid = op.get_bind().execute(_IS_VALID, {"name": name}).scalar()
            if valid:
                continue
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            op.execute(
                f"CREATE INDEX CONCURRENTLY {name} ON brainstorm_request {definition}"
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in reversed(INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
