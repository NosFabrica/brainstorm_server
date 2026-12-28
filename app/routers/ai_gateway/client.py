"""The AI gateway's HTTP client to SoundAI: one shared keep-alive client, built on first
use (the shape of `app/core/search_relay.py`). Not closed in the lifespan, so
the gateway touches nothing outside its package; the process exiting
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


def url(path: str, *, chat: bool = False) -> str:
    """`path` under SoundAI's /v1 root: the chat key's own, where it has one."""
    base = settings.soundai_base_url
    if chat:
        base = settings.soundai_chat_base_url.strip() or base
    return base.rstrip("/") + path


def auth_headers(*, chat: bool = False) -> dict[str, str]:
    """The deployment's own key, the Observer's or the chat's: never the
    caller's, never logged."""
    key = settings.soundai_chat_key if chat else settings.soundai_observer_key
    return {"Authorization": f"Bearer {key.strip()}"}
