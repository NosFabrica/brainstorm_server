"""Integration tests for the onboarding follow-list write.

Requires the real local stack (Neo4j), e.g. ``docker compose up -d``.
Run explicitly with::

    poetry run pytest tests/integration -m integration

Two layers are covered:

* ``test_ingest_writes_follows_to_neo4j`` calls ``ingest_follow_list``
  directly (no HTTP/auth layer).
* ``test_endpoint_persists_follows_before_responding`` drives the real
  ``POST /user/followList`` route (auth override + rate-limit + the in-request
  write), proving the side-effects land *before* the 200 returns.

Both assert the synchronous side-effect the endpoint promises: ``FOLLOWS``
edges in Neo4j. The full
end-to-end "followList then graperank reflects the follows" check is a manual
step (see the plan's Verification section) — it needs the whole worker pipeline
running.
"""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from neo4j import AsyncGraphDatabase
from nostr_sdk import Keys

from app.core import scorecard_database
from app.core.config import settings
from app.neo4j_db.driver import driver as neo4j_driver
from app.services.onboarding_service import drain_forwards, ingest_follow_list
from tests.conftest import signed_kind3

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def search_relay_publish(monkeypatch) -> AsyncMock:
    publish = AsyncMock(return_value=True)
    monkeypatch.setattr("app.services.onboarding_service.publish_event", publish)
    return publish


async def _followees_in_neo4j(caller_pubkey: str, neo4j=neo4j_driver) -> set[str]:
    async with neo4j.session() as session:
        result = await session.run(
            "MATCH (:NostrUser {pubkey: $caller})-[:FOLLOWS]->(f:NostrUser) "
            "RETURN collect(f.pubkey) AS followees",
            caller=caller_pubkey,
        )
        record = await result.single()
        return set(record["followees"] if record else [])


async def _cleanup(pubkeys: list[str], neo4j=neo4j_driver) -> None:
    async with neo4j.session() as session:
        await session.run(
            "MATCH (u:NostrUser) WHERE u.pubkey IN $pubkeys DETACH DELETE u",
            pubkeys=pubkeys,
        )


@asynccontextmanager
async def _fresh_driver():
    """A throwaway Neo4j driver bound to the *current* loop.

    The HTTP test exercises the app singleton on ``TestClient``'s internal
    event loop; reusing it to read back from this test's loop would raise
    cross-loop errors.
    """
    neo4j = AsyncGraphDatabase.driver(
        settings.neo4j_db_url,
        auth=(settings.neo4j_db_username, settings.neo4j_db_password),
    )
    try:
        yield neo4j
    finally:
        await neo4j.close()


def test_ingest_writes_follows_to_neo4j(search_relay_publish):
    caller = Keys.generate()
    caller_pubkey = caller.public_key().to_hex()
    followees = [Keys.generate().public_key().to_hex() for _ in range(3)]

    async def _run():
        try:
            event = signed_kind3(caller, followees)
            count = await ingest_follow_list(caller_pubkey, event)

            assert count == 3
            await drain_forwards()
            search_relay_publish.assert_awaited_once_with(event)
            assert await _followees_in_neo4j(caller_pubkey) == set(followees)
        finally:
            await _cleanup([caller_pubkey, *followees])

    asyncio.run(_run())


def test_endpoint_persists_follows_before_responding(client, caller, monkeypatch):
    """Drive the real ``POST /user/followList`` against live Neo4j.

    Because the write is synchronous (in-request), the ``FOLLOWS`` edges must
    already exist the instant the 200 returns — read back immediately, with no
    polling.

    The endpoint is handed its *own* Neo4j driver (in place of the app
    singleton) so it binds lazily to ``TestClient``'s portal loop. The app
    singleton may already be bound to the service-level test's now-closed
    ``asyncio.run`` loop, which would raise cross-loop errors deep in the
    driver. This per-test driver is intentionally not closed: shutting it down
    would itself need the portal loop, and it's cheap to leak in an opt-in
    integration run.
    """
    endpoint_neo4j = AsyncGraphDatabase.driver(
        settings.neo4j_db_url,
        auth=(settings.neo4j_db_username, settings.neo4j_db_password),
    )
    monkeypatch.setattr("app.services.onboarding_service.neo4j_driver", endpoint_neo4j)
    # Same for the Scorecard engine: rebuilt on the portal loop,
    # and dropped again so the next test doesn't inherit that loop.
    scorecard_database._engine = None

    followees = [Keys.generate().public_key().to_hex() for _ in range(3)]
    caller_pubkey = caller.pubkey
    body = {"signed_event": signed_kind3(caller.keys, followees)}

    async def _verify():
        async with _fresh_driver() as neo4j:
            assert await _followees_in_neo4j(caller_pubkey, neo4j) == set(followees)

    async def _cleanup_fresh():
        async with _fresh_driver() as neo4j:
            await _cleanup([caller_pubkey, *followees], neo4j)

    try:
        response = client.post("/user/followList", json=body)

        assert response.status_code == 200
        assert response.json()["data"]["followCount"] == 3
        asyncio.run(_verify())
    finally:
        scorecard_database._engine = None
        asyncio.run(_cleanup_fresh())
