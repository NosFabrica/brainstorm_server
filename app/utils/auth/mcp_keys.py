"""The MCP's token keys and public URL, checked (ADR public-mcp/0001 D4, D26).

Pure: no settings import, so `app.core.config`'s validator can call it while
`settings` is still being built.

Access tokens are HS512 under a dedicated secret (D26): `MCP_SIGNING_KEY` is
`hs512:` + base64url (no padding) of at least 64 random bytes. This server is
the tokens' only issuer and only verifier, so nothing needs a public key.
Deprecated, for the deploy that precedes the rotation: `MCP_SIGNING_KEY` may
still be the legacy P-256 PEM, which then signs ES256 exactly as before D26
(the app logs a warning at startup). `MCP_SIGNING_KEY_PREVIOUS` (verify only)
is a previous `hs512:` secret or the legacy PEM, which verifies ES256 tokens
minted before the rotation (at most MCP_ACCESS_TOKEN_MINUTES old) and never
signs.

A key's `kid` is its RFC 7638 thumbprint: of the `oct` JWK for a secret, of the
EC public JWK for the legacy PEM. No error ever carries a key's value.
`signing_key` and `previous_key` are cached by the setting's value: every token
check and mint asks for them, and a key's thumbprint (and, for the PEM, its
public half) is the same each time. A test that swaps the setting gets its key.
"""

import base64
import binascii
import functools
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})

HS512_PREFIX = "hs512:"
HS512_MIN_BYTES = 64
HS512 = "HS512"
# Only for tokens minted under the former P-256 key, in MCP_SIGNING_KEY_PREVIOUS.
ES256 = "ES256"
LEGACY_SIGNING_KEY_WARNING = (
    "MCP_SIGNING_KEY is the legacy P-256 key; rotate to an hs512 secret: "
    "kubeseal/seal-brainstorm-mcp-secrets.sh --namespace <ns> --rotate --from-cluster"
)
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True)
class TokenKey:
    """One key tokens are checked with: its `kid`, the one algorithm a token
    naming it may use, and the key material for that algorithm."""

    kid: str
    algorithm: str
    # HS512: the secret. ES256: the legacy public key.
    verify_key: Any
    # What signs: the secret, or the legacy private key; None for a key that
    # only verifies (MCP_SIGNING_KEY_PREVIOUS).
    sign_key: Any = None


def check_public_origin(value: str) -> str:
    """`value` as an origin with no trailing slash: https, or http on a loopback
    host for trying sign-in locally. ValueError naming what is wrong."""
    url = value.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 — raises on a bad port
    except ValueError:
        raise ValueError(f"MCP_PUBLIC_URL is not a URL: {value!r}")
    if not host:
        raise ValueError(f"MCP_PUBLIC_URL is not a URL: {value!r}")
    if parts.scheme != "https" and not (
        parts.scheme == "http" and host in LOOPBACK_HOSTS
    ):
        raise ValueError("MCP_PUBLIC_URL must be https, or http on localhost")
    if parts.path or parts.query or parts.fragment or parts.username:
        raise ValueError("MCP_PUBLIC_URL is an origin, with no path or query")
    return url


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _thumbprint(members: dict[str, str]) -> str:
    """RFC 7638: SHA-256 of the required members, sorted, no whitespace."""
    canonical = json.dumps(members, separators=(",", ":"), sort_keys=True)
    return _b64url(hashlib.sha256(canonical.encode("ascii")).digest())


def _pem_text(value: str) -> bytes:
    return value.strip().replace("\\n", "\n").encode("utf-8")


@functools.lru_cache(maxsize=8)
def load_hs512_secret(value: str, name: str = "MCP_SIGNING_KEY") -> bytes:
    """The secret in `value` (`hs512:<base64url, no padding>`, ≥ 64 bytes);
    ValueError naming `name`, never the value."""
    text = value.strip()
    if not text.startswith(HS512_PREFIX):
        raise ValueError(
            f"{name} must be 'hs512:' followed by the base64url (no padding) of "
            f"{HS512_MIN_BYTES} random bytes"
        )
    body = text[len(HS512_PREFIX) :]
    if not _BASE64URL.fullmatch(body):
        raise ValueError(f"{name} is not base64url without padding after 'hs512:'")
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError):
        raise ValueError(f"{name} is not base64url without padding after 'hs512:'")
    if _b64url(raw) != body:
        raise ValueError(f"{name} is not base64url without padding after 'hs512:'")
    if len(raw) < HS512_MIN_BYTES:
        raise ValueError(
            f"{name} must hold at least {HS512_MIN_BYTES} bytes; this one holds "
            f"{len(raw)}"
        )
    return raw


def hs512_key(secret: bytes, *, signs: bool) -> TokenKey:
    kid = _thumbprint({"k": _b64url(secret), "kty": "oct"})
    return TokenKey(
        kid=kid, algorithm=HS512, verify_key=secret, sign_key=secret if signs else None
    )


@functools.lru_cache(maxsize=4)
def load_legacy_p256_key(
    pem: str, name: str = "MCP_SIGNING_KEY_PREVIOUS"
) -> ec.EllipticCurvePrivateKey:
    """The legacy P-256 private key in `pem`; ValueError naming the setting,
    never the key."""
    try:
        key = serialization.load_pem_private_key(_pem_text(pem), password=None)
    except (ValueError, TypeError):
        raise ValueError(f"{name} is not a PEM private key")
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise ValueError(f"{name} as a PEM must be the legacy EC P-256 key")
    return key


def is_legacy_pem(value: str) -> bool:
    """Whether a key setting holds a PEM (the legacy P-256 form) rather than an
    `hs512:` secret."""
    return "BEGIN" in value and not value.strip().startswith(HS512_PREFIX)


def legacy_es256_key(pem: str, *, signs: bool, name: str) -> TokenKey:
    """The legacy P-256 key as an ES256 key: its public half verifies, its
    private half signs only as MCP_SIGNING_KEY (deprecated); `kid` the RFC 7638
    thumbprint of its EC public JWK, as before D26."""
    private = load_legacy_p256_key(pem, name)
    public = private.public_key()
    numbers = public.public_numbers()
    members = {
        "crv": "P-256",
        "kty": "EC",
        "x": _b64url(numbers.x.to_bytes(32, "big")),
        "y": _b64url(numbers.y.to_bytes(32, "big")),
    }
    return TokenKey(
        kid=_thumbprint(members),
        algorithm=ES256,
        verify_key=public,
        sign_key=private if signs else None,
    )


@functools.lru_cache(maxsize=8)
def signing_key(value: str) -> TokenKey:
    """MCP_SIGNING_KEY as the key that signs: an `hs512:` secret (HS512), or,
    deprecated until the rotation, the legacy P-256 PEM (ES256, as before)."""
    if is_legacy_pem(value):
        return legacy_es256_key(value, signs=True, name="MCP_SIGNING_KEY")
    return hs512_key(load_hs512_secret(value), signs=True)


@functools.lru_cache(maxsize=8)
def previous_key(value: str) -> TokenKey:
    """MCP_SIGNING_KEY_PREVIOUS as a verify-only key: a previous hs512 secret,
    or the legacy P-256 PEM (ES256). It never signs."""
    if value.strip().startswith(HS512_PREFIX):
        return hs512_key(
            load_hs512_secret(value, "MCP_SIGNING_KEY_PREVIOUS"), signs=False
        )
    if is_legacy_pem(value):
        return legacy_es256_key(value, signs=False, name="MCP_SIGNING_KEY_PREVIOUS")
    raise ValueError(
        "MCP_SIGNING_KEY_PREVIOUS must be a previous 'hs512:' secret or the legacy "
        "P-256 PEM"
    )
