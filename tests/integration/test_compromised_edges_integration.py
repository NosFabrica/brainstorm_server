"""Marking a key compromised cuts its own ratings where GrapeRank reads them:
its outgoing FOLLOWS / MUTES / REPORTS / DESIGNATES edges in Neo4j. Edges
pointing AT the key stay: it is still scored (at 0). Run explicitly with::

    poetry run pytest tests/integration -m integration
"""

import asyncio

import pytest
from neo4j import AsyncGraphDatabase
from nostr_sdk import Keys

from app.core.config import settings
from app.core.scorecard_database import dispose_scorecard_engine
from app.services import compromised_service as svc

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not settings.scorecard_db_url, reason="SCORECARD_DB_URL is not set"
    ),
]


def _pk() -> str:
    return Keys.generate().public_key().to_hex()


def _driver():
    return AsyncGraphDatabase.driver(
        settings.neo4j_db_url,
        auth=(settings.neo4j_db_username, settings.neo4j_db_password),
    )


def test_marking_cuts_the_keys_own_ratings_and_keeps_those_about_it(monkeypatch):
    stolen, followee, muted, reported, provider, follower = (_pk() for _ in range(6))
    everyone = [stolen, followee, muted, reported, provider, follower]

    async def body():
        driver = _driver()
        monkeypatch.setattr(svc, "neo4j_driver", driver)
        try:
            async with driver.session() as s:
                await s.run(
                    """
                    UNWIND $pks AS pk MERGE (:NostrUser {pubkey: pk})
                    WITH 1 AS _
                    MATCH (c:NostrUser {pubkey: $stolen}), (f:NostrUser {pubkey: $followee}),
                          (m:NostrUser {pubkey: $muted}), (r:NostrUser {pubkey: $reported}),
                          (p:NostrUser {pubkey: $provider}), (x:NostrUser {pubkey: $follower})
                    MERGE (c)-[:FOLLOWS]->(f) MERGE (c)-[:MUTES]->(m)
                    MERGE (c)-[:REPORTS]->(r) MERGE (c)-[:DESIGNATES]->(p)
                    MERGE (x)-[:FOLLOWS]->(c) MERGE (x)-[:FOLLOWS]->(f)
                    """,
                    pks=everyone, stolen=stolen, followee=followee, muted=muted,
                    reported=reported, provider=provider, follower=follower,
                )
            assert await svc.cut_outgoing_ratings(stolen) == 4

            async with driver.session() as s:
                result = await s.run(
                    "MATCH (a:NostrUser)-[r]->(b:NostrUser) "
                    "WHERE a.pubkey IN $pks RETURN a.pubkey AS a, type(r) AS t, b.pubkey AS b",
                    pks=everyone,
                )
                edges = {(rec["a"], rec["t"], rec["b"]) async for rec in result}
            assert edges == {
                (follower, "FOLLOWS", stolen),
                (follower, "FOLLOWS", followee),
            }
        finally:
            async with driver.session() as s:
                await s.run(
                    "MATCH (u:NostrUser) WHERE u.pubkey IN $pks DETACH DELETE u",
                    pks=everyone,
                )
            await driver.close()
            await dispose_scorecard_engine()

    asyncio.run(body())
