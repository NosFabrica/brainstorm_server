"""Connected apps: the person's own list of grants and the Disconnect button,
`GET /oauth/grants` and `DELETE /oauth/grants/{id}`, on fakes (ADR
public-mcp/0001 D14; story public-mcp/1, handles A*)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.utils.api_validators import verify_token
from app.utils.datetimes import utc_now
from tests.mcp_harness import (
    approve,
    authorize,
    connect,
    exchange,
    install,
    mcp,
    pkce,
    query_of,
    refresh,
    register,
    request_id_of,
)

CURSOR = "cursor://anysphere.cursor-retrieval/oauth/callback"


@pytest.fixture
def h(monkeypatch):
    return install(monkeypatch)


def _ping():
    return {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def _connect_app(tc: TestClient) -> dict:
    client_id = register(
        tc, [CURSOR], client_name="Cursor", client_uri="https://cursor.example"
    )
    verifier, challenge = pkce()
    request_id = request_id_of(authorize(tc, client_id, challenge, redirect_uri=CURSOR))
    code = query_of(approve(tc, request_id))["code"]
    response = exchange(tc, client_id, code, verifier, redirect_uri=CURSOR)
    assert response.status_code == 200, response.text
    return {**response.json(), "_client_id": client_id}


def _grants(tc: TestClient) -> list[dict]:
    response = tc.get("/oauth/grants")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["grants"]


def test_both_need_a_session(h):
    tc = TestClient(app)
    assert tc.get("/oauth/grants").status_code == 401
    assert tc.delete("/oauth/grants/" + "a" * 32).status_code == 401


def test_an_mcp_access_token_cannot_list_or_disconnect(client, h):
    tokens = connect(client)
    app.dependency_overrides.pop(verify_token)
    bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert client.get("/oauth/grants", headers=bearer).status_code == 401
    [grant] = h.store.grants.values()
    assert client.delete(f"/oauth/grants/{grant.id}", headers=bearer).status_code == 401
    assert grant.ended_at is None


def test_nobody_connected_is_an_empty_list(client, h):
    assert _grants(client) == []


def test_the_list_names_each_app_and_where_it_connects_newest_first(client, h):
    web = connect(client)
    app_tokens = _connect_app(client)
    first, second = _grants(client)
    assert set(first) == {
        "id",
        "client_id",
        "client_name",
        "client_uri",
        "redirect_kind",
        "redirect_host",
        "created_at",
        "last_used_at",
    }
    assert first["client_id"] == app_tokens["_client_id"]
    assert first["client_name"] == "Cursor"
    assert first["client_uri"] == "https://cursor.example"
    assert first["redirect_kind"] == "app"
    assert first["redirect_host"] == "cursor://anysphere.cursor-retrieval"
    assert second["client_id"] == web["_client_id"]
    assert second["client_uri"] is None
    assert (second["redirect_kind"], second["redirect_host"]) == (
        "web",
        "app.example",
    )
    for row in (first, second):
        assert row["created_at"].endswith("Z") and row["last_used_at"].endswith("Z")
    assert first["created_at"] >= second["created_at"]


def test_the_list_holds_only_the_callers_live_grants(client, h, caller):
    connect(client)
    ended, lapsed, someone_elses, live = (connect(client) for _ in range(4))
    by_client = {g.client_id: g for g in h.store.grants.values()}
    by_client[ended["_client_id"]].ended_at = utc_now()
    by_client[lapsed["_client_id"]].refresh_expires_at = utc_now() - timedelta(
        seconds=1
    )
    by_client[someone_elses["_client_id"]].pubkey = "cd" * 32
    listed = {g["client_id"] for g in _grants(client)}
    assert live["_client_id"] in listed
    assert (
        not {
            ended["_client_id"],
            lapsed["_client_id"],
            someone_elses["_client_id"],
        }
        & listed
    )
    assert len(listed) == 2


def test_disconnecting_ends_the_grant_its_access_token_and_its_refresh(client, h):
    """End to end: mint -> call ok -> disconnect -> call refused -> refresh refused."""
    tokens = _connect_app(client)
    assert mcp(client, tokens["access_token"], _ping()).status_code == 200
    [row] = _grants(client)

    response = client.delete(f"/oauth/grants/{row['id']}")
    assert response.status_code == 204 and response.content == b""
    h.db.commit.assert_awaited()

    grant = h.store.grants[row["id"]]
    assert grant.ended_reason == "revoked_by_user"
    refused = mcp(client, tokens["access_token"], _ping())
    assert refused.status_code == 401
    assert "resource_metadata=" in refused.headers["www-authenticate"]
    again = refresh(client, tokens["_client_id"], tokens["refresh_token"])
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    assert _grants(client) == []
    # Already ended: the same 404 as a grant that isn't yours.
    assert client.delete(f"/oauth/grants/{row['id']}").status_code == 404


def test_another_persons_grant_is_404_and_untouched(client, h):
    connect(client)
    [grant] = h.store.grants.values()
    grant.pubkey = "cd" * 32
    response = client.delete(f"/oauth/grants/{grant.id}")
    assert response.status_code == 404
    assert grant.ended_at is None


@pytest.mark.parametrize("grant_id", ["nope", "A" * 32, "a" * 31, "a" * 33, "%00"])
def test_a_malformed_or_unknown_id_is_404(client, h, grant_id):
    connect(client)
    assert client.delete(f"/oauth/grants/{grant_id}").status_code == 404
    assert next(iter(h.store.grants.values())).ended_at is None


def test_disconnecting_one_leaves_the_others(client, h):
    keep = connect(client)
    drop = _connect_app(client)
    drop_id = next(
        g.id for g in h.store.grants.values() if g.client_id == drop["_client_id"]
    )
    assert client.delete(f"/oauth/grants/{drop_id}").status_code == 204
    assert mcp(client, keep["access_token"], _ping()).status_code == 200
    assert [g["client_id"] for g in _grants(client)] == [keep["_client_id"]]
