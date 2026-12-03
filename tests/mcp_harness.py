"""In-memory stand-ins for the MCP OAuth server's Redis, tables and session
versions, so the fast suite drives every endpoint with no services.

`install(monkeypatch)` patches them into `app.services.mcp_oauth_service` and
overrides `get_db`; the same flows run against real Postgres and Redis in
`tests/integration/test_mcp_oauth_integration.py`.
"""

import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from app.api import app
from app.core.database import get_db
from app.repos.mcp_oauth_repo import GrantAndAccount
from app.services import mcp_oauth_service
from app.services.mcp_oauth_service import McpAccount, s256
from app.utils.datetimes import utc_now


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int | None] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(
        self, key: str, value: Any, ex: int | None = None, nx: bool = False
    ) -> bool | None:
        if nx and key in self.data:
            return None
        self.data[key] = str(value)
        self.ttl[key] = ex
        return True

    async def getdel(self, key: str) -> str | None:
        self.ttl.pop(key, None)
        return self.data.pop(key, None)

    def keys_like(self, prefix: str) -> list[str]:
        return [k for k in self.data if k.startswith(prefix)]


@dataclass
class Store:
    clients: dict[str, Any] = field(default_factory=dict)
    grants: dict[str, Any] = field(default_factory=dict)
    versions: dict[str, int] = field(default_factory=dict)
    # The person's account row, as /mcp's grant read joins it (none: no row).
    accounts: dict[str, McpAccount] = field(default_factory=dict)

    async def insert_client(self, db, client) -> None:
        self.clients[client.client_id] = client

    async def select_client(self, db, client_id):
        return self.clients.get(client_id)

    async def insert_grant(self, db, grant) -> None:
        # Postgres' server default; microseconds apart keep "newest first" exact.
        grant.created_at = utc_now() + timedelta(microseconds=len(self.grants))
        self.grants[grant.id] = grant

    async def select_grant(self, db, grant_id):
        return self.grants.get(grant_id)

    async def select_grant_with_account(self, db, grant_id):
        grant = self.grants.get(grant_id)
        if grant is None:
            return None
        account = self.accounts.get(grant.pubkey)
        return GrantAndAccount(
            grant=grant,
            has_account=account is not None and account.exists,
            session_version=self.versions.get(grant.pubkey, 0),
            scores_calculated_at=(
                utc_now() if account is not None and account.scores_ready else None
            ),
            graperank_preset=account.graperank_preset if account else None,
        )

    async def find_by_refresh(self, db, refresh_hash):
        for g in self.grants.values():
            held = (g.refresh_hash, g.sibling_refresh_hash, g.prev_refresh_hash)
            if refresh_hash in held or refresh_hash in (g.retired_refresh_hashes or []):
                return g.id
        return None

    async def lock(self, db, grant_id):
        return self.grants.get(grant_id)

    async def count_unused_clients(self, db, created_after) -> int:
        used = {g.client_id for g in self.grants.values()}
        return sum(1 for c in self.clients if c not in used)

    async def live_for_pubkey(self, db, pubkey, now):
        live = [
            g
            for g in self.grants.values()
            if g.pubkey == pubkey and g.ended_at is None and g.refresh_expires_at > now
        ]
        return sorted(live, key=lambda g: g.created_at, reverse=True)

    async def rotate(
        self,
        db,
        grant_id,
        *,
        new_hash,
        old_hash,
        retired_hashes,
        retired_times,
        expires_at,
        now,
    ) -> None:
        grant = self.grants[grant_id]
        grant.refresh_hash, grant.prev_refresh_hash = new_hash, old_hash
        grant.sibling_refresh_hash = None
        grant.retired_refresh_hashes = list(retired_hashes)
        grant.retired_refresh_times = list(retired_times)
        grant.refresh_rotated_at = now
        grant.refresh_expires_at, grant.last_used_at = expires_at, now

    async def add_sibling(self, db, grant_id, *, sibling_hash, expires_at, now):
        grant = self.grants[grant_id]
        grant.sibling_refresh_hash = sibling_hash
        grant.refresh_expires_at, grant.last_used_at = expires_at, now

    async def end(self, db, grant_id, reason, now) -> bool:
        grant = self.grants.get(grant_id)
        if grant is None or grant.ended_at is not None:
            return False
        grant.ended_at, grant.ended_reason = now, reason
        return True

    async def touch(self, db, grant_id, now) -> None:
        self.grants[grant_id].last_used_at = now

    async def session_version(self, db, pubkey) -> int:
        return self.versions.get(pubkey, 0)


@dataclass
class Harness:
    redis: FakeRedis
    store: Store
    db: AsyncMock
    documents: dict[str, Any]
    fetches: list[str]


REDIRECT = "https://app.example/callback"


def install(monkeypatch) -> Harness:
    redis, store, db = FakeRedis(), Store(), AsyncMock()
    documents: dict[str, Any] = {}
    fetches: list[str] = []

    async def fetch(client_id: str):
        fetches.append(client_id)
        if client_id not in documents:
            raise mcp_oauth_service.ClientMetadataError(
                f"{client_id} answered HTTP 404."
            )
        return documents[client_id]

    patches = {
        "redis_client": redis,
        "insert_mcp_client_on_db": store.insert_client,
        "select_mcp_client_on_db": store.select_client,
        "insert_mcp_grant_on_db": store.insert_grant,
        "select_mcp_grant_on_db": store.select_grant,
        "select_mcp_grant_with_account_on_db": store.select_grant_with_account,
        "find_mcp_grant_id_by_refresh_hash_on_db": store.find_by_refresh,
        "lock_mcp_grant_on_db": store.lock,
        "count_unused_mcp_clients_on_db": store.count_unused_clients,
        "select_live_mcp_grants_for_pubkey_on_db": store.live_for_pubkey,
        "rotate_mcp_refresh_on_db": store.rotate,
        "add_mcp_refresh_sibling_on_db": store.add_sibling,
        "end_mcp_grant_on_db": store.end,
        "touch_mcp_grant_on_db": store.touch,
        "select_session_version_on_db": store.session_version,
        "fetch_client_metadata": fetch,
    }
    for name, value in patches.items():
        monkeypatch.setattr(mcp_oauth_service, name, value)

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    return Harness(redis, store, db, documents, fetches)


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    return verifier, s256(verifier)


def query_of(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def register(tc: TestClient, redirect_uris: list[str] | None = None, **extra) -> str:
    body = {"redirect_uris": redirect_uris or [REDIRECT], "client_name": "Test App"}
    response = tc.post("/oauth/register", json={**body, **extra})
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


def authorize(tc: TestClient, client_id: str, challenge: str, **params):
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-123",
        "resource": "https://mcp.test.example",
        **params,
    }
    query = {k: v for k, v in query.items() if v is not None}
    return tc.get("/oauth/authorize", params=query, follow_redirects=False)


def request_id_of(response) -> str:
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith("http://localhost:3000/connect?request=")
    return query_of(location)["request"]


def approve(tc: TestClient, request_id: str, approve: bool = True) -> str:
    response = tc.post(
        "/oauth/decide", json={"request": request_id, "approve": approve}
    )
    assert response.status_code == 200, response.text
    return response.json()["redirect_to"]


def exchange(tc: TestClient, client_id: str, code: str, verifier: str, **extra):
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT,
        "client_id": client_id,
        "code_verifier": verifier,
        **extra,
    }
    return tc.post(
        "/oauth/token", data={k: v for k, v in form.items() if v is not None}
    )


def connect(tc: TestClient) -> dict[str, Any]:
    """Register, authorize, approve and exchange: the token answer, plus the
    client_id under `_client_id`."""
    client_id = register(tc)
    verifier, challenge = pkce()
    request_id = request_id_of(authorize(tc, client_id, challenge))
    code = query_of(approve(tc, request_id))["code"]
    response = exchange(tc, client_id, code, verifier)
    assert response.status_code == 200, response.text
    return {**response.json(), "_client_id": client_id}


def refresh(tc: TestClient, client_id: str, refresh_token: str):
    return tc.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        },
    )


def mcp(tc: TestClient, token: str | None, message: Any, headers: dict | None = None):
    sent = dict(headers or {})
    if token:
        sent["Authorization"] = f"Bearer {token}"
    return tc.post("/mcp", json=message, headers=sent)
