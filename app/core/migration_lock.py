"""One `alembic upgrade` at a time per database, when two servers start together."""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.loggr import loggr

logger = loggr.get_logger(__name__)

# Past 32 bits, which the other advisory locks here (`hashtext`) stay within.
MIGRATION_LOCK_ID = 7_310_442_015
RETRY_SECONDS = 1.0


async def wait_for_migration_lock(connection: AsyncConnection) -> None:
    """Take the lock, held until `connection` closes; whoever had it has then
    migrated, and this upgrade finds nothing left to do.

    Asked for again and again, not waited for in Postgres: a waiting statement
    holds a snapshot, and an index built CONCURRENTLY waits for every older one,
    so the two would deadlock."""
    statement = text("SELECT pg_try_advisory_lock(:id)")
    waited = False
    while True:
        taken = await connection.scalar(statement, {"id": MIGRATION_LOCK_ID})
        await connection.commit()
        if taken:
            return
        if not waited:
            logger.info("another server is migrating this database; waiting for it")
            waited = True
        await asyncio.sleep(RETRY_SECONDS)
