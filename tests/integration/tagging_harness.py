"""Shared harness for the tagging/Trusted-List integration tests.

Each test runs in ONE `asyncio.run` with its OWN engine. The module-level
`app.core.database.engine` cannot be reused across tests here: asyncpg binds its
pool to the loop that created it, so a second `asyncio.run` inherits a pool
whose connections belong to a closed loop ("Event loop is closed"). A per-test
engine that is disposed inside the same loop avoids that entirely.
"""

from __future__ import annotations

import asyncio

from neo4j import AsyncGraphDatabase
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.scorecard_database import dispose_scorecard_engine, scorecard_session
from app.repos.scorecard_repo import set_observer_scores_on_db
from app.repos.user_id_repo import ids_for
from app.db_models import (
    NostrEventTagging,
    NostrTaggedEvent,
    NostrTaggingHeader,
    NostrTagElement,
    NostrUserTagging,
)

# Every table the tagging tests write, story 1's and story 2's.
TAGGING_TABLES = (
    NostrUserTagging,
    NostrTagElement,
    NostrEventTagging,
    NostrTaggingHeader,
    NostrTaggedEvent,
)


async def clean_tagging_tables(db) -> None:
    for table in TAGGING_TABLES:
        await db.execute(delete(table))
    await db.commit()


def run_with_db(work):
    """Run `async work(session) -> T` against a fresh engine, cleaning the
    tagging tables before and after. Returns T."""

    async def _go():
        engine = create_async_engine(settings.db_url, future=True)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False, future=True)
        try:
            async with factory() as db:
                await clean_tagging_tables(db)
            async with factory() as db:
                result = await work(db)
                await db.commit()
            return result
        finally:
            async with factory() as db:
                await clean_tagging_tables(db)
            await engine.dispose()

    return asyncio.run(_go())


def run_with_db_and_graph(work, nodes: dict[str, float | None], observer: str):
    """As `run_with_db`, plus a seeded Neo4j graph.

    `nodes` maps pubkey -> influence under `observer`. A value of None leaves the
    user without a Scorecard, which is a distinct case from 0.0 — "never scored"
    must not be read as "scored zero".
    """

    async def _go():
        engine = create_async_engine(settings.db_url, future=True)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False, future=True)
        neo = AsyncGraphDatabase.driver(
            settings.neo4j_db_url,
            auth=(settings.neo4j_db_username, settings.neo4j_db_password),
        )
        try:
            await seed_influence(nodes, observer)
            async with factory() as db:
                await clean_tagging_tables(db)
            async with factory() as db:
                result = await work(db)
                await db.commit()
            return result
        finally:
            async with neo.session() as s:
                for pk in nodes:
                    await s.run(
                        "MATCH (u:NostrUser {pubkey: $pk}) DETACH DELETE u", pk=pk
                    )
            await neo.close()
            await forget_scores(list(nodes))
            await dispose_scorecard_engine()
            async with factory() as db:
                await clean_tagging_tables(db)
            await engine.dispose()

    return asyncio.run(_go())


def neo_driver():
    """A fresh Neo4j driver bound to whatever loop calls this."""
    return AsyncGraphDatabase.driver(
        settings.neo4j_db_url,
        auth=(settings.neo4j_db_username, settings.neo4j_db_password),
    )


async def seed_influence(nodes: dict[str, float | None], observer: str) -> None:
    """Make each pubkey a user with its id, and give `observer` a Scorecard for
    the ones with an influence. Awaited inside the caller's own loop so it
    composes with end-to-end service tests."""
    ids = await ids_for([observer, *nodes])
    driver = neo_driver()
    try:
        async with driver.session() as session:
            for pk in nodes:
                await session.run(
                    "MERGE (u:NostrUser {pubkey: $pk}) SET u.user_id = $id",
                    pk=pk,
                    id=ids[pk],
                )
    finally:
        await driver.close()
    async with scorecard_session() as db:
        await set_observer_scores_on_db(
            db,
            ids[observer],
            [(pk, inf, 1, 0) for pk, inf in nodes.items() if inf is not None],
        )


async def forget_scores(pubkeys: list[str]) -> None:
    """Remove the users' Scorecards (either side) and their ids."""
    async with scorecard_session() as db:
        await db.execute(
            text(
                "DELETE FROM scorecard s USING nostr_user u"
                " WHERE u.pubkey = ANY(:p) AND u.id IN (s.observer_id, s.observee_id)"
            ),
            {"p": pubkeys},
        )
        await db.execute(
            text("DELETE FROM nostr_user WHERE pubkey = ANY(:p)"), {"p": pubkeys}
        )
