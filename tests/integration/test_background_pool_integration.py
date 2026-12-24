"""Every request connection taken: a background task still gets one."""

import asyncio

import pytest
from sqlalchemy import text

from app.core import database
from app.core.background_tasks import BackgroundTasks
from app.core.database import db_session

pytestmark = pytest.mark.integration


def test_a_consumer_writes_while_requests_hold_their_whole_pool(monkeypatch):
    async def run():
        # The real pools hold 100 between them; one each says the same.
        engine = database._engine(1, 0, pool_timeout=0.2)
        background = database._engine(1, 0, pool_timeout=0.2)
        monkeypatch.setattr(
            database, "async_session_factory", database.async_sessionmaker(engine)
        )
        monkeypatch.setattr(
            database,
            "_background_session_factory",
            database.async_sessionmaker(background),
        )
        got = []

        async def consumer():
            async with db_session() as db:
                got.append((await db.execute(text("SELECT 1"))).scalar_one())

        try:
            async with db_session() as request:
                await request.execute(text("SELECT 1"))
                await BackgroundTasks(on_death=lambda: None).start("t", consumer())
        finally:
            await engine.dispose()
            await background.dispose()
        return got

    assert asyncio.run(run()) == [1]
