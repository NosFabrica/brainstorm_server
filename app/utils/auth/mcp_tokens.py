"""MCP access tokens: HS512 JWTs per RFC 9068 (ADR public-mcp/0001 D4, D26).

Session tokens are HS256 under `AUTH_SECRET_KEY` and carry no `typ`, `iss` or
`aud`. These are HS512 under their own secret (`MCP_SIGNING_KEY`), carry
`typ: at+jwt` and a `kid`, and are checked here for that `typ`, the algorithm
the `kid` pins, `iss` and `aud`. Neither verifier accepts the other's token:
`decrypt_jwt_token` pins HS256 under its key and refuses an `at+jwt`, and
`decode_access_token` takes only a `kid` it holds, with that key's algorithm,
and demands the `typ`. Different key, different algorithm, the `typ`: D4's
reason for a key of its own holds by construction.

Each token's header names its key (`kid`, the RFC 7638 thumbprint). The signing
key and, while it is set, `MCP_SIGNING_KEY_PREVIOUS` verify; a `kid` naming
neither is refused, so rotating the key with the old one moved to PREVIOUS
breaks no token in flight. Until the rotation, MCP_SIGNING_KEY may still be the
legacy P-256 PEM, which signs ES256 as before (deprecated); after it, that PEM
in PREVIOUS checks the ES256 tokens still in flight and never signs.

This module only signs and checks the token; whether its grant is still live is
`services/mcp_oauth_service.verify_mcp_access_token`'s question.
"""

import secrets
import time
from dataclasses import dataclass
from datetime import timedelta

import jwt

from app.core.config import settings
from app.core.loggr import loggr
from app.utils.auth.mcp_keys import (
    ES256,
    HS512,
    LEGACY_SIGNING_KEY_WARNING,
    TokenKey,
    previous_key,
    signing_key,
)
from app.utils.datetimes import utc_now

logger = loggr.get_logger(__name__)

# While MCP_SIGNING_KEY is still the legacy P-256 PEM, minting says so at most
# this often, so a rotation never done stays in the logs, not only at startup.
LEGACY_WARNING_INTERVAL_SECONDS = 3600
_last_legacy_warning = 0.0

ACCESS_TOKEN_TYP = "at+jwt"
ALGORITHM = HS512
SCOPE = "brainstorm"
LEEWAY = timedelta(seconds=30)
_HEX64 = frozenset("0123456789abcdef")


@dataclass(frozen=True)
class AccessTokenClaims:
    pubkey: str
    client_id: str
    grant_id: str
    session_version: int


def _signing() -> TokenKey:
    return signing_key(settings.mcp_signing_key)


def key_id() -> str:
    """The signing key's `kid`: its thumbprint, so a token names the key that
    signed it and a rotation can tell old tokens from new."""
    return _signing().kid


def verification_keys() -> dict[str, TokenKey]:
    """The keys tokens may be signed by, by `kid`: the signing key, and
    MCP_SIGNING_KEY_PREVIOUS while it is set (verify only)."""
    current = _signing()
    keys = {current.kid: current}
    previous = settings.mcp_signing_key_previous
    if previous.strip():
        old = previous_key(previous)
        keys.setdefault(old.kid, old)
    return keys


def mint_access_token(
    *, pubkey: str, client_id: str, grant_id: str, session_version: int
) -> tuple[str, int]:
    """A signed access token and its lifetime in seconds."""
    lifetime = settings.mcp_access_token_minutes * 60
    signer = _signing()
    if signer.algorithm == ES256:
        _warn_legacy_signing()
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
        key=signer.sign_key,
        algorithm=signer.algorithm,
        headers={"typ": ACCESS_TOKEN_TYP, "kid": signer.kid},
    )
    return token, lifetime


def _warn_legacy_signing() -> None:
    """The startup warning again, at most once an hour while tokens are still
    signed with the legacy P-256 key (ADR public-mcp/0001 D26)."""
    global _last_legacy_warning
    now = time.monotonic()
    if now - _last_legacy_warning >= LEGACY_WARNING_INTERVAL_SECONDS:
        _last_legacy_warning = now
        logger.warning(LEGACY_SIGNING_KEY_WARNING)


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
    # before any signature is checked. The key pins the one algorithm it takes,
    # so no token can pick its own (`none`, or HS512 over a public key).
    key = verification_keys().get(kid) if isinstance(kid, str) else None
    if key is None:
        return None
    try:
        claims = jwt.decode(
            token,
            key.verify_key,
            algorithms=[key.algorithm],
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
