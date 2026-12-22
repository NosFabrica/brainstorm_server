"""The AI gateway for signed-in readers, `/user/ai/v1` (stories/ai-gateway/2;
handles from its test plan).

Built as story 1's tests build theirs: the routes on a fresh app, SoundAI an
httpx.MockTransport, metering a recorder, Redis a fake counter. The sign-in
check is overridden with a chosen reader except where it is under test (R2*).
Nothing here reaches the network or a database.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.db_models import AiUsageStatus
from app.services import ai_quota
from app.services.ai_metering import NOTHING, estimate_tokens
from app.utils.auth.auth_util import create_jwt_token
from tests.ai_gateway_support import (
    BASE,
    CALLER_KEYS,
    CHAT,
    OBSERVER_KEY,
    READER,
    READER_CHAT,
    READER_MODELS,
    SECRET_TEXT,
    SOUNDAI_KEY,
    STORE_FAILURE_IDS,
    STORE_FAILURES,
    STRANGER,
    Endless,
    FakeDb,
    FakeRedis,
    Metering,
    Upstream,
    chat_body,
    sse,
    stream_reply,
    streamed_body,
)
from tests.route_table import routes_of

CAP = 2 * 1024 * 1024


def reader_body(**changes: Any) -> dict[str, Any]:
    """A reader's body: story 1's, with no `user`."""
    body = chat_body(**changes)
    if "user" not in changes:
        body.pop("user")
    return body


class Harness:
    def __init__(self, upstream: Upstream, metering: Metering, redis: FakeRedis):
        self.upstream = upstream
        self.metering = metering
        self.redis = redis


@pytest.fixture
def rd(monkeypatch):
    """The gateway and its reader routes on, SoundAI faked, metering recorded,
    fresh slots, Redis a fake counter."""
    monkeypatch.setattr(settings, "ai_gateway_enabled", True)
    monkeypatch.setattr(settings, "ai_gateway_readers_enabled", True)
    monkeypatch.setattr(settings, "soundai_base_url", BASE)
    monkeypatch.setattr(settings, "soundai_observer_key", SOUNDAI_KEY)
    monkeypatch.setattr(settings, "ai_gateway_models", "brainstorm-observer")
    monkeypatch.setattr(settings, "ai_gateway_caller_keys", CALLER_KEYS)
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_calls", 1)
    monkeypatch.setattr(settings, "ai_gateway_max_reader_calls", 1)
    monkeypatch.setattr(settings, "ai_gateway_max_calls_per_reader", 1)
    monkeypatch.setattr(settings, "ai_gateway_reader_calls_per_minute", 30)
    from app.routers.ai_gateway import client as soundai_client
    from app.routers.ai_gateway import router as gateway_router
    from app.utils.rate_limiting import rate_limiting

    upstream = Upstream()
    fake = httpx.AsyncClient(transport=httpx.MockTransport(upstream.handle))
    monkeypatch.setattr(soundai_client, "get_client", lambda: fake)
    monkeypatch.setattr(gateway_router, "slots", gateway_router.Slots())
    metering = Metering()
    monkeypatch.setattr(ai_quota, "admit", metering.admit)
    monkeypatch.setattr(ai_quota, "settle", metering.settle)
    redis = FakeRedis()
    monkeypatch.setattr(rate_limiting, "get_redis_client", lambda: redis)
    return Harness(upstream, metering, redis)


def gateway():
    from app.routers.ai_gateway import router as gateway_router

    return gateway_router


def reader_module():
    from app.routers.ai_gateway import reader

    return reader


def slots():
    return gateway().slots


def mounted_app(as_pubkey: str | None = READER) -> FastAPI:
    """The gateway's routers on a fresh app; signed in as `as_pubkey`, or with
    the real sign-in check when it is None."""
    from app.routers.ai_gateway import include_ai_gateway_routers

    target = APIRouter()
    include_ai_gateway_routers(target)
    app = FastAPI()
    app.include_router(target)
    if as_pubkey is not None:
        from app.utils.auth.auth_models import JWTData

        async def _as(request: Request) -> None:
            # The real cap, then the chosen reader in place of the sign-in.
            await reader_module().keep_capped_body(request)
            request.state.jwt_data = JWTData(nostr_pubkey=as_pubkey)

        app.dependency_overrides[reader_module().verify_reader_session] = _as
    return app


def post(client: TestClient, body: Any, headers: dict[str, str] | None = None):
    raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
    sent = {"Content-Type": "application/json", **(headers or {})}
    return client.post(READER_CHAT, content=raw, headers=sent)


def sent_body(rd: Harness, i: int = 0) -> dict[str, Any]:
    return json.loads(rd.upstream.bodies[i])


def nothing_happened(rd: Harness) -> None:
    assert rd.upstream.requests == [], "something reached SoundAI"
    assert rd.metering.admits == [], "a call was admitted"
    assert slots().in_use == 0, "a slot is held"


# --- AC1: off unless both switches are on ---------------------------------------------


@pytest.mark.parametrize("gateway_on", [True, False])
def test_readers_off_mounts_no_reader_route(rd, monkeypatch, gateway_on):  # R1
    monkeypatch.setattr(settings, "ai_gateway_readers_enabled", False)
    monkeypatch.setattr(settings, "ai_gateway_enabled", gateway_on)
    app = mounted_app()
    client = TestClient(app)
    assert client.get(READER_MODELS).status_code == 404
    assert post(client, reader_body()).status_code == 404
    paths = app.openapi()["paths"]
    assert not [p for p in paths if p.startswith("/user/ai/")]
    assert ("/ai/v1/models" in paths) is gateway_on
    nothing_happened(rd)


def test_the_real_app_serves_no_reader_route():  # R1b
    from app.api import app

    assert not [
        r for r in routes_of(app) if getattr(r, "path", "").startswith("/user/ai/")
    ]
    assert not [p for p in app.openapi()["paths"] if p.startswith("/user/ai/")]


def _on(**changes: Any) -> Settings:
    values: dict[str, Any] = {
        "ai_gateway_enabled": True,
        "soundai_observer_key": SOUNDAI_KEY,
        "ai_gateway_caller_keys": CALLER_KEYS,
    }
    values.update(changes)
    return Settings(**values)


def test_readers_need_the_gateway():  # R1c
    with pytest.raises(ValidationError, match="AI_GATEWAY_READERS_ENABLED needs"):
        Settings(ai_gateway_readers_enabled=True)
    assert _on(ai_gateway_readers_enabled=True).ai_gateway_readers_enabled is True


def test_reader_share_must_fit_the_slots():  # R1c
    with pytest.raises(ValidationError, match="AI_GATEWAY_MAX_READER_CALLS"):
        _on(
            ai_gateway_readers_enabled=True,
            ai_gateway_max_concurrent_calls=2,
            ai_gateway_max_reader_calls=3,
        )
    assert _on(
        ai_gateway_readers_enabled=True,
        ai_gateway_max_concurrent_calls=3,
        ai_gateway_max_reader_calls=3,
    )
    # With readers off the share is unused: it must not stop a boot (Gate B note 2).
    assert Settings(ai_gateway_max_reader_calls=3).ai_gateway_max_reader_calls == 3
    assert _on(ai_gateway_max_concurrent_calls=2, ai_gateway_max_reader_calls=3)


@pytest.mark.parametrize(
    "name",
    [
        "ai_gateway_max_reader_calls",
        "ai_gateway_max_calls_per_reader",
        "ai_gateway_reader_calls_per_minute",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_reader_limits_are_positive(name, value):  # R1c
    with pytest.raises(ValidationError):
        Settings(**{name: value})


def test_reader_defaults():  # R1c
    loaded = Settings()
    assert loaded.ai_gateway_readers_enabled is False
    assert loaded.ai_gateway_max_reader_calls == 1
    assert loaded.ai_gateway_max_calls_per_reader == 1
    assert loaded.ai_gateway_reader_calls_per_minute == 30


# --- AC2: the session signs in --------------------------------------------------------


@pytest.fixture
def sessions(monkeypatch):
    """The real sign-in check on a fake session; the stored session version
    is `versions[pubkey]`, 0 by default."""
    versions: dict[str, int] = {}

    async def _version(db, pubkey):
        return versions.get(pubkey, 0)

    monkeypatch.setattr("app.utils.api_validators.read_session_version_on_db", _version)
    record: dict[str, Any] = {"opened": 0, "closed": 0}

    @asynccontextmanager
    async def _session():
        record["opened"] += 1
        try:
            yield FakeDb()
        finally:
            record["closed"] += 1

    monkeypatch.setattr(reader_module(), "db_session", _session)
    return versions, record


def token_for(pubkey: str = READER, **kwargs: Any) -> str:
    return create_jwt_token(pubkey, ttl=kwargs.pop("ttl", timedelta(hours=1)), **kwargs)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    "case",
    ["no header", "garbage", "expired", "revoked", "a caller key", "bad nostr"],
)
def test_reader_routes_need_a_session(rd, sessions, case):  # R2
    versions, _ = sessions
    headers: dict[str, str] = {}
    if case == "garbage":
        headers = bearer("not-a-token")
    elif case == "expired":
        headers = bearer(token_for(ttl=-timedelta(minutes=1)))
    elif case == "revoked":
        versions[READER] = 1
        headers = bearer(token_for(session_version=0))
    elif case == "a caller key":
        headers = bearer(OBSERVER_KEY)
    elif case == "bad nostr":
        headers = {"Authorization": "Nostr bm90LWFuLWV2ZW50"}
    client = TestClient(mounted_app(as_pubkey=None))
    assert post(client, reader_body(), headers=headers).status_code == 401
    assert client.get(READER_MODELS, headers=headers).status_code == 401
    nothing_happened(rd)


def test_redis_down_at_sign_in_falls_back_to_the_database(rd, monkeypatch):  # R2f
    """The real session-version read, its cache's Redis down: it reads the
    database, and the reader is admitted."""
    import redis.exceptions

    from app.repos import session_version_repo

    class _DownRedis:
        async def get(self, *args: Any, **kwargs: Any) -> Any:
            raise redis.exceptions.ConnectionError("Connection refused")

        async def set(self, *args: Any, **kwargs: Any) -> Any:
            raise redis.exceptions.ConnectionError("Connection refused")

    async def _stored(db, pubkey):
        return 0

    monkeypatch.setattr(session_version_repo, "redis_client", _DownRedis())
    monkeypatch.setattr(session_version_repo, "get_session_version_on_db", _stored)
    monkeypatch.setattr(session_version_repo, "logger", MagicMock())

    @asynccontextmanager
    async def _session():
        yield FakeDb()

    monkeypatch.setattr(reader_module(), "db_session", _session)
    client = TestClient(mounted_app(as_pubkey=None))
    assert post(client, reader_body(), headers=bearer(token_for())).status_code == 200
    assert [a["pubkey"] for a in rd.metering.admits] == [READER]


def test_a_real_session_token_is_admitted(rd, sessions):  # R2b
    client = TestClient(mounted_app(as_pubkey=None))
    answer = post(client, reader_body(), headers=bearer(token_for()))
    assert answer.status_code == 200
    [admitted] = rd.metering.admits
    assert admitted["pubkey"] == READER


def test_a_session_token_is_no_caller_key(rd, sessions):  # R2c
    client = TestClient(mounted_app(as_pubkey=None))
    answer = client.post(
        CHAT,
        content=json.dumps(chat_body()),
        headers={"Content-Type": "application/json", **bearer(token_for())},
    )
    assert answer.status_code == 401
    nothing_happened(rd)


@pytest.mark.parametrize("failure", STORE_FAILURES, ids=STORE_FAILURE_IDS)
def test_a_store_failure_at_sign_in_is_a_503(rd, sessions, monkeypatch, failure):  # R2d
    async def _down(db, pubkey):
        raise failure

    monkeypatch.setattr("app.utils.api_validators.read_session_version_on_db", _down)
    monkeypatch.setattr(reader_module(), "logger", MagicMock())
    client = TestClient(mounted_app(as_pubkey=None))
    answer = post(client, reader_body(), headers=bearer(token_for()))
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"
    nothing_happened(rd)


def test_the_sign_in_session_is_closed_before_admission(
    rd, sessions, monkeypatch
):  # R2e
    _, record = sessions
    seen_at_admission: list[tuple[int, int]] = []
    real_admit = rd.metering.admit

    async def watching(**kwargs: Any) -> Any:
        seen_at_admission.append((record["opened"], record["closed"]))
        return await real_admit(**kwargs)

    monkeypatch.setattr(ai_quota, "admit", watching)
    rd.upstream.reply = stream_reply(
        sse('{"choices":[{"delta":{"content":"hi"}}]}', "[DONE]")
    )
    client = TestClient(mounted_app(as_pubkey=None))
    answer = post(client, streamed_body(user=READER), headers=bearer(token_for()))
    assert answer.status_code == 200
    assert seen_at_admission == [(1, 1)], "the sign-in session was still open"


# --- AC3: the reader signed in pays -----------------------------------------------------


@pytest.mark.parametrize("given", ["left out", "yours"])
def test_user_left_out_or_yours_is_charged_to_you(rd, given):  # R3
    body = reader_body() if given == "left out" else reader_body(user=READER)
    assert post(TestClient(mounted_app()), body).status_code == 200
    [admitted] = rd.metering.admits
    assert admitted["pubkey"] == READER and admitted["caller"] == "reader"
    assert sent_body(rd)["user"] == READER


@pytest.mark.parametrize("user", [STRANGER, READER.upper()], ids=["another", "upper"])
def test_someone_elses_user_is_a_422(rd, user):  # R3b
    answer = post(TestClient(mounted_app()), reader_body(user=user))
    assert answer.status_code == 422
    nothing_happened(rd)


def test_the_not_you_rule_names_itself(rd):  # R3b
    answer = post(TestClient(mounted_app()), reader_body(user=STRANGER))
    assert answer.json()["detail"] == "user must be left out, or be you"


def test_a_repeated_user_is_a_422(rd):  # R3c
    raw = json.dumps(reader_body(user=READER))[:-1] + f', "user": "{STRANGER}"}}'
    answer = post(TestClient(mounted_app()), raw)
    assert answer.status_code == 422
    assert answer.json()["detail"] == "the body must not repeat a field"
    nothing_happened(rd)


def test_reader_is_not_a_caller_key_name():  # R3d
    with pytest.raises(ValidationError, match="must not name a caller 'reader'"):
        _on(ai_gateway_caller_keys="reader:" + "r" * 40)


# --- AC4: at most 2 MiB ---------------------------------------------------------------------


def _body_of_size(size: int) -> bytes:
    """A valid reader body exactly `size` bytes long."""
    empty = len(json.dumps(reader_body(messages=[{"role": "user", "content": ""}])))
    padded = reader_body(messages=[{"role": "user", "content": "x" * (size - empty)}])
    raw = json.dumps(padded).encode()
    assert len(raw) == size
    return raw


@pytest.mark.parametrize("declared", [True, False], ids=["content-length", "chunked"])
def test_a_body_over_2_mib_is_a_413(rd, declared):  # R4
    client = TestClient(mounted_app())

    def send(raw: bytes):
        if declared:
            return post(client, raw)

        def pieces():
            for i in range(0, len(raw), 64 * 1024):
                yield raw[i : i + 64 * 1024]

        return client.post(
            READER_CHAT, content=pieces(), headers={"Content-Type": "application/json"}
        )

    assert send(_body_of_size(CAP + 1)).status_code == 413
    nothing_happened(rd)
    assert send(_body_of_size(CAP)).status_code == 200
    assert len(rd.upstream.requests) == 1


def test_the_cap_is_checked_before_sign_in(rd, sessions, monkeypatch):  # R4b
    from app.utils import api_validators

    seen: list[bytes] = []

    async def _nip98(request: Request, header: str) -> str:
        seen.append(await request.body())
        return READER

    async def _registered(db, pubkey):
        return True

    monkeypatch.setattr(api_validators, "validate_nip98_event", _nip98)
    monkeypatch.setattr(
        api_validators, "brainstorm_nsec_exists_by_pubkey_on_db", _registered
    )
    client = TestClient(mounted_app(as_pubkey=None))
    nostr = {"Authorization": "Nostr bm90LWFuLWV2ZW50"}
    assert post(client, _body_of_size(CAP + 1), headers=nostr).status_code == 413
    assert seen == [], "the sign-in read a body past the cap"
    nothing_happened(rd)
    raw = json.dumps(reader_body()).encode()
    assert post(client, raw, headers=nostr).status_code == 200
    assert seen == [raw], "the sign-in didn't read the bytes sent"
    assert sent_body(rd) == {**reader_body(), "user": READER}


# --- AC5: the same rules --------------------------------------------------------------------


_REFUSED = [
    b"not json",
    b"[1, 2]",
    json.dumps(chat_body(model="gpt-5")).encode(),
    json.dumps(chat_body(max_tokens=0)).encode(),
    json.dumps(chat_body(max_tokens=True)).encode(),
    json.dumps(chat_body(max_tokens=32_001)).encode(),
    json.dumps(chat_body(messages=[])).encode(),
    json.dumps(chat_body(seed=4)).encode(),
    json.dumps(chat_body(stream="yes")).encode(),
    json.dumps(chat_body(stream=True)).encode(),
]


@pytest.mark.parametrize("raw", _REFUSED)
def test_reader_bodies_break_the_same_rules(rd, raw):  # R5
    service = TestClient(mounted_app()).post(
        CHAT,
        content=raw,
        headers={"Content-Type": "application/json", **bearer(OBSERVER_KEY)},
    )
    reader = post(TestClient(mounted_app()), raw)
    assert service.status_code == reader.status_code == 422
    assert reader.json()["detail"] == service.json()["detail"]
    nothing_happened(rd)


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_nan_or_infinity_is_a_422(rd, value):  # R5b
    raw = json.dumps(reader_body())[:-1] + f', "temperature": {value}}}'
    answer = post(TestClient(mounted_app()), raw)
    assert answer.status_code == 422
    assert answer.json()["detail"] == "the body must be JSON"
    nothing_happened(rd)


# --- AC6: tool calls --------------------------------------------------------------------------

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "add_entry",
            "description": "Add one entry",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
            },
        },
    }
]


def test_tool_fields_are_forwarded(rd):  # R6, S3
    service_body = json.dumps(chat_body(tools=TOOLS, tool_choice="auto")).encode()
    answer = TestClient(mounted_app()).post(
        CHAT,
        content=service_body,
        headers={"Content-Type": "application/json", **bearer(OBSERVER_KEY)},
    )
    assert answer.status_code == 200
    assert rd.upstream.bodies[0] == service_body, "a service's body was not sent as is"
    tool_choice = {"type": "function", "function": {"name": "add_entry"}}
    body = reader_body(tools=TOOLS, tool_choice=tool_choice)
    assert post(TestClient(mounted_app()), body).status_code == 200
    sent = sent_body(rd, 1)
    assert sent["tools"] == TOOLS and sent["tool_choice"] == tool_choice


@pytest.mark.parametrize(
    "field, value, rule",
    [
        ("tools", {"type": "function"}, "tools must be a list of objects"),
        ("tools", ["add_entry"], "tools must be a list of objects"),
        ("tool_choice", 1, "tool_choice must be a string or an object"),
        ("tool_choice", ["auto"], "tool_choice must be a string or an object"),
    ],
)
def test_tool_fields_of_the_wrong_type_are_a_422(rd, field, value, rule):  # R6b
    answer = post(TestClient(mounted_app()), reader_body(**{field: value}))
    assert answer.status_code == 422
    assert answer.json()["detail"] == rule
    nothing_happened(rd)


def test_a_readers_body_keeps_text_and_numbers(rd):  # R6c
    text = "café ☕ — 東京"
    body = reader_body(
        messages=[{"role": "user", "content": text}], temperature=0.7, top_p=1
    )
    assert post(TestClient(mounted_app()), body).status_code == 200
    raw = rd.upstream.bodies[0]
    assert text.encode("utf-8") in raw
    sent = json.loads(raw)
    assert sent["temperature"] == 0.7 and b'"temperature":0.7' in raw
    assert sent["top_p"] == 1 and isinstance(sent["top_p"], int)


# --- AC7: a reader's rate ---------------------------------------------------------------------


def test_past_the_rate_is_a_429(rd, monkeypatch):  # R7, S4
    monkeypatch.setattr(settings, "ai_gateway_reader_calls_per_minute", 2)
    client = TestClient(mounted_app())
    assert post(client, reader_body()).status_code == 200
    assert post(client, reader_body()).status_code == 200
    admitted = len(rd.metering.admits)
    answer = post(client, reader_body())
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-reader-rate"
    assert int(answer.headers["retry-after"]) > 0
    assert len(rd.metering.admits) == admitted, "a refused call was admitted"
    assert slots().in_use == 0
    [key] = rd.redis.counts
    digest = hashlib.sha256(READER.encode()).hexdigest()[:32]
    assert (
        key == f"rate_limit:ai_reader:{digest}"
    ), "the bucket is the digest, never the pubkey"
    assert (
        post(TestClient(mounted_app(as_pubkey=STRANGER)), reader_body()).status_code
        == 200
    )
    assert len(rd.redis.counts) == 2, "another reader shares the bucket"


@pytest.mark.parametrize("kind", ["ConnectionError", "OSError"])
def test_redis_down_is_a_503(rd, monkeypatch, kind):  # R7b
    rd.redis.down = kind
    monkeypatch.setattr(reader_module(), "logger", MagicMock())
    answer = post(TestClient(mounted_app()), reader_body())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"
    nothing_happened(rd)


def test_refused_bodies_and_the_model_list_are_not_counted(rd):  # R7c
    client = TestClient(mounted_app())
    assert post(client, reader_body(max_tokens=0)).status_code == 422
    assert post(client, b"x" * (CAP + 1)).status_code == 413
    assert client.get(READER_MODELS).status_code == 200
    assert rd.redis.counts == {}


# --- AC8: readers share the slots ---------------------------------------------------------------


def test_a_second_call_from_one_reader_is_reader_busy(rd, monkeypatch):  # R8
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_calls", 3)
    monkeypatch.setattr(settings, "ai_gateway_max_reader_calls", 2)
    running = slots().take(READER)  # the reader's first call, still running
    answer = post(TestClient(mounted_app()), reader_body())
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-reader-busy"
    assert answer.headers["retry-after"] == "10"
    assert rd.metering.admits == []
    assert (
        post(TestClient(mounted_app(as_pubkey=STRANGER)), reader_body()).status_code
        == 200
    )
    slots().free(running)
    assert post(TestClient(mounted_app()), reader_body()).status_code == 200


def test_readers_share_of_the_slots(rd, monkeypatch):  # R8b
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_calls", 3)
    monkeypatch.setattr(settings, "ai_gateway_max_reader_calls", 2)
    held = gateway().Slots()
    first, second = held.take(READER), held.take(STRANGER)
    assert not isinstance(first, str) and not isinstance(second, str)
    assert held.take("d" * 64) == "ai-gateway-busy", "the readers' share was passed"
    service = held.take()
    assert not isinstance(service, str), "a service was refused a free slot"
    assert held.take() == "ai-gateway-busy"
    held.free(first)
    again = held.take()  # a service takes the slot freed
    assert not isinstance(again, str)
    assert held.take(READER) == "ai-gateway-busy", "every slot is held"
    held.free(service)
    assert not isinstance(held.take(READER), str)


def test_readers_share_used_up_is_gateway_busy(rd, monkeypatch):  # R8e
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_calls", 2)
    monkeypatch.setattr(settings, "ai_gateway_max_reader_calls", 1)
    running = slots().take(STRANGER)
    answer = post(TestClient(mounted_app()), reader_body())
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-gateway-busy"
    assert answer.headers["retry-after"] == "30"
    service = TestClient(mounted_app()).post(
        CHAT,
        content=json.dumps(chat_body()),
        headers={"Content-Type": "application/json", **bearer(OBSERVER_KEY)},
    )
    assert service.status_code == 200, "a service was refused a slot to spare"
    slots().free(running)


def test_every_slot_held_is_gateway_busy(rd):  # R8c
    service = slots().take()
    answer = post(TestClient(mounted_app()), reader_body())
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-gateway-busy"
    assert answer.headers["retry-after"] == "30"
    slots().free(service)


def _refusal(resets_in: int | None) -> ai_quota.QuotaRefused:
    from datetime import datetime

    now = datetime(2026, 12, 15, 12, 0, 0)
    resets = None if resets_in is None else now + timedelta(seconds=resets_in)
    return ai_quota.QuotaRefused(
        limit=1000, window_seconds=2_592_000, resets_at=resets, now=now
    )


@pytest.mark.parametrize(
    "name", ["answered", "refused upstream", "unreachable", "quota refused"]
)
def test_a_readers_slot_is_freed_on_every_ending(rd, name):  # R8d
    if name == "refused upstream":
        rd.upstream.reply = lambda r: httpx.Response(400, content=b"no")
    elif name == "unreachable":
        rd.upstream.reply = lambda r: httpx.ConnectError("refused")
    elif name == "quota refused":
        rd.metering.refusal = _refusal(resets_in=60)
    post(TestClient(mounted_app()), reader_body())
    assert slots().in_use == 0, name
    assert not isinstance(
        slots().take(READER), str
    ), f"{name}: the reader is still busy"


def test_a_reader_leaving_mid_stream_frees_their_slot(rd):  # R8d
    import anyio

    stream = Endless()
    rd.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )

    async def run() -> None:
        body = streamed_body(user=READER)
        answer = await gateway().forward_chat(
            json.dumps(body).encode(), body, caller="reader", reader=READER
        )

        async def consume() -> None:
            async for _ in answer.body_iterator:
                pass

        async with anyio.create_task_group() as group:
            group.start_soon(consume)
            await asyncio.sleep(0.01)
            group.cancel_scope.cancel()

    asyncio.run(run())
    [settled] = rd.metering.settles
    assert settled["status"] is AiUsageStatus.LEFT
    assert slots().in_use == 0 and stream.closed


def test_a_readers_leaked_slot_is_reclaimed(rd, monkeypatch):  # R8d
    module = gateway()
    now = [1_000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    leaked = slots().take(READER)
    assert not isinstance(leaked, str)
    now[0] += module.SLOT_LEAK_SECONDS - 1
    # Their own call, though it is what fills the gateway: told as theirs.
    assert slots().take(READER) == "ai-reader-busy"
    assert slots().take("d" * 64) == "ai-gateway-busy"
    now[0] += 2
    assert not isinstance(slots().take(READER), str)


# --- AC9: the rest is story 1's -------------------------------------------------------------------


def test_quota_refusal_reaches_the_reader(rd):  # R9
    rd.metering.refusal = _refusal(resets_in=60)
    answer = post(TestClient(mounted_app()), reader_body())
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-token-quota"
    assert answer.headers["retry-after"] == "60"
    assert rd.upstream.requests == []


def test_usage_unavailable_reaches_the_reader(rd):  # R9
    rd.metering.refusal = ai_quota.AiUsageUnavailable()
    answer = post(TestClient(mounted_app()), reader_body())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"
    assert rd.upstream.requests == []


def test_a_readers_stream_is_relayed_and_settled(rd):  # R9
    chunks = sse(
        '{"choices":[{"delta":{"content":"he"}}]}',
        '{"choices":[{"delta":{"content":"llo"}}]}',
        '{"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":2}}',
        "[DONE]",
    )
    rd.upstream.reply = stream_reply(chunks)
    answer = post(TestClient(mounted_app()), streamed_body(user=READER))
    assert answer.status_code == 200
    assert answer.content == b"".join(chunks)
    [settled] = rd.metering.settles
    assert settled["status"] is AiUsageStatus.ANSWERED
    assert settled["charge"].charged_tokens == 22 and not settled["charge"].estimated


# --- AC10: the model list ---------------------------------------------------------------------------


def test_reader_model_list_comes_from_settings(rd, monkeypatch):  # R10
    monkeypatch.setattr(settings, "ai_gateway_models", "brainstorm-observer, second")
    answer = TestClient(mounted_app()).get(READER_MODELS)
    assert answer.status_code == 200
    assert answer.json() == {
        "object": "list",
        "data": [
            {
                "id": name,
                "object": "model",
                "owned_by": "brainstorm",
                "max_tokens": 32_000,
            }
            for name in ("brainstorm-observer", "second")
        ],
    }
    nothing_happened(rd)


# --- AC11: estimates count tool calls (the meters' own tests are in test_ai_quota.py) -----------------


def test_a_tool_call_stream_without_usage_is_charged_for_its_calls(rd):  # R11b
    arguments = json.dumps({"name": "x" * 400})
    frame = {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "function": {"name": "add_entry", "arguments": arguments},
                        }
                    ]
                }
            }
        ]
    }
    rd.upstream.reply = stream_reply(sse(json.dumps(frame), "[DONE]"))
    body = streamed_body(user=READER, tools=TOOLS)
    assert post(TestClient(mounted_app()), body).status_code == 200
    [settled] = rd.metering.settles
    prompt_alone = estimate_tokens(len(rd.upstream.bodies[0]))
    assert settled["charge"].estimated
    assert settled["charge"].charged_tokens == prompt_alone + estimate_tokens(
        len("add_entry") + len(arguments)
    )


# --- AC12: a browser can read it ----------------------------------------------------------------------


def test_the_real_app_answers_a_readers_preflight():  # R12
    from app.api import app

    client = TestClient(app)
    preflight = client.options(
        READER_CHAT,
        headers={
            "Origin": "https://brainstorm.world",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "*"
    allowed = preflight.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed and "content-type" in allowed
    assert "POST" in preflight.headers["access-control-allow-methods"]
    plain = client.get("/health", headers={"Origin": "https://brainstorm.world"})
    exposed = plain.headers["access-control-expose-headers"].lower()
    assert "x-reason" in exposed and "retry-after" in exposed


def test_gzip_leaves_event_streams_alone():  # R12b
    from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

    from app.api import app

    assert "text/event-stream" in DEFAULT_EXCLUDED_CONTENT_TYPES
    [gzip] = [m for m in app.user_middleware if m.cls is GZipMiddleware]
    assert "exclude_content_types" not in gzip.kwargs


# --- AC13: documented ---------------------------------------------------------------------------------


def test_env_example_names_the_reader_settings():  # R13
    from pathlib import Path

    example = (Path(__file__).parent.parent / "env.example").read_text()
    for name in (
        "AI_GATEWAY_READERS_ENABLED",
        "AI_GATEWAY_MAX_READER_CALLS",
        "AI_GATEWAY_MAX_CALLS_PER_READER",
        "AI_GATEWAY_READER_CALLS_PER_MINUTE",
    ):
        assert f"#{name}=" in example, name


def test_a_client_gone_mid_body_is_a_quiet_400(rd):  # Gate B note 3
    from starlette.requests import ClientDisconnect

    class Gone:
        headers: dict[str, str] = {}

        async def stream(self):
            yield b'{"model":'
            raise ClientDisconnect()

    with pytest.raises(HTTPException) as refused:
        asyncio.run(reader_module().keep_capped_body(Gone()))
    assert refused.value.status_code == 400


# --- AC14: logs ---------------------------------------------------------------------------------------


def test_reader_logs_say_reader_and_nothing_private(rd, sessions, monkeypatch):  # R14
    from app.utils.rate_limiting import rate_limiting

    loggers = {m: MagicMock() for m in (gateway(), reader_module(), rate_limiting)}
    for module, fake in loggers.items():
        monkeypatch.setattr(module, "logger", fake)
    monkeypatch.setattr(settings, "ai_gateway_reader_calls_per_minute", 1)
    client = TestClient(mounted_app(None))  # the real sign-in, with a real token
    token = token_for()
    assert post(client, reader_body(), bearer(token)).status_code == 200
    assert post(client, reader_body(), bearer(token)).status_code == 429
    lines = [str(c) for fake in loggers.values() for c in fake.mock_calls]
    assert [line for line in lines if "answered" in line and "caller=reader" in line]
    assert [line for line in lines if "rate limit hit" in line]
    logged = " ".join(lines)
    for private in (READER, token, SECRET_TEXT, SOUNDAI_KEY):
        assert private not in logged


# --- Sentinels ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("readers_on", [True, False])
def test_reader_paths_are_never_a_profile(rd, monkeypatch, readers_on):  # S1
    """On the real router order, the public `/user/{pubkey}` router after the
    gateway: the reader paths are the gateway's, or nothing."""
    import app.routers.router as router_module
    from app.core.database import get_db
    from app.utils.api_validators import verify_token
    from app.utils.auth.auth_models import JWTData

    monkeypatch.setattr(settings, "ai_gateway_readers_enabled", readers_on)
    reloaded = importlib.reload(router_module)
    try:
        app = FastAPI()
        app.include_router(reloaded.router)

        async def _as(request: Request) -> None:
            request.state.jwt_data = JWTData(nostr_pubkey=READER)

        async def _db():
            yield FakeDb()

        app.dependency_overrides[reader_module().verify_reader_session] = _as
        app.dependency_overrides[verify_token] = _as
        app.dependency_overrides[get_db] = _db
        client = TestClient(app)
        models = client.get(READER_MODELS)
        chat = post(client, reader_body())
        if readers_on:
            assert models.status_code == 200 and models.json()["object"] == "list"
            assert chat.status_code == 200
        else:
            assert models.status_code == 404 and chat.status_code == 404
    finally:
        monkeypatch.setattr(settings, "ai_gateway_enabled", False)
        monkeypatch.setattr(settings, "ai_gateway_readers_enabled", False)
        importlib.reload(router_module)


def test_a_model_without_tools_is_passed_back_uncharged(rd):  # S2
    refused = {"error": {"message": "this model does not support tools"}}
    rd.upstream.reply = lambda r: httpx.Response(
        400, headers={"content-type": "application/json"}, json=refused
    )
    answer = post(
        TestClient(mounted_app()), reader_body(tools=TOOLS, tool_choice="auto")
    )
    assert answer.status_code == 400 and answer.json() == refused
    [settled] = rd.metering.settles
    assert settled["status"] is AiUsageStatus.REFUSED_UPSTREAM
    assert settled["charge"] == NOTHING
