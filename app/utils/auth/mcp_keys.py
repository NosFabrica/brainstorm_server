"""The MCP's signing key and public URL, checked (ADR public-mcp/0001 D4).

Pure: no settings import, so `app.core.config`'s validator can call it while
`settings` is still being built.
"""

import functools
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})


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


@functools.lru_cache(maxsize=4)
def load_signing_key(pem: str) -> ec.EllipticCurvePrivateKey:
    """The P-256 private key in `pem`; ValueError (never naming the key) if it
    isn't one. Cached by value, so a test that swaps the setting gets its key."""
    text = pem.strip().replace("\\n", "\n").encode("utf-8")
    try:
        key = serialization.load_pem_private_key(text, password=None)
    except (ValueError, TypeError):
        raise ValueError("MCP_SIGNING_KEY is not a PEM private key")
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise ValueError("MCP_SIGNING_KEY must be an EC P-256 (prime256v1) key")
    return key
