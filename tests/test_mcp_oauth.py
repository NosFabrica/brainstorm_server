"""The MCP's OAuth 2.1 authorization server, end to end over HTTP, on fakes
(ADR public-mcp/0001; story public-mcp/1, handles O*)."""

import base64
import json
import secrets
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.api import app
from app.core.config import Settings, settings
from app.routers import mcp as mcp_routers
from app.services import mcp_oauth_service, session_service
from app.utils.auth.auth_util import create_jwt_token, decrypt_jwt_token
from app.utils.auth.mcp_keys import load_hs512_secret
from app.utils.auth.mcp_tokens import decode_access_token, key_id
from app.utils.datetimes import utc_now
from tests.mcp_harness import (
    REDIRECT,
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

BASE = "https://mcp.test.example"


@pytest.fixture
def h(monkeypatch):
    return install(monkeypatch)


# --- discovery ------------------------------------------------------------------


def test_protected_resource_metadata_names_the_mcp_url_and_its_issuer(client, h):
    body = client.get("/.well-known/oauth-protected-resource").json()
    assert body["resource"] == BASE
    assert body["authorization_servers"] == [BASE]
    assert body["bearer_methods_supported"] == ["header"]


def test_the_mcp_path_metadata_names_the_resource_it_was_built_from(client, h):
    body = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert body["resource"] == f"{BASE}/mcp"
    assert body["authorization_servers"] == [BASE]


def test_authorization_server_metadata(client, h):
    body = client.get("/.well-known/oauth-authorization-server").json()
    assert body["issuer"] == BASE
    assert body["authorization_endpoint"] == f"{BASE}/oauth/authorize"
    assert body["token_endpoint"] == f"{BASE}/oauth/token"
    assert body["registration_endpoint"] == f"{BASE}/oauth/register"
    assert body["revocation_endpoint"] == f"{BASE}/oauth/revoke"
    assert body["code_challenge_methods_supported"] == ["S256"]
    assert body["token_endpoint_auth_methods_supported"] == ["none"]
    assert body["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert body["response_types_supported"] == ["code"]
    assert body["client_id_metadata_document_supported"] is True


# --- registration ---------------------------------------------------------------


def test_registration_makes_a_public_client_with_no_secret(client, h):
    response = client.post(
        "/oauth/register",
        json={
            "redirect_uris": [REDIRECT, "http://127.0.0.1/callback"],
            "client_name": "Claude",
            "token_endpoint_auth_method": "client_secret_basic",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["client_id"].startswith("bmc_")
    assert "client_secret" not in body
    assert body["token_endpoint_auth_method"] == "none"
    assert body["redirect_uris"] == [REDIRECT, "http://127.0.0.1/callback"]
    assert h.store.clients[body["client_id"]].client_name == "Claude"
    h.db.commit.assert_awaited()


@pytest.mark.parametrize(
    "uri",
    [
        "http://app.example/callback",  # http off loopback
        "https://app.example/callback#frag",
        "javascript:alert(1)",
        "https://user:pw@app.example/cb",
        "/relative/callback",
        "http://localhost.evil.example/callback",
    ],
)
def test_registration_refuses_a_callback_outside_the_rules(client, h, uri):
    response = client.post("/oauth/register", json={"redirect_uris": [uri]})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"
    assert h.store.clients == {}


def test_registration_refuses_no_callbacks_and_foreign_grant_types(client, h):
    assert client.post("/oauth/register", json={}).json()["error"] == (
        "invalid_redirect_uri"
    )
    response = client.post(
        "/oauth/register",
        json={"redirect_uris": [REDIRECT], "grant_types": ["client_credentials"]},
    )
    assert response.json()["error"] == "invalid_client_metadata"


def test_registration_cleans_a_name_meant_to_mislead(client, h):
    body = client.post(
        "/oauth/register",
        json={"redirect_uris": [REDIRECT], "client_name": "Cla‮ude\x00  x" * 20},
    ).json()
    assert "‮" not in body["client_name"] and "\x00" not in body["client_name"]
    assert len(body["client_name"]) <= 100


def test_registration_bodies_that_are_not_json_or_too_big(client, h):
    assert client.post("/oauth/register", content=b"{").status_code == 400
    big = json.dumps({"redirect_uris": [REDIRECT], "x": "a" * 20000})
    assert client.post("/oauth/register", content=big).status_code == 413


# --- authorize --------------------------------------------------------------------


def test_a_good_request_goes_to_the_consent_page_and_can_be_read(client, h):
    client_id = register(client)
    _, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    assert len(request_id) == 43
    body = client.get(f"/oauth/requests/{request_id}").json()
    assert body["client_name"] == "Test App"
    assert body["client_id"] == client_id
    assert body["redirect_host"] == "app.example"
    assert body["resource"] == BASE
    assert body["expires_at"].endswith("Z")
    # Only its hash is a key: the id itself is nowhere in Redis.
    assert all(request_id not in key for key in h.redis.data)


def test_an_unknown_client_gets_a_page_and_no_redirect(client, h):
    _, challenge = pkce()
    response = authorize(client, "bmc_" + "x" * 22, challenge)
    assert response.status_code == 400
    assert "location" not in response.headers
    assert response.headers["content-type"].startswith("text/html")
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


@pytest.mark.parametrize(
    "redirect",
    [
        "https://evil.example/callback",
        "https://app.example/callback/",
        "https://app.example/callback?x=1",
        "https://app.example:8443/callback",
    ],
)
def test_a_callback_not_registered_is_never_redirected_to(client, h, redirect):
    client_id = register(client)
    _, challenge = pkce()
    response = authorize(client, client_id, challenge, redirect_uri=redirect)
    assert response.status_code == 400
    assert "location" not in response.headers
    assert h.redis.keys_like("oauth:req:") == []


def test_a_callback_given_twice_is_refused_on_a_page(client, h):
    client_id = register(client)
    _, challenge = pkce()
    response = client.get(
        f"/oauth/authorize?client_id={client_id}&redirect_uri={REDIRECT}"
        f"&redirect_uri=https://evil.example/cb&response_type=code"
        f"&code_challenge={challenge}&code_challenge_method=S256",
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "location" not in response.headers


@pytest.mark.parametrize(
    "params, error",
    [
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge_method": None}, "invalid_request"),
        ({"code_challenge": "short"}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"resource": "https://other.example"}, "invalid_target"),
    ],
)
def test_other_faults_go_back_to_the_verified_callback(client, h, params, error):
    """A loopback callback (an app on the person's own machine); a web one gets
    a page instead (`test_mcp_hardening`, review fix 4)."""
    loopback = "http://127.0.0.1:43123/callback"
    client_id = register(client, [loopback])
    _, challenge = pkce()
    response = authorize(client, client_id, challenge, redirect_uri=loopback, **params)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(loopback + "?")
    back = query_of(location)
    assert back["error"] == error
    assert back["state"] == "st-123"
    assert back["iss"] == BASE
    assert h.redis.keys_like("oauth:req:") == []


@pytest.mark.parametrize(
    "resource", [None, BASE, f"{BASE}/", f"{BASE}/mcp", f"{BASE}/mcp/"]
)
def test_the_resource_may_be_left_out_or_name_either_path(client, h, resource):
    client_id = register(client)
    _, challenge = pkce()
    request_id_of(authorize(client, client_id, challenge, resource=resource))


def test_a_loopback_callback_matches_on_any_port_but_not_another_path(client, h):
    client_id = register(client, ["http://127.0.0.1/callback"])
    _, challenge = pkce()
    ok = authorize(
        client, client_id, challenge, redirect_uri="http://127.0.0.1:53682/callback"
    )
    request_id = request_id_of(ok)
    shown = client.get(f"/oauth/requests/{request_id}").json()
    assert shown["redirect_host"] == "127.0.0.1:53682"
    assert query_of(approve(client, request_id))["code"]
    other_path = authorize(
        client, client_id, challenge, redirect_uri="http://127.0.0.1:53682/evil"
    )
    assert other_path.status_code == 400
    other_host = authorize(
        client, client_id, challenge, redirect_uri="http://localhost:53682/callback"
    )
    assert other_host.status_code == 400


def test_a_metadata_document_client_is_fetched_once_and_cached(client, h):
    doc_url = "https://app.example/oauth/client.json"
    h.documents[doc_url] = {
        "client_id": doc_url,
        "client_name": "Doc App",
        "redirect_uris": [REDIRECT],
        "logo_uri": "https://app.example/logo.png",
    }
    _, challenge = pkce()
    first = request_id_of(authorize(client, doc_url, challenge))
    request_id_of(authorize(client, doc_url, challenge))
    assert h.fetches == [doc_url]
    body = client.get(f"/oauth/requests/{first}").json()
    assert body["client_name"] == "Doc App"
    assert body["logo_uri"] == "https://app.example/logo.png"


@pytest.mark.parametrize(
    "document",
    [
        {"client_id": "https://other.example/c.json", "redirect_uris": [REDIRECT]},
        {"client_id": "DOC", "redirect_uris": ["http://app.example/cb"]},
        {
            "client_id": "DOC",
            "redirect_uris": [REDIRECT],
            "token_endpoint_auth_method": "private_key_jwt",
        },
        {"client_id": "DOC"},
    ],
)
def test_a_metadata_document_that_does_not_stand_gets_a_page(client, h, document):
    doc_url = "https://app.example/oauth/client.json"
    h.documents[doc_url] = {
        k: (doc_url if v == "DOC" else v) for k, v in document.items()
    }
    _, challenge = pkce()
    response = authorize(client, doc_url, challenge)
    assert response.status_code == 400
    assert "location" not in response.headers


def test_an_unreadable_metadata_document_gets_a_page(client, h):
    _, challenge = pkce()
    response = authorize(client, "https://app.example/missing.json", challenge)
    assert response.status_code == 400
    assert "couldn" in response.text


def test_an_unknown_or_malformed_request_id_is_404(client, h):
    assert client.get("/oauth/requests/" + "a" * 43).status_code == 404
    assert client.get("/oauth/requests/nope").status_code == 404


# --- decide -----------------------------------------------------------------------


def test_deciding_needs_a_session(h):
    tc = TestClient(app)
    response = tc.post("/oauth/decide", json={"request": "a" * 43, "approve": True})
    assert response.status_code == 401


def test_an_mcp_access_token_cannot_decide(client, h, caller):
    tokens = connect(client)
    app.dependency_overrides.pop(
        next(k for k in app.dependency_overrides if k.__name__ == "verify_token")
    )
    response = client.post(
        "/oauth/decide",
        json={"request": "a" * 43, "approve": True},
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert response.status_code == 401


def test_approving_mints_a_code_for_the_callback_and_spends_the_request(
    client, h, caller
):
    client_id = register(client)
    _, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    redirect_to = approve(client, request_id)
    assert redirect_to.startswith(REDIRECT + "?")
    back = query_of(redirect_to)
    assert back["state"] == "st-123" and back["iss"] == BASE
    assert len(back["code"]) == 43
    assert client.get(f"/oauth/requests/{request_id}").status_code == 404
    again = client.post("/oauth/decide", json={"request": request_id, "approve": True})
    assert again.status_code == 404
    [code_key] = h.redis.keys_like("oauth:code:")
    bound = json.loads(h.redis.data[code_key])
    assert bound["pubkey"] == caller.pubkey and bound["client_id"] == client_id
    assert back["code"] not in code_key
    assert h.redis.ttl[code_key] == 300


def test_denying_sends_access_denied_back_with_the_state(client, h):
    client_id = register(client)
    _, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    back = query_of(approve(client, request_id, approve=False))
    assert back["error"] == "access_denied" and back["state"] == "st-123"
    assert "code" not in back
    assert h.redis.keys_like("oauth:code:") == []


# --- token: authorization_code --------------------------------------------------------


def test_the_code_becomes_an_hs512_at_jwt_for_the_person(client, h, caller):
    tokens = connect(client)
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == 3600
    assert tokens["refresh_token"].startswith("bsr_")
    header = jwt.get_unverified_header(tokens["access_token"])
    assert header["typ"] == "at+jwt" and header["alg"] == "HS512" and header["kid"]
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    assert claims["iss"] == BASE and claims["aud"] == BASE
    assert claims["sub"] == caller.pubkey
    assert claims["client_id"] == tokens["_client_id"]
    assert claims["exp"] - claims["iat"] == 3600
    [grant] = h.store.grants.values()
    assert claims["grant_id"] == grant.id and claims["session_version"] == 0
    assert grant.refresh_hash != tokens["refresh_token"]
    assert len(grant.refresh_hash) == 64


def _code(client, client_id: str) -> tuple[str, str]:
    verifier, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    return query_of(approve(client, request_id))["code"], verifier


def test_a_code_works_once_and_its_reuse_ends_the_grant(client, h):
    client_id = register(client)
    code, verifier = _code(client, client_id)
    assert exchange(client, client_id, code, verifier).status_code == 200
    second = exchange(client, client_id, code, verifier)
    assert second.status_code == 400 and second.json()["error"] == "invalid_grant"
    [grant] = h.store.grants.values()
    assert grant.ended_reason == "code_reuse"


@pytest.mark.parametrize(
    "change",
    [
        {"code_verifier": "x" * 43},
        {"client_id": "bmc_" + "y" * 22},
        {"redirect_uri": "https://app.example/other"},
        {"resource": "https://other.example"},
    ],
)
def test_a_code_is_bound_and_a_wrong_try_spends_it(client, h, change):
    client_id = register(client)
    code, verifier = _code(client, client_id)
    asked = {"client_id": client_id, "code_verifier": verifier, **change}
    wrong = exchange(
        client, asked.pop("client_id"), code, asked.pop("code_verifier"), **asked
    )
    assert wrong.status_code == 400 and wrong.json()["error"] == "invalid_grant"
    assert exchange(client, client_id, code, verifier).status_code == 400
    assert h.store.grants == {}


def test_a_sign_out_everywhere_between_approval_and_exchange_kills_the_code(
    client, h, caller
):
    client_id = register(client)
    code, verifier = _code(client, client_id)
    h.store.versions[caller.pubkey] = 1
    response = exchange(client, client_id, code, verifier)
    assert response.json()["error"] == "invalid_grant"


def test_the_token_endpoint_takes_a_form_once_per_field(client, h):
    as_json = client.post("/oauth/token", json={"grant_type": "refresh_token"})
    assert as_json.status_code == 400 and as_json.json()["error"] == "invalid_request"
    repeated = client.post(
        "/oauth/token",
        content="grant_type=refresh_token&client_id=a&client_id=b",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert repeated.json()["error"] == "invalid_request"
    other = client.post("/oauth/token", data={"grant_type": "password"})
    assert other.json()["error"] == "unsupported_grant_type"
    assert other.headers["cache-control"] == "no-store"


def test_http_basic_names_the_client_and_must_agree_with_the_form(client, h):
    client_id = register(client)
    code, verifier = _code(client, client_id)
    basic = base64.b64encode(f"{client_id}:".encode()).decode()
    response = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "code_verifier": verifier,
        },
        headers={"Authorization": f"Basic {basic}"},
    )
    assert response.status_code == 200
    mismatch = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "client_id": "other"},
        headers={"Authorization": f"Basic {basic}"},
    )
    assert mismatch.status_code == 401 and mismatch.json()["error"] == "invalid_client"


# --- token: refresh_token ------------------------------------------------------------


def test_refresh_rotates_and_a_replaced_token_ends_the_grant(client, h):
    tokens = connect(client)
    client_id = tokens["_client_id"]
    first = refresh(client, client_id, tokens["refresh_token"])
    assert first.status_code == 200
    newer = first.json()["refresh_token"]
    assert newer != tokens["refresh_token"]
    # Past the reuse grace (tests/test_mcp_token_robustness.py has the retry).
    [grant] = h.store.grants.values()
    grant.refresh_rotated_at -= timedelta(
        seconds=settings.mcp_refresh_reuse_grace_seconds + 1
    )
    reuse = refresh(client, client_id, tokens["refresh_token"])
    assert reuse.status_code == 400 and reuse.json()["error"] == "invalid_grant"
    assert grant.ended_reason == "refresh_reuse"
    # Whoever held the newer token is out too, and so is its access token.
    assert refresh(client, client_id, newer).json()["error"] == "invalid_grant"
    assert mcp(client, first.json()["access_token"], _ping()).status_code == 401


def test_another_clients_refresh_token_is_refused_and_not_spent(client, h):
    tokens = connect(client)
    other = register(client)
    assert refresh(client, other, tokens["refresh_token"]).json()["error"] == (
        "invalid_grant"
    )
    assert (
        refresh(client, tokens["_client_id"], tokens["refresh_token"]).status_code
        == 200
    )


def test_an_idle_refresh_token_ends_the_grant(client, h):
    tokens = connect(client)
    [grant] = h.store.grants.values()
    grant.refresh_expires_at = utc_now() - timedelta(seconds=1)
    response = refresh(client, tokens["_client_id"], tokens["refresh_token"])
    assert response.json()["error"] == "invalid_grant"
    assert grant.ended_reason == "idle"


def test_a_sign_out_everywhere_ends_the_grant_at_refresh(client, h, caller):
    tokens = connect(client)
    h.store.versions[caller.pubkey] = 3
    response = refresh(client, tokens["_client_id"], tokens["refresh_token"])
    assert response.json()["error"] == "invalid_grant"
    [grant] = h.store.grants.values()
    assert grant.ended_reason == "sessions_revoked"


def test_a_grant_refreshing_in_a_loop_is_held_back_on_its_own(client, h):
    tokens = connect(client)
    token = tokens["refresh_token"]
    for _ in range(10):
        response = refresh(client, tokens["_client_id"], token)
        assert response.status_code == 200
        token = response.json()["refresh_token"]
    held = refresh(client, tokens["_client_id"], token)
    assert held.status_code == 429
    assert held.headers.get("retry-after")
    # Not spent: the same token works once the window passes.
    assert next(iter(h.store.grants.values())).ended_at is None


# --- revoke ----------------------------------------------------------------------


def test_revoking_the_refresh_token_ends_the_grant_and_its_access_token(client, h):
    tokens = connect(client)
    assert mcp(client, tokens["access_token"], _ping()).status_code == 200
    response = client.post(
        "/oauth/revoke",
        data={"token": tokens["refresh_token"], "client_id": tokens["_client_id"]},
    )
    assert response.status_code == 200
    assert mcp(client, tokens["access_token"], _ping()).status_code == 401


def test_revoking_with_the_access_token_ends_the_grant(client, h):
    tokens = connect(client)
    client.post("/oauth/revoke", data={"token": tokens["access_token"]})
    [grant] = h.store.grants.values()
    assert grant.ended_reason == "revoked"


def test_revoking_is_silent_for_unknown_tokens_and_other_clients(client, h):
    tokens = connect(client)
    assert client.post("/oauth/revoke", data={"token": "nope"}).status_code == 200
    other = client.post(
        "/oauth/revoke", data={"token": tokens["refresh_token"], "client_id": "x"}
    )
    assert other.status_code == 200
    assert next(iter(h.store.grants.values())).ended_at is None


# --- the resource server ----------------------------------------------------------


def _ping():
    return {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def test_no_token_is_a_401_naming_the_resource_metadata(client, h):
    response = mcp(client, None, _ping())
    assert response.status_code == 401
    # The scope too (MCP authorization § Scope Selection Strategy; ADR D24).
    assert response.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp", '
        'scope="brainstorm"'
    )


def test_the_401_points_at_the_metadata_of_the_endpoint_clients_connect_to(client, h):
    # ADR D25: the endpoint is <base>/mcp, so the challenge names the metadata
    # built from it, whose resource is exactly that URL (RFC 9728 § 3.3).
    challenge = mcp(client, None, _ping()).headers["www-authenticate"]
    url = challenge.split('resource_metadata="', 1)[1].split('"', 1)[0]
    assert url == f"{BASE}/.well-known/oauth-protected-resource/mcp"
    prm = client.get(url.removeprefix(BASE)).json()
    assert prm["resource"] == f"{BASE}/mcp"
    assert prm["authorization_servers"] == [BASE]


def test_the_default_public_url_is_the_sites_origin():
    # ADR D25: no host of its own; the issuer is the site's origin.
    assert Settings.model_fields["mcp_public_url"].default == "https://brainstorm.world"


def test_an_invalid_token_is_a_401_naming_the_scope_too(client, h):
    response = mcp(client, "not.a.token", _ping())
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp", '
        'scope="brainstorm", error="invalid_token"'
    )


def test_a_session_token_is_refused_at_mcp(client, h, caller):
    session = create_jwt_token(caller.pubkey, timedelta(hours=1))
    response = mcp(client, session, _ping())
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


def test_an_mcp_token_is_never_a_session(client, h):
    tokens = connect(client)
    assert decrypt_jwt_token(tokens["access_token"]) is None


def test_an_hs256_token_shaped_like_an_access_token_is_refused(client, h, caller):
    forged = jwt.encode(
        {
            "iss": BASE,
            "aud": BASE,
            "sub": caller.pubkey,
            "client_id": "c",
            "grant_id": "g",
            "session_version": 0,
            "iat": utc_now(),
            "exp": utc_now() + timedelta(hours=1),
        },
        settings.auth_secret_key,
        algorithm="HS256",
        headers={"typ": "at+jwt"},
    )
    assert decode_access_token(forged) is None
    assert decrypt_jwt_token(forged) is None
    assert mcp(client, forged, _ping()).status_code == 401


def _resigned(token: str, key, **claims) -> str:
    payload = jwt.decode(token, options={"verify_signature": False})
    payload.update(claims)
    kid = jwt.get_unverified_header(token)["kid"]
    return jwt.encode(
        payload, key, algorithm="HS512", headers={"typ": "at+jwt", "kid": kid}
    )


def test_tokens_with_another_key_audience_or_an_expiry_are_refused(client, h):
    tokens = connect(client)
    stranger = secrets.token_bytes(64)
    ours = load_hs512_secret(settings.mcp_signing_key)
    now = int(utc_now().timestamp())
    for bad in (
        _resigned(tokens["access_token"], stranger),
        _resigned(tokens["access_token"], ours, aud="https://elsewhere.example"),
        _resigned(tokens["access_token"], ours, iss="https://elsewhere.example"),
        _resigned(tokens["access_token"], ours, exp=now - 120),
    ):
        assert mcp(client, bad, _ping()).status_code == 401
    unsigned_typ = jwt.encode(
        jwt.decode(tokens["access_token"], options={"verify_signature": False}),
        ours,
        algorithm="HS512",
        headers={"kid": key_id()},
    )
    assert mcp(client, unsigned_typ, _ping()).status_code == 401


def test_a_sign_out_everywhere_ends_the_grant_at_the_next_call(client, h, caller):
    tokens = connect(client)
    h.store.versions[caller.pubkey] = 1
    assert mcp(client, tokens["access_token"], _ping()).status_code == 401
    assert next(iter(h.store.grants.values())).ended_reason == "sessions_revoked"


def test_revoke_sessions_ends_every_grant_in_its_transaction(monkeypatch):
    bump = AsyncMock(return_value=4)
    end = AsyncMock(return_value=2)
    cache = AsyncMock()
    monkeypatch.setattr(session_service, "bump_session_version_on_db", bump)
    monkeypatch.setattr(session_service, "end_mcp_grants_for_pubkey_on_db", end)
    monkeypatch.setattr(session_service, "cache_session_version", cache)
    db = AsyncMock()
    calls = MagicMock()
    db.commit.side_effect = lambda: calls("commit")
    end.side_effect = lambda *a, **k: calls("end") or 2

    import asyncio

    asyncio.run(session_service.revoke_sessions(db, "ab" * 32))
    assert end.await_args.args[1:3] == ("ab" * 32, "sessions_revoked")
    assert [c.args[0] for c in calls.call_args_list] == ["end", "commit"]


def test_a_grant_ended_or_handed_to_another_person_is_refused(client, h):
    tokens = connect(client)
    [grant] = h.store.grants.values()
    grant.pubkey = "cd" * 32
    assert mcp(client, tokens["access_token"], _ping()).status_code == 401


# --- secrets stay out of the logs -------------------------------------------------


def test_no_code_or_token_reaches_a_log_line(client, h, monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(mcp_oauth_service, "logger", logger)
    tokens = connect(client)
    refreshed = refresh(client, tokens["_client_id"], tokens["refresh_token"]).json()
    secrets_seen = [
        tokens["access_token"],
        tokens["refresh_token"],
        refreshed["access_token"],
        refreshed["refresh_token"],
    ]
    logged = " ".join(str(c) for c in logger.mock_calls)
    assert logged  # it does log the flow
    assert not any(s in logged for s in secrets_seen)
    assert "code=" not in logged


# --- mounting, CORS and settings -------------------------------------------------


def test_nothing_is_mounted_while_the_mcp_is_off(monkeypatch):
    monkeypatch.setattr(settings, "mcp_enabled", False)
    target = APIRouter()
    mcp_routers.include_mcp_routers(target)
    assert target.routes == []


def test_cors_exposes_the_sign_in_challenge_and_protocol_version(client, h):
    response = client.post(
        "/mcp", json=_ping(), headers={"Origin": "https://inspector.example"}
    )
    exposed = response.headers["access-control-expose-headers"].lower()
    assert "www-authenticate" in exposed and "mcp-protocol-version" in exposed


def _pem(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _hs512() -> str:
    return "hs512:" + base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(
        b"="
    ).decode("ascii")


def test_settings_demand_an_hs512_secret_and_an_origin_when_on():
    with pytest.raises(ValueError, match="MCP_SIGNING_KEY"):
        Settings(mcp_enabled=True, mcp_signing_key="")
    with pytest.raises(ValueError, match="hs512"):
        Settings(mcp_enabled=True, mcp_signing_key="not a key")
    p384 = _pem(ec.generate_private_key(ec.SECP384R1()))
    with pytest.raises(ValueError, match="P-256"):
        Settings(mcp_enabled=True, mcp_signing_key=p384)
    good = _hs512()
    with pytest.raises(ValueError, match="https"):
        Settings(
            mcp_enabled=True, mcp_signing_key=good, mcp_public_url="http://x.example"
        )
    with pytest.raises(ValueError, match="origin"):
        Settings(
            mcp_enabled=True,
            mcp_signing_key=good,
            mcp_public_url="https://x.example/mcp",
        )
    loaded = Settings(
        mcp_enabled=True, mcp_signing_key=good, mcp_public_url="https://x.example/"
    )
    assert loaded.mcp_public_url == "https://x.example"
    # Deprecated until the rotation (D26): the legacy P-256 PEM, one line with \n.
    legacy = _pem(ec.generate_private_key(ec.SECP256R1())).replace("\n", "\\n")
    assert Settings(mcp_enabled=True, mcp_signing_key=legacy).mcp_enabled
    # Off, nothing is demanded.
    assert Settings(mcp_enabled=False, mcp_signing_key="").mcp_enabled is False


def test_the_signing_key_never_shows_in_the_settings_repr():
    secret = settings.mcp_signing_key.removeprefix("hs512:")
    assert secret[:20] not in repr(settings)


def test_the_sweep_deletes_stale_grants_before_unused_clients(monkeypatch):
    """A registration whose last grant the sweep removes is unused in that same
    sweep (found against Postgres by the integration test)."""
    order: list[str] = []

    async def grants(db, before):
        order.append("grants")
        return 1

    async def clients(db, before):
        order.append("clients")
        return 1

    monkeypatch.setattr(mcp_oauth_service, "delete_stale_mcp_grants_on_db", grants)
    monkeypatch.setattr(mcp_oauth_service, "delete_unused_mcp_clients_on_db", clients)
    import asyncio

    assert asyncio.run(mcp_oauth_service.sweep(AsyncMock())) == (1, 1)
    assert order == ["grants", "clients"]


def test_the_approved_redirect_is_on_the_host_the_consent_page_showed(client, h):
    from urllib.parse import urlsplit

    client_id = register(client)
    _, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    shown = client.get(f"/oauth/requests/{request_id}").json()["redirect_host"]
    assert urlsplit(approve(client, request_id)).netloc == shown == "app.example"
