"""The background tasks wait for a Postgres connection on a pool of their own: a
request that finds none fails within seconds, while a run that has published must
still be recorded."""

import asyncio

from app.core.background_tasks import BackgroundTasks
from app.core.database import background_engine, db_session, engine


async def _bound_to() -> object:
    async with db_session() as db:
        return db.bind.sync_engine


def _in_background(body):
    async def run():
        out = []

        async def task():
            out.append(await body())

        background = BackgroundTasks(on_death=lambda: None)
        await background.start("t", task())
        return out[0]

    return asyncio.run(run())


def test_a_request_and_a_background_task_use_different_pools():
    assert asyncio.run(_bound_to()) is engine.sync_engine
    assert _in_background(_bound_to) is background_engine.sync_engine


def test_what_a_background_task_starts_is_background_too():
    async def body():
        return await asyncio.create_task(_bound_to())

    assert _in_background(body) is background_engine.sync_engine


def test_a_background_task_outwaits_a_request():
    assert engine.pool._timeout == 10
    assert background_engine.pool._timeout == 240


def test_together_the_pools_stay_within_postgres_default_limit():
    """100 connections, which one pool could take alone before."""
    most = sum(
        e.pool.size() + e.pool._max_overflow for e in (engine, background_engine)
    )
    assert most <= 100


def test_starting_a_task_does_not_make_its_starter_background():
    async def run():
        async def task():
            pass

        await BackgroundTasks(on_death=lambda: None).start("t", task())
        return await _bound_to()

    assert asyncio.run(run()) is engine.sync_engine
