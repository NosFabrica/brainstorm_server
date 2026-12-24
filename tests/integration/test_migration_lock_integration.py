"""Two servers starting together on one database: each runs `alembic upgrade head`
(start.sh), and a failure there stops the server from starting. Real Postgres; the
database is this test's own."""

import asyncio
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]


async def _execute(url, statement: str) -> list:
    engine = create_async_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    async with engine.connect() as connection:
        result = await connection.execute(text(statement))
        rows = list(result) if result.returns_rows else []
    await engine.dispose()
    return rows


async def _upgrade(url) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        *("-m", "alembic", "upgrade", "head"),
        cwd=ROOT,
        env={**os.environ, "DB_URL": url.render_as_string(hide_password=False)},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await process.communicate()
    return process.returncode, output.decode()[-2000:]


def test_both_servers_finish_and_every_index_is_valid():
    async def run():
        server = make_url(settings.db_url)
        name = f"test_migration_{uuid4().hex}"
        await _execute(server, f"CREATE DATABASE {name}")
        url = server.set(database=name)
        try:
            for code, output in await asyncio.gather(_upgrade(url), _upgrade(url)):
                assert code == 0, output
            assert await _execute(
                url,
                "SELECT count(*), bool_and(indisvalid) FROM pg_index"
                " WHERE indrelid = 'brainstorm_request'::regclass",
            ) == [(3, True)]
        finally:
            await _execute(server, f"DROP DATABASE {name} WITH (FORCE)")

    asyncio.run(run())
