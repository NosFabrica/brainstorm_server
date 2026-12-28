"""Shared fixtures + settings bootstrap for the test suites.

Two suites share this tree:

- The fast, mocked suite (``tests/test_*.py``, ``tests/integration/``) drives the
  full FastAPI app (``app.api:app``) through ``TestClient`` *without* entering it
  as a context manager, so the lifespan (Neo4j check + background consumers)
  never runs and no real services are needed. Auth is satisfied by overriding
  ``verify_token``; Neo4j/Redis side-effects are mocked per-test. Fixtures:
  ``caller``, ``client``, ``mock_rate_limit``, ``mock_kind3_write``.

- The Open Ranking E2E suite (``tests/open_ranking/``) boots a *minimal* app that
  mounts only the Open Ranking router; its ``app``/``client``/``auth_headers``
  fixtures live in ``tests/open_ranking/conftest.py``. It reuses the NWT helpers
  (``make_nwt``) defined here.

Settings env is populated here, BEFORE any ``app.*`` import, because
``app.core.config.settings`` is constructed at import time.
"""

import ipaddress
import json
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

# Make ``Settings()`` constructible before importing the app. We first load the
# real ``.env`` (so integration tests reach the actual local stack), then fill
# any *still-missing* required settings with dummies so the fast suite — which
# is driven without the app lifespan and mocks every Neo4j/Redis call — imports
# regardless of ``.env`` drift. ``setdefault`` means a value already in the
# environment or in ``.env`` always wins over the dummy.
_ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
if os.path.exists(_ENV_FILE):
    with open(_ENV_FILE, encoding="utf-8") as _fh:
        for _line in _fh:
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

_DUMMY_ENV = {
    "DB_URL": "postgresql+asyncpg://u:p@localhost:5432/test",
    "DEPLOY_ENVIRONMENT": "TEST",
    "AUTH_ALGORITHM": "HS256",
    "AUTH_SECRET_KEY": "test-secret-at-least-32-bytes-long",
    "AUTH_ACCESS_TOKEN_EXPIRE_MINUTES": "60",
    "SQL_ADMIN_USERNAME": "admin",
    "SQL_ADMIN_PASSWORD": "admin",
    "SQL_ADMIN_SECRET_KEY": "admin-secret",
    "NEO4J_DB_URL": "bolt://localhost:7687",
    "NEO4J_DB_USERNAME": "neo4j",
    "NEO4J_DB_PASSWORD": "neo4j",
    "REDIS_HOST": "localhost",
    "REDIS_PORT": "6379",
    "NOSTR_TRANSFER_FROM_RELAY": "ws://localhost:7777",
    "NOSTR_TRANSFER_TO_RELAY": "ws://localhost:7777",
    "NOSTR_UPLOAD_TA_EVENTS_RELAY": "ws://localhost:7777",
    "NOSTR_UPLOAD_TA_EVENTS_RELAY_PUBLIC_URL": "ws://localhost:7777",
    "CUTOFF_OF_VALID_GRAPERANK_SCORES": "0.05",
    "PERFORM_NOSTR_FULL_SYNC": "false",
    "FRONTEND_URL": "http://localhost:3000",
    # Payments on, so the webhook receiver is mounted for the fast suite. The
    # "absent when unconfigured" case is asserted against a bare router instead,
    # since app routes are fixed at import time.
    "FLASH_ENABLED": "true",
    "FLASH_API_KEY": "sk_live_test",
    "FLASH_WEBHOOK_SECRET": "whsec_test_secret",
    "PUBLIC_BASE_URL": "http://localhost:8080",
    # Default observer perspective for the Open Ranking endpoints (their global
    # algorithms resolve the observer to this pubkey).
    "PERIODIC_GRAPERANK_PUBKEY": (
        "be7bf5de068c1d842ed34a7c270507ec940f5ea51671cfd062a95e9d09420d0a"
    ),
}


def _test_mcp_signing_key() -> str:
    """A fresh MCP signing secret in the deployed form (ADR public-mcp/0001 D26):
    "hs512:" + base64url, no padding, of 64 random bytes."""
    import base64
    import secrets

    raw = secrets.token_bytes(64)
    return "hs512:" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# The MCP on, so /mcp, /oauth/* and /.well-known/oauth-* are mounted for the fast
# suite (as FLASH_ENABLED above); a fresh key per run, never one from a file.
_DUMMY_ENV["MCP_ENABLED"] = "true"
_DUMMY_ENV["MCP_PUBLIC_URL"] = "https://mcp.test.example"
_DUMMY_ENV["MCP_SIGNING_KEY"] = _test_mcp_signing_key()

for _key, _value in _DUMMY_ENV.items():
    os.environ.setdefault(_key, _value)

# Several settings default to real hosts (search relay, public relays), so a
# test that forgets a mock would write to them: only this machine is reachable.
_real_connect = socket.socket.connect


def _is_local(address: object) -> bool:
    if not isinstance(address, tuple):
        return True
    host = str(address[0]).split("%")[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost"
    return ip.is_loopback or ip.is_private


def _local_only_connect(self, address):
    if not _is_local(address):
        raise RuntimeError(f"a test tried to reach {address[0]}:{address[1]}")
    return _real_connect(self, address)


socket.socket.connect = _local_only_connect  # type: ignore[method-assign]

# Ensure the project root is importable when pytest is invoked from elsewhere.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from fastapi import Request
from fastapi.testclient import TestClient
from nostr_sdk import EventBuilder, Keys, Kind, Tag

from app.api import app
from app.utils.api_validators import verify_token
from app.utils.auth.auth_models import JWTData
from app.utils.rate_limiting.rate_limiting import rate_limit_graperank_calls_per_ip
from tests.limiter_script import RunsLimiterScript


# ---------------------------------------------------------------------------
# Event-building helpers (importable: `from tests.conftest import ...`)
# ---------------------------------------------------------------------------
def signed_event(
    keys: Keys, kind: int, follow_pubkeys: list[str] | None = None
) -> dict:
    """Build and sign a Nostr event, returned as the plain dict the API accepts."""
    tags = [Tag.parse(["p", pk]) for pk in (follow_pubkeys or [])]
    event = EventBuilder(Kind(kind), "").tags(tags).sign_with_keys(keys)
    return json.loads(event.as_json())


def signed_kind3(keys: Keys, follow_pubkeys: list[str]) -> dict:
    return signed_event(keys, 3, follow_pubkeys)


# ---------------------------------------------------------------------------
# NWT helpers — shared with the Open Ranking suite
# ---------------------------------------------------------------------------
_SENTINEL_OMIT = object()

# Audience the test app expects. Matches the hostname of PUBLIC_BASE_URL set in
# _DUMMY_ENV above (the NWT verifier derives `aud` from that).
TEST_AUD = "localhost"


def make_nwt(
    *,
    keys: Keys | None = None,
    aud: str | list[str] | None = TEST_AUD,
    exp=_SENTINEL_OMIT,
    nbf: int | None = None,
    iat: int | None = None,
    kind: int = 27519,
) -> tuple[str, str]:
    """Build a signed NWT, return (base64url_token, signer_hex_pubkey).

    - `aud` may be a string (single tag), a list (one tag per element), or
      None (no aud tag).
    - `exp` defaults to ~1 hour in the future. Pass `None` to OMIT it.
    """
    import base64

    keys = keys or Keys.generate()
    tags: list[Tag] = []

    if aud is not None:
        aud_list = [aud] if isinstance(aud, str) else aud
        for a in aud_list:
            tags.append(Tag.parse(["aud", a]))

    if exp is _SENTINEL_OMIT:
        exp = int(time.time()) + 3600
    if exp is not None:
        tags.append(Tag.parse(["exp", str(exp)]))
    if nbf is not None:
        tags.append(Tag.parse(["nbf", str(nbf)]))
    if iat is not None:
        tags.append(Tag.parse(["iat", str(iat)]))

    event = EventBuilder(Kind(kind), "").tags(tags).sign_with_keys(keys)
    token = (
        base64.urlsafe_b64encode(event.as_json().encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    return token, keys.public_key().to_hex()


# ---------------------------------------------------------------------------
# Fast-suite fixtures (full app.api:app + mocked side-effects)
# ---------------------------------------------------------------------------
class _Caller:
    """The authenticated caller; holds the keypair whose pubkey the JWT carries."""

    def __init__(self) -> None:
        self.keys = Keys.generate()

    @property
    def pubkey(self) -> str:
        return self.keys.public_key().to_hex()


@pytest.fixture
def caller() -> _Caller:
    return _Caller()


@pytest.fixture
def client(caller: _Caller):
    async def _fake_verify_token(request: Request) -> None:
        request.state.jwt_data = JWTData(nostr_pubkey=caller.pubkey)

    app.dependency_overrides[verify_token] = _fake_verify_token
    test_client = TestClient(app)
    yield test_client
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def mock_rate_limit() -> AsyncMock:
    """No-op rate limiter by default; tests can set ``.side_effect`` to trip it."""
    limiter = AsyncMock()

    async def _limited() -> None:
        await limiter()

    app.dependency_overrides[rate_limit_graperank_calls_per_ip] = _limited
    yield limiter
    app.dependency_overrides.pop(rate_limit_graperank_calls_per_ip, None)


@pytest.fixture
def observer_ready(monkeypatch) -> None:
    """The caller has a User id and follows, so /user/graperank may queue a run."""
    monkeypatch.setattr(
        "app.services.graperank_readiness.check_follows_ready",
        AsyncMock(return_value=True),
    )


class _LimiterRedis(RunsLimiterScript):
    """In-memory counters, so per-IP limiters never reach a real Redis."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, seconds: int) -> bool:
        return True

    async def ttl(self, key: str) -> int:
        return -1


@pytest.fixture(autouse=True)
def start_assistant_kind0(monkeypatch) -> MagicMock:
    """Queueing a run would publish a new Assistant's profile to public relays in
    the background, through nostr-sdk, which the local-only guard doesn't see."""
    fake = MagicMock()
    monkeypatch.setattr(
        "app.services.brainstorm_request_service.start_assistant_kind0", fake
    )
    return fake


@pytest.fixture(autouse=True)
def limiter_redis(monkeypatch) -> _LimiterRedis:
    fake = _LimiterRedis()
    monkeypatch.setattr("app.utils.rate_limiting.rate_limiting.redis_client", fake)
    return fake


@pytest.fixture(autouse=True)
def _no_held_presets():
    """The built-in presets' rows are held for a minute: not across tests."""
    from app.services.graperank_preset_service import forget_cached_builtin_presets

    forget_cached_builtin_presets()
    yield
    forget_cached_builtin_presets()


class _SnapshotRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, **_kwargs) -> bool:
        self.values[key] = value
        return True


@pytest.fixture
def snapshot_redis(monkeypatch) -> _SnapshotRedis:
    fake = _SnapshotRedis()
    monkeypatch.setattr("app.services.graph_snapshot.redis_client", fake)
    return fake


@pytest.fixture
def fake_flash(monkeypatch):
    """The fake Flash under the real client, empty."""
    from app.core import flash, flash_fake
    from app.core.config import settings

    flash_fake.clear()
    monkeypatch.setattr(settings, "flash_mock_enabled", True)
    monkeypatch.setattr(flash, "_client", None)
    yield flash_fake
    flash_fake.clear()


@pytest.fixture
def mock_kind3_write(monkeypatch, snapshot_redis) -> AsyncMock:
    """Patch the reused kind-3 handler + Neo4j session opener.

    Returns the ``process_event_kind_3`` mock so tests can assert how it was
    called or make it raise (e.g. transient errors).
    """
    process_mock = AsyncMock()
    monkeypatch.setattr(
        "app.services.onboarding_service.process_event_kind_3", process_mock
    )

    @asynccontextmanager
    async def _fake_session():
        yield AsyncMock()

    fake_driver = MagicMock()
    fake_driver.session = lambda: _fake_session()
    monkeypatch.setattr("app.services.onboarding_service.neo4j_driver", fake_driver)
    monkeypatch.setattr(
        "app.services.onboarding_service.compromised_authors",
        AsyncMock(return_value=frozenset()),
    )
    monkeypatch.setattr(
        "app.services.onboarding_service.held_authors",
        AsyncMock(return_value=frozenset()),
    )
    process_mock.forwarded = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "app.services.onboarding_service.publish_event", process_mock.forwarded
    )

    return process_mock


def count_walks(network: dict) -> int:
    """Paths counted from a /shortestPath Path network alone: every left-to-right walk."""
    layers, links = network["layers"], network["links"]
    if not layers:
        return 1 if network["reachable"] else 0
    counts = [1] * len(layers[-1])
    for i in range(len(layers) - 2, -1, -1):
        counts = [sum(counts[k] for k in links[i][j]) for j in range(len(layers[i]))]
    return sum(counts)


@pytest.fixture
def app_logs() -> list[str]:
    """Every line the app's loggers write while the test runs, with any
    traceback. `caplog` sees none of them: loggr's loggers don't propagate."""
    import logging
    import traceback

    lines: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            line = record.getMessage()
            if record.exc_info:
                line += "".join(traceback.format_exception(*record.exc_info))
            lines.append(line)

    handler = _Capture(level=logging.DEBUG)
    loggers = [
        logging.getLogger(name)
        for name in list(logging.root.manager.loggerDict)
        if name.startswith("app")
    ]
    for logger in loggers:
        logger.addHandler(handler)
    yield lines
    for logger in loggers:
        logger.removeHandler(handler)


@pytest.fixture
def user_ids(monkeypatch) -> dict[str, int]:
    """Ingest with the id table faked: a pubkey's id is 100 + its first-seen order."""
    table: dict[str, int] = {}

    async def ids_for(pubkeys, create=True):
        pubkeys = list(pubkeys)
        for pk in pubkeys:
            table.setdefault(pk, 100 + len(table))
        return {pk: table[pk] for pk in pubkeys}

    monkeypatch.setattr("app.message_queue_tasks.process_strfry_event.ids_for", ids_for)
    return table
