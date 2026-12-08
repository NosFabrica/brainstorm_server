"""Shared harness for the preset-driven read-endpoint integration tests.

Each test module brings its own node/edge fixture — the numbers are tuned per
module — but seeding, teardown and the app client are the same everywhere.

Issue: .scratch/preset-verified-counts/issues/03-preset-drive-overview-connections.md
"""

import asyncio
from contextlib import asynccontextmanager

import httpx
from neo4j import AsyncGraphDatabase
from nostr_sdk import Keys
from sqlalchemy import text

import app.services.user_service as user_service_module
from app.api import app
from app.core.config import settings
from app.core.scorecard_database import dispose_scorecard_engine, scorecard_session
from app.repos.scorecard_repo import set_observer_scores_on_db
from app.repos.user_id_repo import ids_for
from app.routers.user.dependencies import get_verified_cutoffs
from app.services.verified_cutoffs import VerifiedCutoffs
from app.utils.observer import default_observer_pubkey
from tests.test_verified_cutoffs import SEED


def seeded_cutoffs(preset: str) -> VerifiedCutoffs:
    row = SEED[preset]
    return VerifiedCutoffs(
        follower=row["verified_followers_influence_cutoff"],
        muter=row["verified_muters_influence_cutoff"],
        reporter=row["verified_reporters_influence_cutoff"],
    )


# The real factory presets, so the fixture influences stay meaningful.
DEFAULT_CUTOFFS = seeded_cutoffs("DEFAULT")  # follower 0.02, muter 0.01, reporter 0.1
RESTRICTIVE_CUTOFFS = seeded_cutoffs("RESTRICTIVE")  # all 0.5
PERMISSIVE_CUTOFFS = seeded_cutoffs("PERMISSIVE")  # all 0.002

# Clears every preset's reporter cutoff, so a pool reporter always counts.
POOL_REPORTER_INFLUENCE = 0.9


def fresh_driver():
    return AsyncGraphDatabase.driver(
        settings.neo4j_db_url,
        auth=(settings.neo4j_db_username, settings.neo4j_db_password),
    )


def seed_scores(observer: str, scores: dict[str, float]) -> None:
    """Give `observer` a Scorecard for each pubkey in `scores`. The users must be
    seeded already; `seed_graph`'s teardown removes the rows with them."""

    async def _seed() -> None:
        try:
            ids = await ids_for([observer])
            async with scorecard_session() as db:
                await set_observer_scores_on_db(
                    db, ids[observer], [(pk, inf, 1, 0) for pk, inf in scores.items()]
                )
        finally:
            await dispose_scorecard_engine()

    asyncio.run(_seed())


def scorecards_from_props(observer: str, pubkeys: list[str]) -> None:
    """For fixtures still written as node properties: give each of `pubkeys` its
    User id, and `observer` a Scorecard from the node's `influence_<observer>`,
    `hops_<observer>` and `trusted_followers_<observer>`. A node without the
    influence property gets no Scorecard."""

    async def _mirror() -> None:
        driver = fresh_driver()
        try:
            ids = await ids_for([observer, *pubkeys])
            async with driver.session() as session:
                result = await session.run(
                    """
                    UNWIND $rows AS row
                    MATCH (u:NostrUser {pubkey: row.pubkey})
                    SET u.user_id = row.id
                    RETURN u.pubkey AS pubkey, u[$influence] AS influence,
                        u[$hops] AS hops, u[$followers] AS followers
                    """,
                    rows=[{"pubkey": pk, "id": ids[pk]} for pk in pubkeys],
                    influence=f"influence_{observer}",
                    hops=f"hops_{observer}",
                    followers=f"trusted_followers_{observer}",
                )
                rows = [
                    (r["pubkey"], r["influence"], r["hops"] or 1, r["followers"])
                    async for r in result
                    if r["influence"] is not None
                ]
            async with scorecard_session() as db:
                await set_observer_scores_on_db(db, ids[observer], rows)
        finally:
            await driver.close()
            await dispose_scorecard_engine()

    asyncio.run(_mirror())


def forget_users(pubkeys: list[str]) -> None:
    """Remove the users' Scorecards (either side) and their ids."""

    async def _forget() -> None:
        try:
            async with scorecard_session() as db:
                await db.execute(
                    text(
                        "DELETE FROM scorecard s USING nostr_user u"
                        " WHERE u.pubkey = ANY(:p) AND u.id IN (s.observer_id, s.observee_id)"
                    ),
                    {"p": pubkeys},
                )
                await db.execute(
                    text("DELETE FROM nostr_user WHERE pubkey = ANY(:p)"),
                    {"p": pubkeys},
                )
        finally:
            await dispose_scorecard_engine()

    asyncio.run(_forget())


def seed_graph(
    nodes: dict[str, tuple[float | None, int]],
    edges: list[tuple[str, str, str]],
):
    """Generator body for a `graph` fixture: seed, yield {name: hex_pubkey}, clean up.

    `nodes` maps a fixture name to (influence, verified_reporters); an influence
    of None leaves the user without a Scorecard, which is a distinct case from 0.
    `verified_reporters` becomes that many REPORTS edges from a shared pool of
    reporters (`pool_reporter_<i>`) at `POOL_REPORTER_INFLUENCE`, connected to
    nothing else.
    """
    observer = default_observer_pubkey()
    pool_size = max((n for _, n in nodes.values()), default=0)
    pool = [f"pool_reporter_{i}" for i in range(pool_size)]
    nodes = {**nodes, **{name: (POOL_REPORTER_INFLUENCE, 0) for name in pool}}
    edges = [
        *edges,
        *[
            (pool[i], "REPORTS", name)
            for name, (_, n) in nodes.items()
            for i in range(n)
        ],
    ]
    pks = {name: Keys.generate().public_key().to_hex() for name in nodes}

    async def _seed() -> None:
        driver = fresh_driver()
        try:
            ids = await ids_for([observer, *pks.values()])
            async with scorecard_session() as db:
                await set_observer_scores_on_db(
                    db,
                    ids[observer],
                    [
                        (pks[name], influence, 1, 0)
                        for name, (influence, _) in nodes.items()
                        if influence is not None
                    ],
                )
            async with driver.session() as session:
                for name in nodes:
                    await session.run(
                        "MERGE (u:NostrUser {pubkey: $pk}) SET u.user_id = $id",
                        pk=pks[name],
                        id=ids[pks[name]],
                    )
                for src, rel, dst in edges:
                    await session.run(
                        f"MATCH (a:NostrUser {{pubkey: $src}}), "
                        f"(b:NostrUser {{pubkey: $dst}}) MERGE (a)-[:{rel}]->(b)",
                        src=pks[src],
                        dst=pks[dst],
                    )
        finally:
            await driver.close()
            await dispose_scorecard_engine()

    async def _teardown() -> None:
        driver = fresh_driver()
        try:
            async with driver.session() as session:
                await session.run(
                    "MATCH (u:NostrUser) WHERE u.pubkey IN $pubkeys DETACH DELETE u",
                    pubkeys=list(pks.values()),
                )
            async with scorecard_session() as db:
                await db.execute(
                    text(
                        "DELETE FROM scorecard s USING nostr_user u"
                        " WHERE u.pubkey = ANY(:p) AND u.id IN (s.observer_id, s.observee_id)"
                    ),
                    {"p": list(pks.values())},
                )
                await db.execute(
                    text("DELETE FROM nostr_user WHERE pubkey = ANY(:p)"),
                    {"p": list(pks.values())},
                )
        finally:
            await driver.close()
            await dispose_scorecard_engine()

    asyncio.run(_seed())
    try:
        yield pks
    finally:
        asyncio.run(_teardown())


@asynccontextmanager
async def api(cutoffs: VerifiedCutoffs | None):
    """HTTP client over the app with a loop-local Neo4j driver.

    Same cross-loop caveat as ``test_shortest_path_integration`` — each test
    body runs in ONE ``asyncio.run`` loop, and the module-level Neo4j driver
    pins its connections to the loop that first used it, so it gets a fresh
    instance for the duration. `get_verified_cutoffs` is
    overridden so the observer's "saved preset" is whatever the test says it
    is, with no Postgres round-trip; `None` leaves the real resolution in place.
    """
    driver = fresh_driver()
    original_driver = user_service_module.neo4j_driver
    user_service_module.neo4j_driver = driver
    if cutoffs is not None:
        app.dependency_overrides[get_verified_cutoffs] = lambda: cutoffs
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_verified_cutoffs, None)
        user_service_module.neo4j_driver = original_driver
        await dispose_scorecard_engine()
        await driver.close()


async def _read(client, pubkey: str, path: str, params: dict) -> dict:
    resp = await client.get(f"/user/{pubkey}/{path}", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


async def fetch_stats(client, pubkey: str, **params) -> dict:
    return await _read(client, pubkey, "stats", params)


async def fetch_overview(client, pubkey: str, **params) -> dict:
    return await _read(client, pubkey, "overview", params)


async def fetch_connections(client, pubkey: str, kind: str, **params) -> dict:
    return await _read(client, pubkey, "connections", {"kind": kind, **params})
