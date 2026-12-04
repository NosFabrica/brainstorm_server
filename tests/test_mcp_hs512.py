"""HS512 access tokens under a dedicated secret (ADR public-mcp/0001 D26;
story public-mcp/1, handles X*).

`MCP_SIGNING_KEY` is "hs512:" + base64url (no padding) of at least 64 random
bytes; deprecated until the rotation, the legacy P-256 PEM still signs ES256.
`MCP_SIGNING_KEY_PREVIOUS` (verify only) is a previous secret or the legacy
PEM. Each `kid` pins its key's one algorithm; the session verifier and this one
never take each other's tokens.
"""

import base64
import hashlib
import hmac
import json
import secrets
from datetime import timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import Settings, settings
from app.utils.auth.auth_util import create_jwt_token, decrypt_jwt_token
from app.utils.auth.mcp_keys import (
    LEGACY_SIGNING_KEY_WARNING,
    is_legacy_pem,
    legacy_es256_key,
    load_hs512_secret,
    previous_key,
    signing_key,
)
from app.utils.auth.mcp_tokens import (
    decode_access_token,
    key_id,
    mint_access_token,
    verification_keys,
)
from tests.mcp_harness import connect, install, mcp, refresh

ME = "a1" * 32


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _hs512(raw: bytes | None = None) -> str:
    return "hs512:" + _b64url(raw if raw is not None else secrets.token_bytes(64))


def _pem(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _p256() -> tuple[ec.EllipticCurvePrivateKey, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    return key, _pem(key)


def _mint() -> str:
    return mint_access_token(pubkey=ME, client_id="c", grant_id="g", session_version=0)[
        0
    ]


def _ping():
    return {"jsonrpc": "2.0", "id": 1, "method": "ping"}


@pytest.fixture
def h(client, monkeypatch):
    return install(monkeypatch)


# --- the setting's form ---------------------------------------------------------------


def test_the_secret_is_hs512_colon_base64url_of_64_bytes():
    raw = secrets.token_bytes(64)
    value = _hs512(raw)
    assert len(value) == len("hs512:") + 86 and "=" not in value
    assert load_hs512_secret(value) == raw
    assert load_hs512_secret(_hs512(secrets.token_bytes(96))) is not None


@pytest.mark.parametrize(
    "value, says",
    [
        ("HS512:" + _b64url(b"x" * 64), "hs512:"),
        ("hs256:" + _b64url(b"x" * 64), "hs512:"),
        (_b64url(b"x" * 64), "hs512:"),
        ("hs512:" + _b64url(b"x" * 63), "at least 64 bytes"),
        (
            "hs512:" + base64.urlsafe_b64encode(b"x" * 64).decode(),
            "base64url",
        ),  # padded
        ("hs512:" + base64.b64encode(b"\xff" * 64).decode().rstrip("="), "base64url"),
        ("hs512:" + _b64url(b"x" * 64)[:-1] + "!", "base64url"),
        ("hs512:", "base64url"),
    ],
)
def test_anything_else_is_refused_naming_the_setting_never_the_value(value, says):
    with pytest.raises(ValueError) as refused:
        load_hs512_secret(value)
    message = str(refused.value)
    assert "MCP_SIGNING_KEY" in message and says in message
    body = value.removeprefix("hs512:").removeprefix("HS512:").removeprefix("hs256:")
    assert not body or body[:12] not in message


def test_settings_refuse_a_bad_key_at_startup_without_quoting_it():
    bad = "hs512:" + _b64url(b"s3cret-material" * 4)[:40]
    with pytest.raises(ValueError) as refused:
        Settings(mcp_enabled=True, mcp_signing_key=bad)
    assert "MCP_SIGNING_KEY" in str(refused.value)
    assert bad[6:20] not in str(refused.value)


def test_a_pem_on_another_curve_is_refused_as_either_key():
    p384 = _pem(ec.generate_private_key(ec.SECP384R1()))
    with pytest.raises(ValueError, match="MCP_SIGNING_KEY as a PEM must be the legacy"):
        signing_key(p384)
    with pytest.raises(ValueError, match="MCP_SIGNING_KEY_PREVIOUS"):
        previous_key(p384)


def test_the_mcp_secret_is_never_the_session_secret():
    same = _hs512(settings.auth_secret_key.encode("utf-8").ljust(64, b"x"))
    # Only an exact match is refused (and a 64-byte one is what could collide).
    raw = load_hs512_secret(same)
    assert raw != settings.auth_secret_key.encode()
    with pytest.raises(ValueError, match="AUTH_SECRET_KEY"):
        Settings(
            mcp_enabled=True,
            mcp_signing_key=_hs512(raw),
            auth_secret_key=raw.decode("latin-1"),
        )


def test_the_legacy_warning_is_the_runbooks_command():
    assert LEGACY_SIGNING_KEY_WARNING == (
        "MCP_SIGNING_KEY is the legacy P-256 key; rotate to an hs512 secret: "
        "kubeseal/seal-brainstorm-mcp-secrets.sh --namespace <ns> --rotate --from-cluster"
    )
    assert is_legacy_pem(_p256()[1]) and not is_legacy_pem(_hs512())


# --- kid and algorithm ------------------------------------------------------------------


def test_the_kid_is_the_rfc7638_thumbprint_of_the_oct_jwk():
    raw = secrets.token_bytes(64)
    canonical = f'{{"k":"{_b64url(raw)}","kty":"oct"}}'
    expected = _b64url(hashlib.sha256(canonical.encode()).digest())
    assert signing_key(_hs512(raw)).kid == expected
    assert previous_key(_hs512(raw)).kid == expected


def test_the_legacy_kid_is_the_ec_thumbprint_it_always_had():
    key, pem = _p256()
    jwk = jwt.algorithms.ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
    canonical = '{{"crv":"P-256","kty":"EC","x":"{x}","y":"{y}"}}'.format(**jwk)
    assert legacy_es256_key(pem, signs=False, name="x").kid == _b64url(
        hashlib.sha256(canonical.encode()).digest()
    )


def test_tokens_are_hs512_with_typ_and_kid():
    header = jwt.get_unverified_header(_mint())
    assert header == {"alg": "HS512", "typ": "at+jwt", "kid": key_id()}
    assert decode_access_token(_mint()) is not None


def test_a_token_whose_algorithm_is_not_its_kids_is_refused(monkeypatch):
    legacy, pem = _p256()
    monkeypatch.setattr(settings, "mcp_signing_key_previous", pem)
    legacy_kid = previous_key(pem).kid
    payload = jwt.decode(_mint(), options={"verify_signature": False})
    secret = load_hs512_secret(settings.mcp_signing_key)
    public_pem = legacy.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    forged = [
        # ES256 under the hs512 key's kid.
        jwt.encode(payload, legacy, "ES256", {"typ": "at+jwt", "kid": key_id()}),
        # HS512 under the legacy kid, keyed with its public key (alg confusion).
        _hmac(payload, public_pem, legacy_kid),
        # HS256 under our kid, with our secret.
        jwt.encode(payload, secret, "HS256", {"typ": "at+jwt", "kid": key_id()}),
        # alg none.
        jwt.encode(payload, None, "none", {"typ": "at+jwt", "kid": key_id()}),
    ]
    for token in forged:
        assert decode_access_token(token) is None


def _hmac(payload: dict, key: bytes, kid: str) -> str:
    """HS512 by hand: PyJWT refuses an HMAC key that looks like a PEM."""

    header = {"alg": "HS512", "typ": "at+jwt", "kid": kid}
    seg = [
        _b64url(json.dumps(header, separators=(",", ":")).encode()),
        _b64url(json.dumps(payload, separators=(",", ":")).encode()),
    ]
    signing_input = ".".join(seg).encode()
    sig = hmac.new(key, signing_input, hashlib.sha512).digest()
    return ".".join([*seg, _b64url(sig)])


# --- session separation (D4) ---------------------------------------------------------


def test_an_mcp_token_is_never_a_session():
    assert decrypt_jwt_token(_mint()) is None


def test_a_session_token_is_never_an_mcp_token():
    session = create_jwt_token(ME, timedelta(hours=1))
    assert decode_access_token(session) is None


# The session secret is shorter than HS512 wants: the point is that it is refused.
@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
@pytest.mark.parametrize("alg", ["HS256", "HS512"])
def test_an_at_jwt_under_the_session_secret_is_neither(alg):
    payload = jwt.decode(_mint(), options={"verify_signature": False})
    token = jwt.encode(
        payload,
        settings.auth_secret_key,
        alg,
        {"typ": "at+jwt", "kid": key_id()},
    )
    assert decode_access_token(token) is None
    assert decrypt_jwt_token(token) is None


# --- the migration: PEM current → rotate → drop previous ---------------------------


def test_the_migration_from_the_p256_key_signs_no_one_out(client, h, monkeypatch):
    # 1. The new image, the Secret unchanged: the legacy PEM still signs ES256.
    legacy, pem = _p256()
    monkeypatch.setattr(settings, "mcp_signing_key", pem)
    monkeypatch.setattr(settings, "mcp_signing_key_previous", "")
    tokens = connect(client)
    before = tokens["access_token"]
    assert jwt.get_unverified_header(before)["alg"] == "ES256"
    assert mcp(client, before, _ping()).status_code == 200

    # 2. Sealed --rotate and restarted: hs512 signs, the PEM only verifies.
    monkeypatch.setattr(settings, "mcp_signing_key", _hs512())
    monkeypatch.setattr(settings, "mcp_signing_key_previous", pem)
    assert mcp(client, before, _ping()).status_code == 200
    rotated = refresh(client, tokens["_client_id"], tokens["refresh_token"]).json()
    after = rotated["access_token"]
    assert jwt.get_unverified_header(after)["alg"] == "HS512"
    assert mcp(client, after, _ping()).status_code == 200
    # The PEM in PREVIOUS never signs.
    assert all(jwt.get_unverified_header(_mint())["alg"] == "HS512" for _ in range(3))
    assert verification_keys()[previous_key(pem).kid].sign_key is None

    # 3. An hour later, --drop-previous: only HS512 tokens.
    monkeypatch.setattr(settings, "mcp_signing_key_previous", "")
    assert mcp(client, before, _ping()).status_code == 401
    assert mcp(client, after, _ping()).status_code == 200


def test_a_rotation_from_one_hs512_secret_to_the_next(client, h, monkeypatch):
    old = settings.mcp_signing_key
    tokens = connect(client)
    monkeypatch.setattr(settings, "mcp_signing_key", _hs512())
    monkeypatch.setattr(settings, "mcp_signing_key_previous", old)
    assert mcp(client, tokens["access_token"], _ping()).status_code == 200
    monkeypatch.setattr(settings, "mcp_signing_key_previous", "")
    assert mcp(client, tokens["access_token"], _ping()).status_code == 401


def test_the_previous_key_is_never_the_session_secret_either():
    # MCP_SIGNING_KEY_PREVIOUS verifies tokens: a session secret there would let
    # whoever holds AUTH_SECRET_KEY mint them (D4's rejected option B).
    raw = settings.auth_secret_key.encode("utf-8").ljust(64, b"x")
    with pytest.raises(
        ValueError, match="MCP_SIGNING_KEY_PREVIOUS must not be AUTH_SECRET_KEY"
    ):
        Settings(
            mcp_enabled=True,
            mcp_signing_key=_hs512(),
            mcp_signing_key_previous=_hs512(raw),
            auth_secret_key=raw.decode("latin-1"),
        )
    # A previous key of its own is fine.
    Settings(
        mcp_enabled=True, mcp_signing_key=_hs512(), mcp_signing_key_previous=_hs512()
    )


def test_a_key_is_built_once_per_setting_value():
    # Every token check and mint asks for the keys; their thumbprints (and the
    # legacy PEM's public half) are worked out once per value, not per request.
    secret, pem = _hs512(), _p256()[1]
    assert signing_key(secret) is signing_key(secret)
    assert previous_key(pem) is previous_key(pem)
    assert signing_key(_hs512()).kid != signing_key(secret).kid


def test_signing_with_the_legacy_key_warns_again_at_most_hourly(monkeypatch, caplog):
    import app.utils.auth.mcp_tokens as tokens

    monkeypatch.setattr(settings, "mcp_signing_key", _p256()[1])
    monkeypatch.setattr(settings, "mcp_signing_key_previous", "")
    clock = [10_000.0]
    monkeypatch.setattr(tokens.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(tokens, "_last_legacy_warning", 0.0)
    warned = lambda: sum(
        LEGACY_SIGNING_KEY_WARNING in r.getMessage() for r in caplog.records
    )  # noqa: E731
    with caplog.at_level("WARNING"):
        _mint()
        _mint()
        assert warned() == 1
        clock[0] += tokens.LEGACY_WARNING_INTERVAL_SECONDS - 1
        _mint()
        assert warned() == 1
        clock[0] += 1
        _mint()
        assert warned() == 2
    # An hs512 key never warns.
    monkeypatch.setattr(settings, "mcp_signing_key", _hs512())
    caplog.clear()
    clock[0] += 10 * tokens.LEGACY_WARNING_INTERVAL_SECONDS
    with caplog.at_level("WARNING"):
        _mint()
    assert warned() == 0
