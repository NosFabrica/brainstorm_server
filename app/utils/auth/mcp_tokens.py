"""MCP access tokens: ES256 JWTs per RFC 9068 (ADR public-mcp/0001 D4).

Session tokens are HS256 with `AUTH_SECRET_KEY` and carry no `typ`, `iss` or
`aud`. These are signed with a separate P-256 key, carry `typ: at+jwt`, and are
checked here for that `typ`, the algorithm, `iss` and `aud`. Neither verifier
accepts the other's token: `decrypt_jwt_token` pins HS256 and refuses an
`at+jwt`, and `decode_access_token` pins ES256 and demands the `typ`.

Each token's header names its key (`kid`, the RFC 7638 thumbprint). The signing
key and, while it is set, `MCP_SIGNING_KEY_PREVIOUS` verify; a `kid` naming
neither is refused, so rotating the key with the old one moved to PREVIOUS
breaks no token in flight.

This module only signs and checks the token; whether its grant is still live is
`services/mcp_oauth_service.verify_mcp_access_token`'s question.
"""

import base64
import functools
import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import timedelta

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

from app.core.config import settings
from app.utils.auth.mcp_keys import load_signing_key
from app.utils.datetimes import utc_now

ACCESS_TOKEN_TYP = "at+jwt"
ALGORITHM = "ES256"
SCOPE = "brainstorm"
LEEWAY = timedelta(seconds=30)
_HEX64 = frozenset("0123456789abcdef")


@dataclass(frozen=True)
class AccessTokenClaims:
    pubkey: str
    client_id: str
    grant_id: str
    session_version: int


def _key():
    return load_signing_key(settings.mcp_signing_key)


@functools.lru_cache(maxsize=8)
def _thumbprint(pem: str) -> str:
    """RFC 7638 thumbprint of the public half of the key in `pem`."""
    jwk = json.loads(ECAlgorithm.to_jwk(load_signing_key(pem).public_key()))
    canonical = json.dumps(
        {k: jwk[k] for k in ("crv", "kty", "x", "y")},
        separators=(",", ":"),
        sort_keys=True,
    )
    digest = hashlib.sha256(canonical.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def key_id() -> str:
    """The signing key's `kid`: its thumbprint, so a token names the key that
    signed it and a rotation can tell old tokens from new."""
    return _thumbprint(settings.mcp_signing_key)


def verification_keys() -> dict[str, ec.EllipticCurvePublicKey]:
    """The public keys tokens may be signed by, by `kid`: the signing key, and
    MCP_SIGNING_KEY_PREVIOUS while it is set (verify only)."""
    keys = {key_id(): _key().public_key()}
    previous = settings.mcp_signing_key_previous
    if previous.strip():
        keys.setdefault(_thumbprint(previous), load_signing_key(previous).public_key())
    return keys


def mint_access_token(
    *, pubkey: str, client_id: str, grant_id: str, session_version: int
) -> tuple[str, int]:
    """A signed access token and its lifetime in seconds."""
    lifetime = settings.mcp_access_token_minutes * 60
    issued_at = utc_now().replace(microsecond=0)
    token = jwt.encode(
        payload={
            "iss": settings.mcp_public_url,
            "aud": settings.mcp_public_url,
            "sub": pubkey,
            "client_id": client_id,
            "grant_id": grant_id,
            "session_version": session_version,
            "scope": SCOPE,
            "iat": issued_at,
            "exp": issued_at + timedelta(seconds=lifetime),
            "jti": secrets.token_urlsafe(16),
        },
        key=_key(),
        algorithm=ALGORITHM,
        headers={"typ": ACCESS_TOKEN_TYP, "kid": key_id()},
    )
    return token, lifetime


def is_access_token_shaped(token: str) -> bool:
    """Whether `token`'s header says it is one of these (unverified): for the
    session verifier to refuse one outright."""
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        return False
    return str(header.get("typ", "")).lower() in (
        ACCESS_TOKEN_TYP,
        "application/at+jwt",
    )


def decode_access_token(token: str) -> AccessTokenClaims | None:
    """The claims of a valid, unexpired access token for this MCP; None for
    anything else, a session token included."""
    if not settings.mcp_signing_key or not is_access_token_shaped(token):
        return None
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.PyJWTError:
        return None
    # A token names its key; one naming none, or a key we don't hold, is refused
    # before any signature is checked.
    key = verification_keys().get(kid) if isinstance(kid, str) else None
    if key is None:
        return None
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            audience=settings.mcp_public_url,
            issuer=settings.mcp_public_url,
            options={
                "require": [
                    "exp",
                    "iat",
                    "sub",
                    "iss",
                    "aud",
                    "client_id",
                    "grant_id",
                    "session_version",
                ]
            },
            leeway=LEEWAY,
        )
    except jwt.PyJWTError:
        return None
    sub, client_id, grant_id = (
        claims["sub"],
        claims["client_id"],
        claims["grant_id"],
    )
    version = claims["session_version"]
    if (
        not isinstance(sub, str)
        or len(sub) != 64
        or not set(sub) <= _HEX64
        or not isinstance(client_id, str)
        or not isinstance(grant_id, str)
        or not isinstance(version, int)
        or isinstance(version, bool)
    ):
        return None
    return AccessTokenClaims(
        pubkey=sub, client_id=client_id, grant_id=grant_id, session_version=version
    )
