"""Refresh reuse grace and signing-key rotation, on fakes (ADR public-mcp/0001
D4, D15; story public-mcp/1, handles R*)."""

import base64
import hashlib
import secrets
from datetime import timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import Settings, settings
from app.services import mcp_oauth_service
from app.utils.auth.mcp_keys import load_hs512_secret
from app.utils.auth.mcp_tokens import decode_access_token, key_id
from tests.mcp_harness import connect, install, mcp, refresh

GRACE = 30


@pytest.fixture
def h(monkeypatch):
    monkeypatch.setattr(settings, "mcp_refresh_reuse_grace_seconds", GRACE)
    return install(monkeypatch)


def _ping():
    return {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def _age_rotation(grant, seconds: int) -> None:
    grant.refresh_rotated_at -= timedelta(seconds=seconds)


# --- refresh reuse grace ---------------------------------------------------------


def test_the_default_grace_is_30_seconds():
    assert Settings.model_fields["mcp_refresh_reuse_grace_seconds"].default == 30


def test_a_retry_within_the_grace_keeps_the_grant(client, h):
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    lost = refresh(client, client_id, first)
    assert lost.status_code == 200
    [grant] = h.store.grants.values()
    _age_rotation(grant, GRACE - 5)

    retried = refresh(client, client_id, first)
    assert retried.status_code == 200, retried.text
    assert grant.ended_at is None
    body = retried.json()
    assert body["refresh_token"] not in (first, lost.json()["refresh_token"])
    assert mcp(client, body["access_token"], _ping()).status_code == 200
    # The chain goes on from the retry's token.
    onward = refresh(client, client_id, body["refresh_token"])
    assert onward.status_code == 200 and grant.ended_at is None


def test_a_retry_leaves_the_rotations_token_live_beside_its_own(client, h):
    """The retry mints a sibling: the token the lost answer carried still works
    (a second retry is reuse: `test_mcp_hardening`)."""
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    rotated = refresh(client, client_id, first).json()["refresh_token"]
    sibling = refresh(client, client_id, first).json()["refresh_token"]
    grant = next(iter(h.store.grants.values()))
    assert grant.refresh_hash != grant.sibling_refresh_hash
    assert {grant.refresh_hash, grant.sibling_refresh_hash} == {
        mcp_oauth_service._sha256(rotated),
        mcp_oauth_service._sha256(sibling),
    }
    assert grant.ended_at is None


def test_a_retry_does_not_extend_the_grace(client, h):
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    refresh(client, client_id, first)
    [grant] = h.store.grants.values()
    rotated = grant.refresh_rotated_at
    assert refresh(client, client_id, first).status_code == 200
    assert grant.refresh_rotated_at == rotated
    _age_rotation(grant, GRACE + 1)
    late = refresh(client, client_id, first)
    assert late.json()["error"] == "invalid_grant"
    assert grant.ended_reason == "refresh_reuse"


def test_reuse_after_the_grace_ends_the_grant(client, h):
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    newer = refresh(client, client_id, first).json()
    [grant] = h.store.grants.values()
    _age_rotation(grant, GRACE + 1)
    reuse = refresh(client, client_id, first)
    assert reuse.status_code == 400 and reuse.json()["error"] == "invalid_grant"
    assert grant.ended_reason == "refresh_reuse"
    assert refresh(client, client_id, newer["refresh_token"]).status_code == 400
    assert mcp(client, newer["access_token"], _ping()).status_code == 401


def test_the_token_a_sibling_race_retired_ends_the_grant(client, h):
    """Someone holding the other of the two live tokens once the first has been
    used (a thief who raced the client, or a client that kept the other answer
    after all) ends the grant."""
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    rotated = refresh(client, client_id, first).json()["refresh_token"]
    sibling = refresh(client, client_id, first).json()["refresh_token"]
    onward = refresh(client, client_id, sibling).json()
    reuse = refresh(client, client_id, rotated)
    assert reuse.json()["error"] == "invalid_grant"
    [grant] = h.store.grants.values()
    assert grant.ended_reason == "refresh_reuse"
    assert mcp(client, onward["access_token"], _ping()).status_code == 401


def test_a_grant_that_retried_too_often_ends_at_the_next_retry(client, h, monkeypatch):
    """Each raced retry leaves a retired token the grant must remember; past
    MAX_RETIRED_REFRESH_TOKENS a retry ends the grant instead of growing it."""
    from unittest.mock import AsyncMock

    # Not the per-grant refresh limit under test: 48 refreshes in a row.
    monkeypatch.setattr(mcp_oauth_service, "validate_mcp_refresh_allowed", AsyncMock())
    tokens = connect(client)
    client_id, token = tokens["_client_id"], tokens["refresh_token"]
    [grant] = h.store.grants.values()
    for _ in range(mcp_oauth_service.MAX_RETIRED_REFRESH_TOKENS):
        refresh(client, client_id, token)  # rotation
        sibling = refresh(client, client_id, token).json()["refresh_token"]
        token = refresh(client, client_id, sibling).json()["refresh_token"]
    assert grant.ended_at is None
    assert (
        len(grant.retired_refresh_hashes)
        == mcp_oauth_service.MAX_RETIRED_REFRESH_TOKENS
    )
    previous = token
    refresh(client, client_id, previous)
    over = refresh(client, client_id, previous)
    assert over.json()["error"] == "invalid_grant"
    assert grant.ended_reason == "refresh_retry_limit"


def test_a_grace_of_zero_makes_any_reuse_end_the_grant(client, h, monkeypatch):
    monkeypatch.setattr(settings, "mcp_refresh_reuse_grace_seconds", 0)
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    refresh(client, client_id, first)
    assert refresh(client, client_id, first).json()["error"] == "invalid_grant"
    assert next(iter(h.store.grants.values())).ended_reason == "refresh_reuse"


def test_another_client_retrying_is_refused_and_ends_nothing(client, h):
    from tests.mcp_harness import register

    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    refresh(client, client_id, first)
    other = register(client)
    assert refresh(client, other, first).json()["error"] == "invalid_grant"
    assert next(iter(h.store.grants.values())).ended_at is None


def test_a_retry_on_an_ended_grant_is_refused(client, h):
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    refresh(client, client_id, first)
    client.post("/oauth/revoke", data={"token": tokens["access_token"]})
    assert refresh(client, client_id, first).json()["error"] == "invalid_grant"


def test_revoking_with_a_retired_token_ends_the_grant(client, h):
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    retired = refresh(client, client_id, first).json()["refresh_token"]
    sibling = refresh(client, client_id, first).json()["refresh_token"]
    refresh(client, client_id, sibling)
    client.post("/oauth/revoke", data={"token": retired})
    assert next(iter(h.store.grants.values())).ended_reason == "revoked"


# --- signing key rotation -------------------------------------------------------


def _pem(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _secret() -> bytes:
    return secrets.token_bytes(64)


def _hs512(secret: bytes) -> str:
    """The setting's form (ADR D26): "hs512:" + base64url, no padding."""
    return "hs512:" + base64.urlsafe_b64encode(secret).rstrip(b"=").decode("ascii")


def _oct_rfc7638(secret: bytes) -> str:
    """The thumbprint computed by hand from RFC 7638's layout for an oct key."""
    k = base64.urlsafe_b64encode(secret).rstrip(b"=").decode()
    digest = hashlib.sha256(f'{{"k":"{k}","kty":"oct"}}'.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _header(token: str) -> dict:
    return jwt.get_unverified_header(token)


def test_every_token_names_its_key_by_rfc7638_thumbprint(client, h):
    tokens = connect(client)
    ours = load_hs512_secret(settings.mcp_signing_key)
    assert _header(tokens["access_token"])["kid"] == _oct_rfc7638(ours) == key_id()


def test_a_rotated_key_keeps_old_tokens_while_previous_is_set(client, h, monkeypatch):
    old = settings.mcp_signing_key
    tokens = connect(client)
    old_token = tokens["access_token"]

    monkeypatch.setattr(settings, "mcp_signing_key", _hs512(_secret()))
    monkeypatch.setattr(settings, "mcp_signing_key_previous", old)
    assert mcp(client, old_token, _ping()).status_code == 200
    fresh = refresh(client, tokens["_client_id"], tokens["refresh_token"]).json()
    assert _header(fresh["access_token"])["kid"] == key_id()
    assert _header(fresh["access_token"])["kid"] != _header(old_token)["kid"]
    assert mcp(client, fresh["access_token"], _ping()).status_code == 200

    # PREVIOUS removed: the old key's tokens stop; the new key's go on.
    monkeypatch.setattr(settings, "mcp_signing_key_previous", "")
    assert decode_access_token(old_token) is None
    assert mcp(client, old_token, _ping()).status_code == 401
    assert mcp(client, fresh["access_token"], _ping()).status_code == 200


def _resign(token: str, key: bytes, header: dict) -> str:
    payload = jwt.decode(token, options={"verify_signature": False})
    return jwt.encode(payload, key, algorithm="HS512", headers=header)


def test_an_unknown_missing_or_mismatched_kid_is_refused(client, h, monkeypatch):
    tokens = connect(client)
    ours = load_hs512_secret(settings.mcp_signing_key)
    previous = _secret()
    monkeypatch.setattr(settings, "mcp_signing_key_previous", _hs512(previous))
    stranger = _secret()
    token = tokens["access_token"]
    for bad in (
        _resign(token, ours, {"typ": "at+jwt", "kid": "not-a-key-we-hold"}),
        _resign(token, ours, {"typ": "at+jwt"}),
        # Signed by one key, naming the other.
        _resign(token, ours, {"typ": "at+jwt", "kid": _oct_rfc7638(previous)}),
        _resign(token, previous, {"typ": "at+jwt", "kid": key_id()}),
        # A stranger's key naming itself, and naming ours.
        _resign(token, stranger, {"typ": "at+jwt", "kid": _oct_rfc7638(stranger)}),
        _resign(token, stranger, {"typ": "at+jwt", "kid": key_id()}),
    ):
        assert decode_access_token(bad) is None
        assert mcp(client, bad, _ping()).status_code == 401
    # The previous key signing under its own kid verifies (rotation in flight).
    good_old = _resign(
        token, previous, {"typ": "at+jwt", "kid": _oct_rfc7638(previous)}
    )
    assert decode_access_token(good_old) is not None


def test_settings_check_the_previous_key_when_on():
    good = _hs512(_secret())
    with pytest.raises(ValueError, match="MCP_SIGNING_KEY_PREVIOUS"):
        Settings(
            mcp_enabled=True, mcp_signing_key=good, mcp_signing_key_previous="junk"
        )
    p384 = _pem(ec.generate_private_key(ec.SECP384R1()))
    with pytest.raises(ValueError, match="MCP_SIGNING_KEY_PREVIOUS"):
        Settings(mcp_enabled=True, mcp_signing_key=good, mcp_signing_key_previous=p384)
    with pytest.raises(ValueError, match="MCP_SIGNING_KEY_PREVIOUS"):
        Settings(
            mcp_enabled=True,
            mcp_signing_key=good,
            mcp_signing_key_previous=_hs512(secrets.token_bytes(32)),
        )
    for previous in (
        good,
        _hs512(_secret()),
        _pem(ec.generate_private_key(ec.SECP256R1())),
    ):
        assert Settings(
            mcp_enabled=True, mcp_signing_key=good, mcp_signing_key_previous=previous
        ).mcp_enabled


def test_the_previous_key_never_shows_in_the_settings_repr(monkeypatch):
    pem = _pem(ec.generate_private_key(ec.SECP256R1()))
    loaded = Settings(
        mcp_enabled=True,
        mcp_signing_key=settings.mcp_signing_key,
        mcp_signing_key_previous=pem,
    )
    assert pem.strip().splitlines()[1] not in repr(loaded)
