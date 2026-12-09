"""The SoundAI trial's HTTP client: one shared keep-alive client, built on first
use (the shape of `app/core/search_relay.py`). Not closed in the lifespan, so
removing the trial touches nothing outside this package; the process exiting
closes its sockets."""

from __future__ import annotations

import httpx

from app.core.config import settings

CONNECT_SECONDS = 10.0
# Between bytes, not in all: a 175k-token prompt can take minutes before its
# first byte, and a long answer can pause between chunks.
READ_SECONDS = 600.0

_client: httpx.AsyncClient | None = None


def get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(READ_SECONDS, connect=CONNECT_SECONDS)
        )
    return _client


def url(path: str) -> str:
    """`path` under SoundAI's /v1 root."""
    return settings.soundai_base_url.rstrip("/") + path


def auth_headers() -> dict[str, str]:
    """The deployment's own key: never the caller's, never logged."""
    return {"Authorization": f"Bearer {settings.soundai_observer_key.strip()}"}
