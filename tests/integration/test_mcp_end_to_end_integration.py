"""The Brainstorm MCP over HTTP, end to end, against real Postgres, Redis and
Neo4j (ADR public-mcp/0001; story public-mcp/1, handles E*).

One person signs in to Brainstorm the real way (`/authChallenge`, a kind-22242
event signed by a throwaway key), connects two apps — one registered (RFC 7591,
a loopback callback) and one known by a client metadata document (an app's own
`cursor://` callback) — approves both on the consent endpoints with that
session, and each app then initializes the MCP, lists and calls tools ranked
through a tiny seeded graph, refreshes (and retries a refresh within the
grace), and is disconnected: one from the person's Connected apps, one by the
app's own revocation. Every refusal after that is checked over HTTP.

The metadata document's fetch is stubbed (it needs a public https host; its
network path is `tests/test_mcp_client_metadata.py`'s and was checked by hand),
but everything after it — the Redis cache, the checks, the grant — is real.
The per-IP and per-person limiters run on conftest's in-memory counters.
Requires migrations at head; deselect with `-m 'not integration'`.
"""

import asyncio
import json
import secrets
import sys
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from neo4j import AsyncGraphDatabase
from nostr_sdk import EventBuilder, Keys, Kind, Tag
from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.core.database as database
import app.core.redis_db as redis_db
import app.neo4j_db.driver as neo4j_module
from app.api import app
from app.core.config import settings
from app.core.database import get_db
from app.core.scorecard_database import dispose_scorecard_engine
from app.db_models import BrainstormNsec, McpClient, McpGrant
from app.services import mcp_oauth_service
from app.services.mcp_oauth_service import s256
from app.utils.datetimes import utc_now

pytestmark = pytest.mark.integration

BASE = settings.mcp_public_url
LOOPBACK = "http://127.0.0.1/callback"
CURSOR = "cursor://anysphere.cursor-retrieval/oauth/callback"
DOCUMENT = "https://cursor.example/oauth/client-metadata.json"


@asynccontextmanager
async def loop_local_stores(pooled: bool = False):
    """The app's module-level Redis client and Neo4j driver pin connections to
    the loop that first used them, so for this test's one loop every module
    holding them gets fresh ones; `get_db` gets a NullPool engine (`pooled`: a
    real pool, as production's, to count checkouts). All put back after."""
    redis = redis_db.get_redis_client()
    driver = AsyncGraphDatabase.driver(
        settings.neo4j_db_url,
        auth=(settings.neo4j_db_username, settings.neo4j_db_password),
    )
    engine = (
        create_async_engine(settings.db_url, pool_pre_ping=True)
        if pooled
        else create_async_engine(settings.db_url, poolclass=NullPool)
    )
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    # Module-level Redis client, Neo4j driver and session factory (behind
    # `db_session()`, which some services open themselves): swapped wherever a
    # module holds them, then swapped back the same way, which also catches a
    # module imported during the test.
    replacements = {
        id(redis_db.redis_client): redis,
        id(neo4j_module.driver): driver,
        id(database.async_session_factory): factory,
    }
    originals = {
        id(redis): redis_db.redis_client,
        id(driver): neo4j_module.driver,
        id(factory): database.async_session_factory,
    }

    def swap(mapping: dict[int, object]) -> None:
        for name, module in list(sys.modules.items()):
            if not name.startswith("app.") or module is None:
                continue
            for attr, value in list(vars(module).items()):
                if id(value) in mapping:
                    setattr(module, attr, mapping[id(value)])

    swap(replacements)

    async def _db():
        async with factory() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_db] = _db
    try:
        yield factory, redis, driver
    finally:
        app.dependency_overrides.pop(get_db, None)
        swap(originals)
        await redis.aclose()
        await driver.close()
        await engine.dispose()
        # Signing in gives the person a User id (USER_IDS_ENABLED) through the
        # Scorecard engine, created on first use in this loop: drop it with the
        # loop, or the next test to use it pings a connection of a closed loop.
        await dispose_scorecard_engine()


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def _rpc(method: str, params: dict | None = None, id_: int | None = 1) -> dict:
    message: dict = {"jsonrpc": "2.0", "method": method}
    if id_ is not None:
        message["id"] = id_
    if params is not None:
        message["params"] = params
    return message


class App:
    """One MCP client app: how it registers, authorizes and calls."""

    def __init__(self, http: httpx.AsyncClient, client_id: str, redirect_uri: str):
        self.http, self.client_id, self.redirect_uri = http, client_id, redirect_uri
        self.verifier = secrets.token_urlsafe(48)
        self.tokens: dict = {}

    async def authorize(self) -> str:
        response = await self.http.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "code_challenge": s256(self.verifier),
                "code_challenge_method": "S256",
                "state": "st-e2e",
                "resource": f"{BASE}/mcp",
                "scope": "brainstorm",
            },
        )
        assert response.status_code == 302, response.text
        consent = response.headers["location"]
        assert consent.startswith(f"{settings.frontend_url}/connect?request=")
        return _query(consent)["request"]

    async def exchange(self, redirect_to: str) -> None:
        assert redirect_to.startswith(self.redirect_uri + "?")
        back = _query(redirect_to)
        assert back["state"] == "st-e2e" and back["iss"] == BASE
        response = await self.http.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": back["code"],
                "redirect_uri": self.redirect_uri,
                "client_id": self.client_id,
                "code_verifier": self.verifier,
                "resource": f"{BASE}/mcp",
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        self.tokens = response.json()

    async def refresh(self, token: str | None = None) -> httpx.Response:
        return await self.http.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": token or self.tokens["refresh_token"],
                "client_id": self.client_id,
            },
        )

    async def mcp(self, message: dict, token: str | None = None) -> httpx.Response:
        return await self.http.post(
            "/mcp",
            json=message,
            headers={
                "Authorization": f"Bearer {token or self.tokens['access_token']}",
                "Mcp-Protocol-Version": "2025-06-18",
                "Accept": "application/json, text/event-stream",
            },
        )

    async def call(self, name: str, arguments: dict) -> dict:
        response = await self.mcp(
            _rpc("tools/call", {"name": name, "arguments": arguments})
        )
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        assert not result.get("isError"), result
        return json.loads(result["content"][0]["text"])


async def _sign_in(http: httpx.AsyncClient, keys: Keys) -> str:
    """Brainstorm's own login: a challenge, a signed kind 22242, a session JWT."""
    pubkey = keys.public_key().to_hex()
    challenge = (await http.get(f"/authChallenge/{pubkey}")).json()["data"]["challenge"]
    event = (
        EventBuilder(Kind(22242), "")
        .tags(
            [Tag.parse(["t", "brainstorm_login"]), Tag.parse(["challenge", challenge])]
        )
        .sign_with_keys(keys)
    )
    response = await http.post(
        f"/authChallenge/{pubkey}/verify",
        json={"signed_event": json.loads(event.as_json())},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["token"]


async def _seed_graph(driver, pks: dict[str, str]) -> None:
    """me -> alice -> bob, and carol nobody follows; scores from me's view."""
    me = pks["me"]
    influence = {"alice": 0.9, "bob": 0.4, "carol": 0.01}
    async with driver.session() as session:
        for name, pk in pks.items():
            await session.run(
                "MERGE (u:NostrUser {pubkey: $pk}) " "SET u[$key] = $inf, u.hops = 0",
                pk=pk,
                key=f"influence_{me}",
                inf=influence.get(name, 1.0),
            )
        for src, dst in (("me", "alice"), ("alice", "bob")):
            await session.run(
                "MATCH (a:NostrUser {pubkey: $a}), (b:NostrUser {pubkey: $b}) "
                "MERGE (a)-[:FOLLOWS]->(b)",
                a=pks[src],
                b=pks[dst],
            )


async def _cleanup(factory, driver, pks: dict[str, str]) -> None:
    me = pks["me"]
    async with factory() as db:
        await db.execute(delete(McpGrant).where(McpGrant.pubkey == me))
        await db.execute(delete(McpClient).where(McpClient.client_name == "E2E Loop"))
        await db.execute(delete(BrainstormNsec).where(BrainstormNsec.pubkey == me))
        await db.commit()
    async with driver.session() as session:
        await session.run(
            "MATCH (u:NostrUser) WHERE u.pubkey IN $pks DETACH DELETE u",
            pks=list(pks.values()),
        )


def test_the_whole_mcp_over_http_against_postgres_redis_and_neo4j(monkeypatch):
    keys = Keys.generate()
    pks = {
        "me": keys.public_key().to_hex(),
        **{n: Keys.generate().public_key().to_hex() for n in ("alice", "bob", "carol")},
    }
    me = pks["me"]

    async def document(client_id: str) -> dict:
        assert client_id == DOCUMENT
        return {
            "client_id": DOCUMENT,
            "client_name": "Cursor (e2e)",
            "client_uri": "https://cursor.example",
            "redirect_uris": [CURSOR],
            "token_endpoint_auth_method": "none",
        }

    monkeypatch.setattr(mcp_oauth_service, "fetch_client_metadata", document)

    async def main():
        async with loop_local_stores() as (factory, redis, driver):
            await redis.delete(f"oauth:cimd:{mcp_oauth_service._sha256(DOCUMENT)}")
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url=BASE, follow_redirects=False
            ) as http:
                try:
                    await _seed_graph(driver, pks)
                    await _flow(http, factory, redis, keys)
                finally:
                    await _cleanup(factory, driver, pks)

    async def _flow(http, factory, redis, keys):
        # --- discovery, and the sign-in challenge --------------------------------
        prm = (await http.get("/.well-known/oauth-protected-resource/mcp")).json()
        assert prm["resource"] == f"{BASE}/mcp"
        assert prm["authorization_servers"] == [BASE]
        asm = (await http.get("/.well-known/oauth-authorization-server")).json()
        assert asm["issuer"] == BASE
        unauthorized = await http.post("/mcp", json=_rpc("ping"))
        assert unauthorized.status_code == 401
        assert unauthorized.headers["www-authenticate"] == (
            f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp", '
            'scope="brainstorm"'
        )

        # --- two apps: a registration, and a metadata document ---------------------
        registered = await http.post(
            "/oauth/register",
            json={
                "redirect_uris": [LOOPBACK],
                "client_name": "E2E Loop",
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert registered.status_code == 201, registered.text
        loop_app = App(
            http, registered.json()["client_id"], "http://127.0.0.1:53682/callback"
        )
        cursor_app = App(http, DOCUMENT, CURSOR)

        # --- the person signs in and approves both --------------------------------
        session_jwt = await _sign_in(http, keys)
        as_person = {"Authorization": f"Bearer {session_jwt}"}
        for app_, kind, host in (
            (loop_app, "loopback", "127.0.0.1:53682"),
            (cursor_app, "app", "cursor://anysphere.cursor-retrieval"),
        ):
            request_id = await app_.authorize()
            shown = (await http.get(f"/oauth/requests/{request_id}")).json()
            assert shown["redirect_kind"] == kind
            assert shown["redirect_uri"] == app_.redirect_uri
            assert shown["redirect_host"] == host
            assert shown["resource"] == BASE
            decided = await http.post(
                "/oauth/decide",
                json={"request": request_id, "approve": True},
                headers=as_person,
            )
            assert decided.status_code == 200, decided.text
            await app_.exchange(decided.json()["redirect_to"])
            # The request was spent.
            assert (await http.get(f"/oauth/requests/{request_id}")).status_code == 404
        assert await redis.get(
            f"oauth:cimd:{mcp_oauth_service._sha256(DOCUMENT)}"
        ), "the document was cached in Redis"

        # The person's scores exist (a finished GrapeRank run).
        async with factory() as db:
            await db.execute(
                update(BrainstormNsec)
                .where(BrainstormNsec.pubkey == me)
                .values(last_time_calculated_graperank=utc_now())
            )
            await db.commit()

        # --- the MCP ---------------------------------------------------------------
        init = await loop_app.mcp(
            _rpc(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "e2e", "version": "0"},
                },
            )
        )
        assert init.status_code == 200, init.text
        result = init.json()["result"]
        assert result["protocolVersion"] == "2025-06-18"
        assert result["serverInfo"]["name"] == "brainstorm"
        npub = keys.public_key().to_bech32()
        assert npub in result["instructions"]
        assert init.headers["mcp-protocol-version"] == "2025-06-18"
        note = await loop_app.mcp(_rpc("notifications/initialized", id_=None))
        assert note.status_code == 202
        listed = (await loop_app.mcp(_rpc("tools/list"))).json()["result"]["tools"]
        names = {t["name"] for t in listed}
        assert {"brainstorm_profile", "brainstorm_trust", "brainstorm_path"} <= names
        assert {"my_preset", "my_graperank", "my_subscription"} <= names

        profile = await loop_app.call("brainstorm_profile", {"pubkey": pks["alice"]})
        assert profile["influence"] == pytest.approx(0.9)
        assert profile["rank"] == 90
        assert profile["observer"] == npub
        trust = await cursor_app.call(
            "brainstorm_trust", {"pubkeys": [pks["alice"], pks["bob"], pks["carol"]]}
        )
        by_hex = {r["pubkey"]: r for r in trust["results"]}
        assert by_hex[pks["alice"]]["influence"] == pytest.approx(0.9)
        assert by_hex[pks["bob"]]["rank"] == 40
        assert by_hex[pks["carol"]]["verified"] is False
        path = await loop_app.call("brainstorm_path", {"to": pks["bob"]})
        assert path["reachable"] is True and path["hops"] == 2
        assert len(path["example_path"]) == 3
        nowhere = await loop_app.call("brainstorm_path", {"to": pks["carol"]})
        assert nowhere["reachable"] is False
        preset = await cursor_app.call("my_preset", {})
        assert preset["current"] == "DEFAULT"
        changed = await cursor_app.call("my_preset", {"set": "RESTRICTIVE"})
        assert changed["changed"] == {"from": "DEFAULT", "to": "RESTRICTIVE"}
        assert (await loop_app.call("my_preset", {}))["current"] == "RESTRICTIVE"
        bad = await loop_app.mcp(
            _rpc("tools/call", {"name": "my_preset", "arguments": {"set": "CUSTOM"}})
        )
        assert bad.json()["result"]["isError"] is True

        # --- refresh, and a retry within the grace ----------------------------------
        first = loop_app.tokens["refresh_token"]
        rotated = await loop_app.refresh()
        assert rotated.status_code == 200, rotated.text
        retried = await loop_app.refresh(first)
        assert retried.status_code == 200, retried.text
        loop_app.tokens = retried.json()
        assert (await loop_app.mcp(_rpc("ping"))).status_code == 200

        # --- Connected apps: the person disconnects Cursor ---------------------------
        grants = (await http.get("/oauth/grants", headers=as_person)).json()["grants"]
        assert [g["client_id"] for g in grants] == [DOCUMENT, loop_app.client_id]
        assert grants[0]["redirect_kind"] == "app"
        assert grants[0]["client_uri"] == "https://cursor.example"
        assert grants[1]["redirect_host"] == "127.0.0.1:53682"
        assert all(g["last_used_at"] for g in grants)
        gone = await http.delete(f"/oauth/grants/{grants[0]['id']}", headers=as_person)
        assert gone.status_code == 204
        refused = await cursor_app.mcp(_rpc("ping"))
        assert refused.status_code == 401
        assert 'error="invalid_token"' in refused.headers["www-authenticate"]
        assert (await cursor_app.refresh()).json()["error"] == "invalid_grant"
        again = await http.delete(f"/oauth/grants/{grants[0]['id']}", headers=as_person)
        assert again.status_code == 404
        # The other app is untouched.
        assert (await loop_app.mcp(_rpc("ping"))).status_code == 200

        # --- the app revokes itself (RFC 7009) ---------------------------------------
        revoked = await http.post(
            "/oauth/revoke",
            data={
                "token": loop_app.tokens["refresh_token"],
                "client_id": loop_app.client_id,
            },
        )
        assert revoked.status_code == 200
        assert (await loop_app.mcp(_rpc("ping"))).status_code == 401
        assert (await loop_app.refresh()).json()["error"] == "invalid_grant"
        assert (await http.get("/oauth/grants", headers=as_person)).json() == {
            "grants": []
        }
        # The session JWT was never an MCP token, nor the other way round.
        assert (await loop_app.mcp(_rpc("ping"), token=session_jwt)).status_code == 401
        async with factory() as db:
            reasons = dict(
                (
                    await db.execute(
                        text(
                            "SELECT client_id, ended_reason FROM mcp_grant "
                            "WHERE pubkey = :pk"
                        ),
                        {"pk": me},
                    )
                ).all()
            )
        assert reasons == {DOCUMENT: "revoked_by_user", loop_app.client_id: "revoked"}

    asyncio.run(main())


def test_a_sign_out_everywhere_ends_every_connected_app(monkeypatch):
    keys = Keys.generate()
    pks = {"me": keys.public_key().to_hex()}

    async def main():
        async with loop_local_stores() as (factory, redis, driver):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url=BASE, follow_redirects=False
            ) as http:
                try:
                    registered = await http.post(
                        "/oauth/register",
                        json={"redirect_uris": [LOOPBACK], "client_name": "E2E Loop"},
                    )
                    loop_app = App(http, registered.json()["client_id"], LOOPBACK)
                    session_jwt = await _sign_in(http, keys)
                    as_person = {"Authorization": f"Bearer {session_jwt}"}
                    request_id = await loop_app.authorize()
                    decided = await http.post(
                        "/oauth/decide",
                        json={"request": request_id, "approve": True},
                        headers=as_person,
                    )
                    await loop_app.exchange(decided.json()["redirect_to"])
                    assert (await loop_app.mcp(_rpc("ping"))).status_code == 200
                    out = await http.post("/user/sessions/revoke", headers=as_person)
                    assert out.status_code in (200, 204), out.text
                    assert (await loop_app.mcp(_rpc("ping"))).status_code == 401
                    assert (await loop_app.refresh()).json()["error"] == "invalid_grant"
                finally:
                    await _cleanup(factory, driver, pks)

    asyncio.run(main())


def test_a_graph_call_reads_postgres_once_and_holds_no_connection_over_neo4j(
    monkeypatch, limiter_redis
):
    """The audit's S1 and S5, measured over HTTP on a real pool: what one
    graph call costs in PostgreSQL statements, pool checkouts and Redis
    commands, and whether the request still holds a connection while it waits
    on Neo4j. Printed for the story's Checks (`-s`)."""
    from sqlalchemy import event

    from app.routers.mcp import tools as mcp_tools

    keys = Keys.generate()
    pks = {
        "me": keys.public_key().to_hex(),
        **{n: Keys.generate().public_key().to_hex() for n in ("alice", "bob", "carol")},
    }
    measured: dict[str, dict[str, int]] = {}

    async def main():
        async with loop_local_stores(pooled=True) as (factory, redis, driver):
            engine = factory.kw["bind"]
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url=BASE, follow_redirects=False
            ) as http:
                try:
                    await _seed_graph(driver, pks)
                    await _measure(http, factory, engine, redis)
                finally:
                    await _cleanup(factory, driver, pks)

    async def _measure(http, factory, engine, redis):
        registered = await http.post(
            "/oauth/register",
            json={"redirect_uris": [LOOPBACK], "client_name": "E2E Loop"},
        )
        loop_app = App(http, registered.json()["client_id"], LOOPBACK)
        session_jwt = await _sign_in(http, keys)
        request_id = await loop_app.authorize()
        decided = await http.post(
            "/oauth/decide",
            json={"request": request_id, "approve": True},
            headers={"Authorization": f"Bearer {session_jwt}"},
        )
        await loop_app.exchange(decided.json()["redirect_to"])
        async with factory() as db:
            await db.execute(
                update(BrainstormNsec)
                .where(BrainstormNsec.pubkey == pks["me"])
                .values(last_time_calculated_graperank=utc_now())
            )
            await db.commit()

        statements: list[str] = []
        checkouts: list[int] = []
        redis_commands: list[str] = []
        held_at_neo4j: list[int] = []
        event.listen(
            engine.sync_engine,
            "before_cursor_execute",
            lambda conn, cursor, statement, *rest: statements.append(statement),
        )
        event.listen(
            engine.sync_engine.pool, "checkout", lambda *a: checkouts.append(1)
        )
        execute_command = redis.execute_command

        async def counted(*args, **kwargs):
            redis_commands.append(str(args[0]))
            return await execute_command(*args, **kwargs)

        monkeypatch.setattr(redis, "execute_command", counted)

        def holding(original):
            async def wrapper(*args, **kwargs):
                held_at_neo4j.append(engine.pool.checkedout())
                return await original(*args, **kwargs)

            return wrapper

        monkeypatch.setattr(
            mcp_tools, "get_user_overview", holding(mcp_tools.get_user_overview)
        )
        monkeypatch.setattr(
            mcp_tools.graph_service,
            "get_shortest_follow_path",
            holding(mcp_tools.graph_service.get_shortest_follow_path),
        )

        for name, args in (
            ("brainstorm_profile", {"pubkey": pks["alice"]}),
            ("brainstorm_path", {"to": pks["bob"]}),
        ):
            await loop_app.call(name, args)  # warm: caches filled once
            for seen in (statements, checkouts, redis_commands, held_at_neo4j):
                seen.clear()
            limits_before = sum(limiter_redis.counts.values())
            await loop_app.call(name, args)
            measured[name] = {
                "postgres_statements": len(statements),
                "pool_checkouts": len(checkouts),
                "redis_commands": len(redis_commands),
                "limiter_incr": sum(limiter_redis.counts.values()) - limits_before,
                "held_at_neo4j": max(held_at_neo4j),
            }
            print(f"ROUND TRIPS {name}: {measured[name]} {statements}")

    asyncio.run(main())
    profile, path = measured["brainstorm_profile"], measured["brainstorm_path"]
    # The grant read (with the account) is the request's only statement; the
    # profile's compromised-key check reads two more on a session of its own.
    assert path["postgres_statements"] == 1
    assert profile["postgres_statements"] == 3
    assert path["held_at_neo4j"] == 0 and profile["held_at_neo4j"] == 0
    assert path["redis_commands"] == 0
    assert path["pool_checkouts"] == 1 and profile["pool_checkouts"] == 2
