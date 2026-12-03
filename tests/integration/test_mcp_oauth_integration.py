"""The MCP OAuth server against real Postgres and Redis: the migration's tables,
the repo's SQL (row locks, conditional ends, the sweep) and GETDEL.

The fast suite runs the same flows on fakes (`tests/mcp_harness.py`). Requires
migrations at head and a Redis; deselect with `-m 'not integration'`.
"""

import asyncio
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
import redis.asyncio as aioredis
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db_models import McpClient, McpGrant
from app.repos import session_version_repo
from app.repos.mcp_oauth_repo import end_mcp_grants_for_pubkey_on_db
from app.services import mcp_oauth_service as oauth
from app.utils.datetimes import utc_now

pytestmark = pytest.mark.integration

REDIRECT = "https://app.example/callback"


def run(main):
    async def _go():
        engine = create_async_engine(settings.db_url, poolclass=NullPool)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        redis = aioredis.Redis(
            host=settings.redis_host,
            port=int(settings.redis_port),
            decode_responses=True,
        )
        pubkey = secrets.token_hex(32)

        @asynccontextmanager
        async def session():
            async with factory() as db:
                yield db
                await db.commit()

        # Both module-level clients are bound to the loop that made them.
        original = oauth.redis_client, session_version_repo.redis_client
        oauth.redis_client = session_version_repo.redis_client = redis
        try:
            return await main(session, pubkey)
        finally:
            oauth.redis_client, session_version_repo.redis_client = original
            async with session() as db:
                await db.execute(delete(McpGrant).where(McpGrant.pubkey == pubkey))
                await db.execute(
                    delete(McpClient).where(McpClient.client_name == f"it-{pubkey[:8]}")
                )
            await redis.aclose()
            await engine.dispose()

    return asyncio.run(_go())


async def _connect(session, pubkey):
    verifier = secrets.token_urlsafe(48)
    async with session() as db:
        client = await oauth.register_client(
            db, {"redirect_uris": [REDIRECT], "client_name": f"it-{pubkey[:8]}"}
        )
    client_id = client["client_id"]
    async with session() as db:
        consent = await oauth.start_authorization(
            db,
            {
                "client_id": [client_id],
                "redirect_uri": [REDIRECT],
                "response_type": ["code"],
                "code_challenge": [oauth.s256(verifier)],
                "code_challenge_method": ["S256"],
                "state": ["s"],
            },
        )
    request_id = consent.rsplit("=", 1)[1]
    async with session() as db:
        back = await oauth.decide(db, request_id, pubkey, True)
    assert back is not None
    code = back.split("code=", 1)[1].split("&", 1)[0]
    form = {"code": code, "redirect_uri": REDIRECT, "code_verifier": verifier}
    async with session() as db:
        tokens = await oauth.exchange_code(db, form, client_id)
    return client_id, code, form, tokens


def test_the_whole_flow_against_postgres_and_redis():
    async def main(session, pubkey):
        client_id, code, form, tokens = await _connect(session, pubkey)
        async with session() as db:
            caller = await oauth.verify_mcp_access_token(db, tokens["access_token"])
        assert caller is not None and caller.pubkey == pubkey

        # The code is gone from Redis; a second use ends the grant in Postgres.
        with pytest.raises(oauth.OAuthError):
            async with session() as db:
                await oauth.exchange_code(db, form, client_id)
        async with session() as db:
            grant = (
                await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
            ).scalar_one()
        assert grant.ended_reason == "code_reuse"

    run(main)


def test_refresh_rotation_and_reuse_against_postgres():
    async def main(session, pubkey):
        client_id, _, _, tokens = await _connect(session, pubkey)
        old = tokens["refresh_token"]
        async with session() as db:
            new = await oauth.refresh(db, {"refresh_token": old}, client_id)
        async with session() as db:
            grant = (
                await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
            ).scalar_one()
        assert grant.prev_refresh_hash == oauth._sha256(old)
        assert grant.refresh_hash == oauth._sha256(new["refresh_token"])
        with pytest.raises(oauth.OAuthError):
            async with session() as db:
                await oauth.refresh(db, {"refresh_token": old}, client_id)
        async with session() as db:
            assert (await db.get(McpGrant, grant.id)).ended_reason == "refresh_reuse"
            assert await oauth.verify_mcp_access_token(db, new["access_token"]) is None

    run(main)


def test_two_refreshes_with_one_token_rotate_it_once():
    async def main(session, pubkey):
        client_id, _, _, tokens = await _connect(session, pubkey)

        async def one():
            try:
                async with session() as db:
                    return await oauth.refresh(
                        db, {"refresh_token": tokens["refresh_token"]}, client_id
                    )
            except oauth.OAuthError as e:
                return e

        outcomes = await asyncio.gather(one(), one())
        assert sum(isinstance(o, dict) for o in outcomes) == 1

    run(main)


def test_ending_every_grant_of_a_person_and_the_sweep():
    async def main(session, pubkey):
        await _connect(session, pubkey)
        await _connect(session, pubkey)
        async with session() as db:
            ended = await end_mcp_grants_for_pubkey_on_db(
                db, pubkey, "sessions_revoked", utc_now()
            )
        assert ended == 2
        long_ago = utc_now() - timedelta(days=31)
        async with session() as db:
            await db.execute(
                update(McpGrant)
                .where(McpGrant.pubkey == pubkey)
                .values(ended_at=long_ago)
            )
            await db.execute(
                update(McpClient)
                .where(McpClient.client_name == f"it-{pubkey[:8]}")
                .values(created_at=long_ago)
            )
        async with session() as db:
            clients, grants = await oauth.sweep(db)
        assert grants >= 2 and clients >= 2
        async with session() as db:
            left = (
                await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
            ).all()
        assert left == []

    run(main)
