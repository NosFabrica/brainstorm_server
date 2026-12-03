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
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db_models import BrainstormNsec, McpClient, McpGrant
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
            client_ip="203.0.113.7",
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
        assert grant.refresh_rotated_at is not None
        # Past the reuse grace (a retry within it is the next tests').
        async with session() as db:
            await db.execute(
                update(McpGrant)
                .where(McpGrant.id == grant.id)
                .values(refresh_rotated_at=utc_now() - timedelta(seconds=31))
            )
        with pytest.raises(oauth.OAuthError):
            async with session() as db:
                await oauth.refresh(db, {"refresh_token": old}, client_id)
        async with session() as db:
            assert (await db.get(McpGrant, grant.id)).ended_reason == "refresh_reuse"
            assert await oauth.verify_mcp_access_token(db, new["access_token"]) is None

    run(main)


def _race(session, client_id, token):
    async def one():
        try:
            async with session() as db:
                return await oauth.refresh(db, {"refresh_token": token}, client_id)
        except oauth.OAuthError as e:
            return e

    return asyncio.gather(one(), one())


@pytest.mark.parametrize("keep", ["live", "sibling"])
def test_two_refreshes_with_one_token_race_into_a_sibling(keep):
    """Two refreshes with one token at once, on real row locks: one rotates,
    the other finds the grant while it is held, waits, reads the rotation and
    is the first retry, so it gets a sibling. Whichever answer the client
    keeps works; the other, presented later, ends the grant."""

    async def main(session, pubkey):
        client_id, _, _, tokens = await _connect(session, pubkey)
        outcomes = await _race(session, client_id, tokens["refresh_token"])
        assert all(isinstance(o, dict) for o in outcomes), outcomes
        async with session() as db:
            grant = (
                await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
            ).scalar_one()
        assert grant.ended_at is None
        assert grant.prev_refresh_hash == oauth._sha256(tokens["refresh_token"])
        by_hash = {oauth._sha256(o["refresh_token"]): o for o in outcomes}
        assert set(by_hash) == {grant.refresh_hash, grant.sibling_refresh_hash}
        live, sibling = by_hash[grant.refresh_hash], by_hash[grant.sibling_refresh_hash]
        kept, dropped = (live, sibling) if keep == "live" else (sibling, live)
        async with session() as db:
            onward = await oauth.refresh(
                db, {"refresh_token": kept["refresh_token"]}, client_id
            )
        async with session() as db:
            grant = await db.get(McpGrant, grant.id)
            assert grant.ended_at is None
            assert grant.retired_refresh_hashes == [
                oauth._sha256(dropped["refresh_token"])
            ]
            assert await oauth.verify_mcp_access_token(db, onward["access_token"])
        with pytest.raises(oauth.OAuthError):
            async with session() as db:
                await oauth.refresh(
                    db, {"refresh_token": dropped["refresh_token"]}, client_id
                )
        async with session() as db:
            assert (await db.get(McpGrant, grant.id)).ended_reason == "refresh_reuse"

    run(main)


def test_a_thief_retrying_twice_ends_the_grant_against_postgres():
    async def main(session, pubkey):
        client_id, _, _, tokens = await _connect(session, pubkey)
        t0 = {"refresh_token": tokens["refresh_token"]}
        async with session() as db:
            t1 = await oauth.refresh(db, t0, client_id)
        async with session() as db:
            await oauth.refresh(db, t0, client_id)  # the thief's first retry
        with pytest.raises(oauth.OAuthError):
            async with session() as db:
                await oauth.refresh(db, t0, client_id)  # and its second
        async with session() as db:
            grant = (
                await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
            ).scalar_one()
            assert grant.ended_reason == "refresh_reuse"
            assert await oauth.verify_mcp_access_token(db, t1["access_token"]) is None

    run(main)


def test_registrations_no_grant_uses_are_counted_against_postgres():
    from app.repos.mcp_oauth_repo import count_unused_mcp_clients_on_db

    async def main(session, pubkey):
        since = utc_now() - timedelta(days=1, hours=6)
        async with session() as db:
            before = await count_unused_mcp_clients_on_db(db, since)
        await _connect(session, pubkey)  # one registration, used
        async with session() as db:
            await oauth.register_client(
                db, {"redirect_uris": [REDIRECT], "client_name": f"it-{pubkey[:8]}"}
            )
        async with session() as db:
            assert await count_unused_mcp_clients_on_db(db, since) == before + 1

    run(main)


def test_two_refreshes_with_one_token_rotate_it_once_without_a_grace(monkeypatch):
    monkeypatch.setattr(settings, "mcp_refresh_reuse_grace_seconds", 0)

    async def main(session, pubkey):
        client_id, _, _, tokens = await _connect(session, pubkey)
        outcomes = await _race(session, client_id, tokens["refresh_token"])
        assert sum(isinstance(o, dict) for o in outcomes) == 1

    run(main)


def test_the_reuse_grace_against_postgres(monkeypatch):
    async def main(session, pubkey):
        client_id, _, _, tokens = await _connect(session, pubkey)
        first = tokens["refresh_token"]
        async with session() as db:
            lost = await oauth.refresh(db, {"refresh_token": first}, client_id)
        async with session() as db:
            retried = await oauth.refresh(db, {"refresh_token": first}, client_id)
        async with session() as db:
            grant = (
                await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
            ).scalar_one()
            assert grant.ended_at is None
            assert grant.refresh_hash == oauth._sha256(lost["refresh_token"])
            assert grant.sibling_refresh_hash == oauth._sha256(retried["refresh_token"])
            assert await oauth.verify_mcp_access_token(db, retried["access_token"])
        # The grace runs out: the first token is now a reuse.
        async with session() as db:
            await db.execute(
                update(McpGrant)
                .where(McpGrant.id == grant.id)
                .values(refresh_rotated_at=utc_now() - timedelta(seconds=31))
            )
        with pytest.raises(oauth.OAuthError):
            async with session() as db:
                await oauth.refresh(db, {"refresh_token": first}, client_id)
        async with session() as db:
            assert (await db.get(McpGrant, grant.id)).ended_reason == "refresh_reuse"

    run(main)


def test_connected_apps_against_postgres():
    async def main(session, pubkey):
        await _connect(session, pubkey)
        _, _, _, newer = await _connect(session, pubkey)
        async with session() as db:
            listed = await oauth.list_connected_apps(db, pubkey)
        assert len(listed) == 2
        assert listed[0]["created_at"] >= listed[1]["created_at"]
        assert {row["redirect_kind"] for row in listed} == {"web"}
        assert {row["redirect_host"] for row in listed} == {"app.example"}
        async with session() as db:
            assert await oauth.disconnect_app(db, "ef" * 32, listed[0]["id"]) is False
            assert await oauth.disconnect_app(db, pubkey, listed[0]["id"]) is True
        async with session() as db:
            assert await oauth.disconnect_app(db, pubkey, listed[0]["id"]) is False
            remaining = await oauth.list_connected_apps(db, pubkey)
            ended = await db.get(McpGrant, listed[0]["id"])
        assert [row["id"] for row in remaining] == [listed[1]["id"]]
        assert ended.ended_reason == "revoked_by_user"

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


# --- the audit's fixes (story public-mcp/1, handles F*) -------------------------------


def test_verify_holds_no_connection_once_it_answers():
    """S1: the grant read must not leave its connection idle in transaction
    through the rate limit and a tool run of up to 40 s."""

    async def main(session, pubkey):
        _, _, _, tokens = await _connect(session, pubkey)
        engine = create_async_engine(settings.db_url)  # a real pool, to count
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        try:
            async with factory() as db:
                caller = await oauth.verify_mcp_access_token(db, tokens["access_token"])
                assert caller is not None
                held = engine.pool.checkedout()  # type: ignore[attr-defined]
                async with session() as probe:
                    idle = (
                        await probe.execute(
                            text(
                                "SELECT count(*) FROM pg_stat_activity WHERE "
                                "state = 'idle in transaction' "
                                "AND datname = current_database() "
                                "AND pid <> pg_backend_pid()"
                            )
                        )
                    ).scalar_one()
            assert held == 0
            assert idle == 0
        finally:
            await engine.dispose()

    run(main)


def test_a_sign_out_everywhere_is_seen_at_once_whatever_the_cache_says():
    """S5: the grant read takes the session version from PostgreSQL in the same
    statement; a stale cached version no longer lets a call through for 60 s."""

    async def main(session, pubkey):
        _, _, _, tokens = await _connect(session, pubkey)
        async with session() as db:
            db.add(BrainstormNsec(pubkey=pubkey, nsec="x", session_version=1))
        # The cache still says 0, as a racing or failed write would leave it.
        await oauth.redis_client.set(f"session_version:{pubkey}", 0, ex=60)
        try:
            async with session() as db:
                assert (
                    await oauth.verify_mcp_access_token(db, tokens["access_token"])
                    is None
                )
            async with session() as db:
                grant = (
                    await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
                ).scalar_one()
            assert grant.ended_reason == "sessions_revoked"
        finally:
            await oauth.redis_client.delete(f"session_version:{pubkey}")
            async with session() as db:
                await db.execute(
                    delete(BrainstormNsec).where(BrainstormNsec.pubkey == pubkey)
                )

    run(main)


def test_the_grant_read_brings_the_account_in_one_statement():
    """S5: one SELECT gives the grant, the session version, whether scores
    exist and the saved preset."""
    from sqlalchemy import event

    async def main(session, pubkey):
        _, _, _, tokens = await _connect(session, pubkey)
        async with session() as db:
            db.add(
                BrainstormNsec(
                    pubkey=pubkey,
                    nsec="x",
                    graperank_preset="PERMISSIVE",
                    last_time_calculated_graperank=utc_now(),
                )
            )
        engine = create_async_engine(settings.db_url, poolclass=NullPool)
        statements: list[str] = []
        event.listen(
            engine.sync_engine,
            "before_cursor_execute",
            lambda conn, cursor, statement, *rest: statements.append(statement),
        )
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        try:
            async with factory() as db:
                caller = await oauth.verify_mcp_access_token(db, tokens["access_token"])
        finally:
            await engine.dispose()
            async with session() as db:
                await db.execute(
                    delete(BrainstormNsec).where(BrainstormNsec.pubkey == pubkey)
                )
        assert caller is not None and caller.account is not None
        assert caller.account.exists and caller.account.scores_ready
        assert caller.account.graperank_preset == "PERMISSIVE"
        assert len(statements) == 1, statements

    run(main)


def test_registrations_older_than_the_sweeps_reach_are_not_counted():
    """S7: only registrations the sweep hasn't reached are counted."""
    from app.repos.mcp_oauth_repo import count_unused_mcp_clients_on_db

    async def main(session, pubkey):
        since = utc_now() - timedelta(days=1, hours=6)
        async with session() as db:
            before = await count_unused_mcp_clients_on_db(db, since)
        for age in (timedelta(0), timedelta(days=3)):
            async with session() as db:
                made = await oauth.register_client(
                    db, {"redirect_uris": [REDIRECT], "client_name": f"it-{pubkey[:8]}"}
                )
                await db.execute(
                    update(McpClient)
                    .where(McpClient.client_id == made["client_id"])
                    .values(created_at=utc_now() - age)
                )
        async with session() as db:
            assert await count_unused_mcp_clients_on_db(db, since) == before + 1

    run(main)


def test_retired_tokens_keep_their_times_and_age_out_against_postgres():
    """P3: a raced retry retires a token with its time; a rotation forgets
    retired tokens older than the refresh lifetime."""

    async def main(session, pubkey):
        client_id, _, _, tokens = await _connect(session, pubkey)
        t0 = {"refresh_token": tokens["refresh_token"]}
        async with session() as db:
            await oauth.refresh(db, t0, client_id)
        async with session() as db:
            sibling = await oauth.refresh(db, t0, client_id)
        async with session() as db:
            onward = await oauth.refresh(
                db, {"refresh_token": sibling["refresh_token"]}, client_id
            )
        async with session() as db:
            grant = (
                await db.execute(select(McpGrant).where(McpGrant.pubkey == pubkey))
            ).scalar_one()
        assert len(grant.retired_refresh_hashes) == 1
        assert len(grant.retired_refresh_times) == 1
        long_ago = utc_now() - timedelta(days=settings.mcp_refresh_token_days + 1)
        async with session() as db:
            await db.execute(
                update(McpGrant)
                .where(McpGrant.id == grant.id)
                .values(retired_refresh_times=[long_ago])
            )
        async with session() as db:
            await oauth.refresh(
                db, {"refresh_token": onward["refresh_token"]}, client_id
            )
        async with session() as db:
            grant = await db.get(McpGrant, grant.id)
        assert grant.retired_refresh_hashes == []
        assert grant.retired_refresh_times == []
        assert grant.ended_at is None

    run(main)
