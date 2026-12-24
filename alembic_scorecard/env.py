"""Migrations for the Scorecard database: `alembic -n scorecard upgrade head`."""

import asyncio
from logging.config import fileConfig

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from alembic import context
from app.core.config import settings
from app.core.migration_lock import wait_for_migration_lock
from app.core.scorecard_database import MIGRATION_SERVER_SETTINGS

config = context.config

if config.config_file_name is not None:
    # The app's own loggers too: the wait for the migration lock is one of them.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

VERSION_TABLE = "alembic_version_scorecard"


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection, target_metadata=None, version_table=VERSION_TABLE
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    if not settings.scorecard_db_url:
        raise RuntimeError("SCORECARD_DB_URL is not set")
    # Its own engine: the server's statement_timeout must not reach migrations.
    engine = create_async_engine(
        settings.scorecard_db_url,
        poolclass=NullPool,
        connect_args={"server_settings": MIGRATION_SERVER_SETTINGS},
    )
    async with engine.connect() as connection:
        await wait_for_migration_lock(connection)
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("the Scorecard migrations run online only")
asyncio.run(run_migrations_online())
