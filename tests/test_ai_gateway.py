"""The AI gateway's `/ai/v1` routes (stories/ai-gateway/1; handles from its
test plan).

SoundAI is faked with httpx.MockTransport and metering with a recorder in
place of `ai_quota.admit` / `settle`; the routes are mounted on a fresh app,
never app.api's (but for U1, which reads app.api's). Nothing here reaches the
network or a database.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import math
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.database import get_db
from app.db_models import AiUsageStatus
from app.services import ai_quota
from app.services.ai_metering import NOTHING
from app.utils.api_validators import verify_token
from app.utils.auth.auth_models import JWTData
from tests.ai_gateway_support import (
    _DROP,
    BASE,
    BENCH_KEY,
    CALLER_KEYS,
    CHAT,
    MODELS,
    OBSERVER_KEY,
    READER,
    SECRET_TEXT,
    SOUNDAI_KEY,
    STORE_FAILURE_IDS,
    STORE_FAILURES,
    Chunks,
    Endless,
    FakeDb,
    Metering,
    Upstream,
    chat_body,
    fake_db_session,
    sse,
    stream_reply,
    streamed_body,
)
from tests.route_table import routes_of

REAL_ADMIT = ai_quota.admit
REAL_SETTLE = ai_quota.settle
GATEWAY_PATHS = ("/ai/", "/user/aiUsage", "/admin/aiUsage")
_REPEATED_MODEL = (
    '{"model": "gpt-5", "messages": [{"role": "user", "content": "hi"}], '
    f'"user": "{READER}", "max_tokens": 5, "model": "brainstorm-observer"}}'
)


class Harness:
    def __init__(self, upstream: Upstream, metering: Metering) -> None:
        self.upstream = upstream
        self.metering = metering


@pytest.fixture
def gw(monkeypatch):
    """The gateway on, SoundAI faked, metering recorded, fresh slots."""
    monkeypatch.setattr(settings, "ai_gateway_enabled", True)
    monkeypatch.setattr(settings, "soundai_base_url", BASE)
    monkeypatch.setattr(settings, "soundai_observer_key", SOUNDAI_KEY)
    monkeypatch.setattr(settings, "ai_gateway_models", "brainstorm-observer")
    monkeypatch.setattr(settings, "ai_gateway_caller_keys", CALLER_KEYS)
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_calls", 1)
    from app.routers.ai_gateway import client as soundai_client
    from app.routers.ai_gateway import router as gateway_router

    upstream = Upstream()
    fake = httpx.AsyncClient(transport=httpx.MockTransport(upstream.handle))
    monkeypatch.setattr(soundai_client, "get_client", lambda: fake)
    monkeypatch.setattr(gateway_router, "slots", gateway_router.Slots())
    metering = Metering()
    monkeypatch.setattr(ai_quota, "admit", metering.admit)
    monkeypatch.setattr(ai_quota, "settle", metering.settle)
    return Harness(upstream, metering)


def mounted_app() -> FastAPI:
    from app.routers.ai_gateway import include_ai_gateway_routers

    target = APIRouter()
    include_ai_gateway_routers(target)
    app = FastAPI()
    app.include_router(target)
    return app


def caller(key: str = OBSERVER_KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def post(
    client: TestClient,
    body: Any,
    headers: dict[str, str] | None = None,
    key: str | None = OBSERVER_KEY,
) -> httpx.Response:
    raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
    sent = {"Content-Type": "application/json", **(caller(key) if key else {})}
    return client.post(CHAT, content=raw, headers={**sent, **(headers or {})})


def slots():
    from app.routers.ai_gateway import router as gateway_router

    return gateway_router.slots


def gateway_router_module():
    from app.routers.ai_gateway import router as gateway_router

    return gateway_router


async def forward(body: dict[str, Any], who: str = "observer") -> Any:
    raw = json.dumps(body).encode()
    return await gateway_router_module().forward_chat(raw, body, caller=who)


# --- AC1: off by default -----------------------------------------------------------


def test_off_by_default_the_app_serves_no_ai_route():  # U1
    from app.api import app

    paths = [getattr(r, "path", "") for r in routes_of(app)]
    for prefix in GATEWAY_PATHS:
        assert not [p for p in app.openapi()["paths"] if p.startswith(prefix)]
    # Only the hidden 404 that keeps `/user/{pubkey}` off `/user/aiUsage`.
    assert [p for p in paths if p.startswith(GATEWAY_PATHS)] == ["/user/aiUsage"]
    client = TestClient(app)
    assert client.get(MODELS, headers=caller()).status_code == 404
    # Not answered as a profile by the public `/user/{pubkey}` lookup.
    assert client.get("/user/aiUsage").status_code == 404
    assert client.get("/admin/aiUsage/" + READER).status_code == 404


def test_include_mounts_nothing_when_off_and_all_routes_when_on(gw, monkeypatch):  # U1b
    from app.routers.ai_gateway import include_ai_gateway_routers

    monkeypatch.setattr(settings, "ai_gateway_enabled", False)
    off = APIRouter()
    include_ai_gateway_routers(off)
    assert [r.path for r in routes_of(off)] == ["/user/aiUsage"]
    assert not [r for r in routes_of(off) if getattr(r, "include_in_schema", True)]

    monkeypatch.setattr(settings, "ai_gateway_enabled", True)
    on = APIRouter()
    include_ai_gateway_routers(on)
    assert sorted(r.path for r in routes_of(on)) == [
        "/admin/aiUsage/{pubkey}",
        CHAT,
        MODELS,
        "/user/aiUsage",
    ]


def test_settings_load_without_gateway_values_when_off():  # U1c
    loaded = Settings(
        ai_gateway_enabled=False, soundai_observer_key="", ai_gateway_caller_keys=""
    )
    assert loaded.ai_gateway_enabled is False


# --- AC2: on needs its keys and an https URL --------------------------------------------


def _on(**changes: Any) -> Settings:
    values: dict[str, Any] = {
        "ai_gateway_enabled": True,
        "soundai_observer_key": SOUNDAI_KEY,
        "soundai_base_url": BASE,
        "ai_gateway_caller_keys": CALLER_KEYS,
    }
    values.update(changes)
    return Settings(**values)


def test_on_with_every_value_loads():
    assert _on().ai_gateway_enabled is True


@pytest.mark.parametrize(
    "key", ["", "   ", "sk-clé"], ids=["missing", "whitespace", "not ASCII"]
)
def test_on_needs_a_soundai_key(key):  # U2
    with pytest.raises(ValidationError) as refused:
        _on(soundai_observer_key=key)
    assert "SOUNDAI_OBSERVER_KEY" in str(refused.value)
    if key.strip():
        assert key not in str(refused.value)


@pytest.mark.parametrize(
    "url",
    ["http://soundai.test.example/v1", "soundai.test.example/v1", "https:///v1"],
    ids=["http", "no scheme", "no host"],
)
def test_on_needs_an_https_base_url(url):  # U2b
    with pytest.raises(ValidationError) as refused:
        _on(soundai_base_url=url)
    assert "SOUNDAI_BASE_URL" in str(refused.value)
    assert SOUNDAI_KEY not in str(refused.value)


@pytest.mark.parametrize(
    "keys",
    [
        "",
        "observer" + OBSERVER_KEY,
        f"Observer:{OBSERVER_KEY}",
        "observer:short-key",
        f"observer:{OBSERVER_KEY[:20]} {OBSERVER_KEY[20:]}",
        f"observer:{OBSERVER_KEY},bench:{OBSERVER_KEY}",
    ],
    ids=[
        "empty",
        "no colon",
        "bad name",
        "short key",
        "key with space",
        "same key twice",
    ],
)
def test_on_needs_valid_caller_keys(keys):  # U2c
    with pytest.raises(ValidationError) as refused:
        _on(ai_gateway_caller_keys=keys)
    message = str(refused.value)
    assert "AI_GATEWAY_CALLER_KEYS" in message
    for key in (OBSERVER_KEY, OBSERVER_KEY[:20], "short-key"):
        assert key not in message


@pytest.mark.parametrize(
    "models", ["", " , ", "m" * 101], ids=["empty", "only commas", "a name too long"]
)
def test_on_needs_model_names_the_ledger_can_hold(models):  # U2c
    with pytest.raises(ValidationError) as refused:
        _on(ai_gateway_models=models)
    assert "AI_GATEWAY_MODELS" in str(refused.value)


def test_same_name_twice_is_allowed_for_rotation():  # U2c
    loaded = _on(ai_gateway_caller_keys=f"observer:{OBSERVER_KEY},observer:{BENCH_KEY}")
    assert loaded.ai_gateway_enabled


def test_keys_are_not_in_the_settings_repr():  # U2d
    loaded = _on()
    # Parsed, not dropped as an unknown key: a repr check alone would pass then.
    assert loaded.soundai_observer_key == SOUNDAI_KEY
    assert loaded.ai_gateway_caller_keys == CALLER_KEYS
    for secret in (SOUNDAI_KEY, OBSERVER_KEY, BENCH_KEY):
        assert secret not in repr(loaded)


# --- AC3: a caller key, Bearer only ----------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        None,
        f"Basic {OBSERVER_KEY}",
        "Bearer " + "z" * 44,
        "Bearer eyJhbGciOiJIUzI1NiJ9.e30.x",
    ],
    ids=["no header", "Basic scheme", "unknown key", "an admin JWT"],
)
def test_missing_or_wrong_caller_key_is_401(gw, header):  # U3
    client = TestClient(mounted_app())
    headers = {"Authorization": header} if header else {}
    for answer in (
        client.get(MODELS, headers=headers),
        post(client, chat_body(), headers=headers, key=None),
    ):
        assert answer.status_code == 401
        assert answer.headers["www-authenticate"] == "Bearer"
    assert gw.upstream.requests == []
    assert gw.metering.admits == []


@pytest.mark.parametrize(
    "key",
    [OBSERVER_KEY[:-1], OBSERVER_KEY + " ", OBSERVER_KEY + "x", " " + OBSERVER_KEY],
    ids=["a prefix", "trailing space", "longer", "leading space"],
)
def test_near_miss_caller_keys_are_refused(gw, key):  # S2
    client = TestClient(mounted_app())
    answer = client.get(MODELS, headers={"Authorization": f"Bearer {key}"})
    assert answer.status_code == 401
    assert gw.upstream.requests == []


def test_each_caller_key_signs_in_as_its_name(gw):  # U3b
    client = TestClient(mounted_app())
    assert post(client, chat_body(), key=OBSERVER_KEY).status_code == 200
    assert post(client, chat_body(), key=BENCH_KEY).status_code == 200
    assert [a["caller"] for a in gw.metering.admits] == ["observer", "bench"]


# --- AC4: the model list passes through --------------------------------------------------


def test_models_passes_status_body_and_content_type_through(gw):  # U4
    listing = {"data": [{"id": "brainstorm-observer"}]}
    gw.upstream.reply = lambda r: httpx.Response(200, json=listing)
    client = TestClient(mounted_app())
    answer = client.get(MODELS, headers=caller())
    assert answer.status_code == 200
    assert answer.json() == listing
    assert answer.headers["content-type"] == "application/json"
    sent = gw.upstream.requests[0]
    assert sent.method == "GET" and str(sent.url) == f"{BASE}/models"
    assert sent.headers["authorization"] == f"Bearer {SOUNDAI_KEY}"

    gw.upstream.reply = lambda r: httpx.Response(
        401, headers={"content-type": "text/plain"}, content=b"key switched off"
    )
    refused = client.get(MODELS, headers=caller())
    assert refused.status_code == 401
    assert refused.content == b"key switched off"
    assert refused.headers["content-type"].startswith("text/plain")

    gw.upstream.reply = lambda r: httpx.Response(
        503, headers={"retry-after": "12"}, content=b"busy"
    )
    assert client.get(MODELS, headers=caller()).headers["retry-after"] == "12"


def test_models_reads_no_quota(gw):  # U4
    TestClient(mounted_app()).get(MODELS, headers=caller())
    assert gw.metering.admits == [] and gw.metering.settles == []


def test_unreachable_models_is_a_502(gw):  # U4
    gw.upstream.reply = lambda r: httpx.ConnectError("refused")
    answer = TestClient(mounted_app()).get(MODELS, headers=caller())
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"


def test_models_is_not_limited_by_the_slots(gw):
    assert not isinstance(slots().take(), str)
    gw.upstream.reply = lambda r: httpx.Response(200, json={"data": []})
    assert TestClient(mounted_app()).get(MODELS, headers=caller()).status_code == 200


# --- AC5: SoundAI's rules and metering's, checked first ------------------------------------


@pytest.mark.parametrize(
    "body, rule",
    [
        (b"{not json", "JSON"),
        (b"[" * 100_000, "JSON"),  # nested past Python's recursion limit
        ([chat_body()], "JSON object"),
        (_REPEATED_MODEL, "repeat"),
        (chat_body(model="gpt-5"), "model"),
        (chat_body(user=_DROP), "user"),
        (chat_body(user="c" * 63), "user"),
        (chat_body(user="C" * 64), "user"),
        (chat_body(max_tokens=_DROP), "max_tokens"),
        (chat_body(max_tokens=0), "max_tokens"),
        (chat_body(max_tokens=32_001), "max_tokens"),
        (chat_body(max_tokens="100"), "max_tokens"),
        (chat_body(max_tokens=1.5), "max_tokens"),
        (chat_body(max_tokens=True), "max_tokens"),
        (chat_body(messages=_DROP), "messages"),
        (chat_body(messages=[]), "messages"),
        (chat_body(messages="hi"), "messages"),
        (chat_body(reasoning_effort="high"), "reasoning_effort"),
        (chat_body(stream=True), "include_usage"),
        (chat_body(stream="true", stream_options={"include_usage": True}), "stream"),
        (chat_body(stream=1), "stream"),
        (
            chat_body(stream=True, stream_options={"include_usage": False}),
            "include_usage",
        ),
    ],
    ids=[
        "not JSON",
        "too deep",
        "a list",
        "repeated field",
        "model not allowed",
        "user missing",
        "user 63 chars",
        "user uppercase",
        "max_tokens missing",
        "max_tokens 0",
        "max_tokens 32001",
        "max_tokens a string",
        "max_tokens 1.5",
        "max_tokens true",
        "messages missing",
        "messages empty",
        "messages not a list",
        "extra field",
        "stream without stream_options",
        "stream a string",
        "stream 1",
        "stream with include_usage false",
    ],
)
def test_invalid_chat_body_is_a_422_and_nothing_is_sent(gw, body, rule):  # U5
    answer = post(TestClient(mounted_app()), body)
    assert answer.status_code == 422
    assert rule in answer.json()["detail"]
    assert READER not in answer.text
    assert gw.upstream.requests == []
    assert gw.metering.admits == []


@pytest.mark.parametrize(
    "body",
    [
        chat_body(max_tokens=1),
        chat_body(max_tokens=32_000),
        chat_body(stream=False),
        streamed_body(),
    ],
    ids=[
        "max_tokens 1",
        "max_tokens 32000",
        "stream false without stream_options",
        "stream true with include_usage",
    ],
)
def test_accepted_bodies(gw, body):  # U5b
    if body.get("stream"):
        gw.upstream.reply = stream_reply(sse("[DONE]"))
    assert post(TestClient(mounted_app()), body).status_code == 200
    assert len(gw.upstream.requests) == 1


# --- AC6: admission ---------------------------------------------------------------------


def _refusal(resets_in: int | None) -> ai_quota.QuotaRefused:
    now = datetime(2026, 12, 15, 12, 0, 0)
    return ai_quota.QuotaRefused(
        limit=1000,
        window_seconds=2_592_000,
        resets_at=None if resets_in is None else now + timedelta(seconds=resets_in),
        now=now,
    )


def test_over_the_limit_is_a_429_and_nothing_is_sent(gw):  # U6c
    gw.metering.refusal = _refusal(resets_in=3600)
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-token-quota"
    assert answer.headers["retry-after"] == "3600"
    detail = answer.json()["detail"]
    assert "1000 tokens per 30 days" in detail and "2026-12-15T13:00:00Z" in detail
    assert gw.upstream.requests == []
    assert gw.metering.settles == []
    assert slots().in_use == 0


def test_limit_zero_refuses_without_retry_after(gw):  # S9
    gw.metering.refusal = ai_quota.QuotaRefused(
        limit=0, window_seconds=86400, resets_at=None, now=datetime(2026, 12, 15)
    )
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-token-quota"
    assert "retry-after" not in answer.headers
    assert "isn't included" in answer.json()["detail"]


def test_admission_unavailable_is_a_503_and_nothing_is_sent(gw):  # U7c (route)
    gw.metering.refusal = ai_quota.AiUsageUnavailable()
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"
    assert gw.upstream.requests == []
    assert slots().in_use == 0


@pytest.mark.parametrize("failure", STORE_FAILURES, ids=STORE_FAILURE_IDS)
def test_a_real_store_failure_at_admission_is_a_503(gw, monkeypatch, failure):  # U7c
    """The real `admit`, its session raising what the stack raises."""
    monkeypatch.setattr(ai_quota, "admit", REAL_ADMIT)
    db = FakeDb(fails_with=failure)
    monkeypatch.setattr(ai_quota, "db_session", fake_db_session(db))
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"
    assert gw.upstream.requests == []
    assert db.added == [] and db.commits == 0
    assert slots().in_use == 0


def test_no_policy_refuses_the_call(gw, monkeypatch):  # U7d (admit)
    monkeypatch.setattr(ai_quota, "admit", REAL_ADMIT)
    db = FakeDb()
    monkeypatch.setattr(ai_quota, "db_session", fake_db_session(db))
    monkeypatch.setattr(ai_quota, "lock_reader_for_admission_on_db", AsyncMock())
    monkeypatch.setattr(
        ai_quota, "get_scheduling_for_pubkey_on_db", AsyncMock(return_value=None)
    )
    insert = AsyncMock()
    monkeypatch.setattr(ai_quota, "insert_reservation_on_db", insert)
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"
    assert gw.upstream.requests == []
    insert.assert_not_called()


# --- AC7: the reservation, before SoundAI -----------------------------------------------


def test_the_reservation_is_made_before_soundai_is_called(gw):  # U7b
    seen_admitted: list[int] = []
    answer_ok = gw.upstream.reply

    def watching(request: httpx.Request) -> Any:
        seen_admitted.append(gw.metering.admitted_returned)
        return answer_ok(request)

    gw.upstream.reply = watching
    body = chat_body(max_tokens=77)
    raw = json.dumps(body)
    post(TestClient(mounted_app()), raw)
    assert seen_admitted == [1], "SoundAI was called before admit returned"
    admitted = gw.metering.admits[0]
    assert admitted["pubkey"] == READER
    assert admitted["model"] == "brainstorm-observer"
    assert admitted["reserved_tokens"] == 77 + math.ceil(len(raw.encode()) / 4)


# --- AC8: forwarded as sent, answered as SoundAI answers ------------------------------------


def test_valid_call_is_forwarded_byte_for_byte_with_the_soundai_key(gw):  # U8
    raw = json.dumps(chat_body(temperature=0.2), indent=3).encode()
    answer = post(TestClient(mounted_app()), raw)
    assert answer.status_code == 200
    sent = gw.upstream.requests[0]
    assert sent.method == "POST" and str(sent.url) == f"{BASE}/chat/completions"
    assert gw.upstream.bodies == [raw]
    assert sent.headers["authorization"] == f"Bearer {SOUNDAI_KEY}"
    assert set(answer.json()) == {"id", "choices", "usage"}, "never wrapped"


def test_caller_headers_are_not_forwarded_and_soundai_key_is_not_returned(gw):  # S1
    gw.upstream.reply = lambda r: httpx.Response(
        200,
        headers={"content-type": "application/json", "x-echo-key": SOUNDAI_KEY},
        content=b'{"choices":[]}',
    )
    answer = post(
        TestClient(mounted_app()),
        chat_body(),
        headers={"Cookie": "session=secret", "X-Forwarded-For": "203.0.113.9"},
    )
    sent = gw.upstream.requests[0]
    named = {name.lower() for name in sent.headers}
    assert named <= {
        "authorization",
        "content-type",
        "accept-encoding",
        "content-length",
        "host",
        "accept",
        "connection",
        "user-agent",
    }
    assert "cookie" not in named and "x-forwarded-for" not in named
    assert OBSERVER_KEY not in str(sent.headers)
    assert sent.headers["accept-encoding"] == "identity"
    assert SOUNDAI_KEY not in str(answer.headers)


def test_stream_is_passed_through_chunk_by_chunk_unchanged(gw):  # U8b
    frames = sse('{"choices":[{"delta":{"content":"a"}}]}', '{"usage":null}', "[DONE]")
    stream = Chunks(frames)
    gw.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )

    async def run() -> list[bytes]:
        answer = await forward(streamed_body())
        assert answer.headers["content-type"] == "text/event-stream"
        # nginx passes each chunk on as it comes, not a buffer at a time.
        assert answer.headers["x-accel-buffering"] == "no"
        body = answer.body_iterator
        first = await body.__anext__()
        assert (
            stream.pulled == 1
        ), "the first chunk must leave before the second is read"
        rest = [chunk async for chunk in body]
        return [first, *rest]

    assert asyncio.run(run()) == frames


@pytest.mark.parametrize("status", [400, 429, 500])
def test_upstream_error_passes_through(gw, status):  # U8c
    gw.upstream.reply = lambda r: httpx.Response(
        status,
        headers={"content-type": "application/json", "retry-after": "7"},
        content=b'{"error":"no"}',
    )
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == status
    assert answer.content == b'{"error":"no"}'
    assert answer.headers["retry-after"] == "7"
    assert "x-reason" not in answer.headers


def _error_body_stalls(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        500, headers={"content-type": "text/plain"}, stream=Chunks([b"x"], fail_after=0)
    )


@pytest.mark.parametrize(
    "reply",
    [
        lambda r: httpx.ConnectError("refused: 10.0.0.1 secret detail"),
        lambda r: httpx.ReadTimeout("no headers in time: secret detail"),
        _error_body_stalls,
    ],
    ids=["ConnectError", "ReadTimeout", "error body stalls"],
)
def test_unreachable_soundai_is_a_502(gw, reply):  # U8c
    gw.upstream.reply = reply
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"
    assert "secret detail" not in answer.text
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.UNREACHABLE
    assert settled["charge"] == NOTHING


def test_an_undecodable_answer_is_a_502(gw):  # U8c
    gw.upstream.reply = lambda r: httpx.Response(
        500,
        headers={"content-encoding": "gzip", "content-type": "application/json"},
        # Streamed, so it fails as a socket's would: on reading, not on send.
        stream=Chunks([b"this is not gzip"]),
    )
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.UNREACHABLE
    assert settled["upstream_status"] == 500
    assert settled["charge"].charged_tokens == 0


def test_an_undecodable_2xx_body_is_a_502_and_settles_dropped(gw):  # U8c
    """A non-streamed 2xx is read whole before anything is sent, so a body that
    won't decode is still a 502; SoundAI answered and billed it, so it is
    charged by estimate."""
    gw.upstream.reply = lambda r: httpx.Response(
        200,
        headers={"content-encoding": "gzip", "content-type": "application/json"},
        stream=Chunks([b"this is not gzip"]),
    )
    raw = json.dumps(chat_body()).encode()
    answer = post(TestClient(mounted_app()), raw)
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.DROPPED
    assert settled["upstream_status"] == 200
    assert settled["charge"].estimated is True
    assert settled["charge"].charged_tokens == math.ceil(len(raw) / 4)
    assert slots().in_use == 0


def test_an_undecodable_models_answer_is_a_502(gw):  # U4
    gw.upstream.reply = lambda r: httpx.Response(
        200,
        headers={"content-encoding": "gzip", "content-type": "application/json"},
        stream=Chunks([b"this is not gzip"]),
    )
    answer = TestClient(mounted_app()).get(MODELS, headers=caller())
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"


def test_a_gzipped_answer_reaches_the_caller_decoded(gw):
    import gzip

    frames = b'data: {"a":1}\n\ndata: [DONE]\n\n'
    gw.upstream.reply = lambda r: httpx.Response(
        200,
        headers={"content-type": "text/event-stream", "content-encoding": "gzip"},
        stream=Chunks([gzip.compress(frames)]),
    )
    answer = post(TestClient(mounted_app()), streamed_body())
    assert answer.status_code == 200
    assert answer.content == frames


# --- AC9: settlement --------------------------------------------------------------------


_USAGE_FRAMES = sse(
    '{"choices":[{"delta":{"content":"hello"}}]}',
    '{"choices":[],"usage":{"prompt_tokens":40,"completion_tokens":9}}',
    "[DONE]",
)


@pytest.mark.parametrize("streamed", [False, True], ids=["non-streamed", "streamed"])
def test_settles_answered_with_reported_usage(gw, streamed):  # U9
    if streamed:
        gw.upstream.reply = stream_reply(_USAGE_FRAMES)
        body = streamed_body()
    else:
        body = chat_body()
    assert post(TestClient(mounted_app()), body).status_code == 200
    [settled] = gw.metering.settles
    assert settled["usage_id"] == 1
    assert settled["status"] is AiUsageStatus.ANSWERED
    assert settled["upstream_status"] == 200
    charge = settled["charge"]
    expected = (40, 9) if streamed else (11, 3)
    assert (charge.prompt_tokens, charge.completion_tokens) == expected
    assert charge.charged_tokens == sum(expected)
    assert charge.estimated is False


def _estimate(raw: bytes, text: str) -> int:
    return math.ceil(len(raw) / 4) + math.ceil(len(text) / 4)


def test_non_streamed_answer_without_usage_settles_by_estimate(gw):  # U9b
    gw.upstream.reply = lambda r: httpx.Response(
        200, json={"choices": [{"message": {"content": "twelve chars"}}]}
    )
    raw = json.dumps(chat_body()).encode()
    post(TestClient(mounted_app()), raw)
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.ANSWERED
    assert settled["charge"].estimated is True
    assert settled["charge"].charged_tokens == _estimate(raw, "twelve chars")


@pytest.mark.parametrize(
    "content",
    [b"plain text, not JSON", b'["a", "list"]', b'"a string"'],
    ids=["not JSON", "a JSON list", "a JSON string"],
)
def test_a_2xx_body_that_is_not_a_json_object_passes_and_is_estimated(
    gw, content
):  # U9b
    gw.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "application/json"}, content=content
    )
    raw = json.dumps(chat_body()).encode()
    answer = post(TestClient(mounted_app()), raw)
    assert answer.status_code == 200 and answer.content == content
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.ANSWERED
    assert settled["charge"].estimated is True
    # Unread as JSON, the whole body counts as answer text.
    assert settled["charge"].charged_tokens == math.ceil(len(raw) / 4) + math.ceil(
        len(content) / 4
    )


def test_a_stream_cut_short_settles_by_estimate(gw):  # U9b
    gw.upstream.reply = stream_reply(
        sse('{"choices":[{"delta":{"content":"abcdefgh"}}]}')
    )
    raw = json.dumps(streamed_body()).encode()
    post(TestClient(mounted_app()), raw)
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.CUT_SHORT
    assert settled["charge"].estimated is True
    assert settled["charge"].charged_tokens == _estimate(raw, "abcdefgh")


def test_a_dropped_stream_settles_by_estimate(gw):  # U9b
    gw.upstream.reply = stream_reply(
        sse('{"choices":[{"delta":{"content":"abcd"}}]}', "[DONE]"), fail_after=1
    )
    raw = json.dumps(streamed_body()).encode()
    post(TestClient(mounted_app()), raw)
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.DROPPED
    assert settled["charge"].estimated is True
    assert settled["charge"].charged_tokens == _estimate(raw, "abcd")


def test_reported_usage_is_kept_when_the_stream_drops_after_it(gw):  # S3
    gw.upstream.reply = stream_reply(_USAGE_FRAMES, fail_after=2)
    post(TestClient(mounted_app()), streamed_body())
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.DROPPED
    assert settled["charge"].estimated is False
    assert settled["charge"].charged_tokens == 49


def test_an_undecodable_stream_settles_dropped(gw):  # U9g
    undecodable = httpx.DecodingError("incorrect header check")
    gw.upstream.reply = stream_reply(
        sse('{"choices":[{"delta":{"content":"ab"}}]}', "[DONE]"),
        fail_after=1,
        error=undecodable,
    )
    answer = post(TestClient(mounted_app()), streamed_body())
    assert answer.status_code == 200  # the caller's stream just ends
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.DROPPED
    assert settled["charge"].estimated is True
    assert slots().in_use == 0


def test_an_unexpected_error_mid_stream_settles_failed(gw):  # U9g
    gw.upstream.reply = stream_reply(
        sse('{"choices":[{"delta":{"content":"ab"}}]}', "[DONE]"),
        fail_after=1,
        error=RuntimeError("boom"),
    )

    async def run() -> None:
        answer = await forward(streamed_body())
        with pytest.raises(RuntimeError):
            async for _ in answer.body_iterator:
                pass

    asyncio.run(run())
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.FAILED
    assert settled["charge"].estimated is True
    assert slots().in_use == 0


def test_settles_zero_when_soundai_refused_or_unreachable(gw):  # U9c
    client = TestClient(mounted_app())
    gw.upstream.reply = lambda r: httpx.Response(400, content=b"no")
    post(client, chat_body())
    gw.upstream.reply = lambda r: httpx.ConnectError("refused")
    post(client, chat_body())
    refused, unreachable = gw.metering.settles
    assert refused["status"] is AiUsageStatus.REFUSED_UPSTREAM
    assert refused["upstream_status"] == 400
    assert unreachable["status"] is AiUsageStatus.UNREACHABLE
    assert unreachable["upstream_status"] is None
    for settled in (refused, unreachable):
        assert settled["charge"] == NOTHING


def _session_that_fails(failure: BaseException) -> Any:
    @asynccontextmanager
    async def _session():
        if isinstance(failure, (ConnectionRefusedError, OSError)):
            raise failure  # at connect
        yield FakeDb(fails_with=failure)

    return _session


@pytest.mark.parametrize("failure", STORE_FAILURES, ids=STORE_FAILURE_IDS)
@pytest.mark.parametrize("streamed", [False, True], ids=["non-streamed", "streamed"])
def test_a_settle_that_fails_is_logged_and_the_answer_still_ends(
    gw, monkeypatch, failure, streamed
):  # U9e
    """The real `settle`, PostgreSQL down as the stack reports it."""
    monkeypatch.setattr(ai_quota, "settle", REAL_SETTLE)
    monkeypatch.setattr(ai_quota, "db_session", _session_that_fails(failure))
    logger = MagicMock()
    monkeypatch.setattr(ai_quota, "logger", logger)
    if streamed:
        gw.upstream.reply = stream_reply(_USAGE_FRAMES)
    answer = post(
        TestClient(mounted_app()), streamed_body() if streamed else chat_body()
    )
    assert answer.status_code == 200
    if streamed:
        assert answer.content == b"".join(_USAGE_FRAMES)
    assert "couldn't be settled" in str(logger.error.call_args_list)
    assert slots().in_use == 0


def _endings() -> list[tuple[str, Any, dict[str, Any]]]:
    return [
        ("answered", None, chat_body()),
        ("streamed", stream_reply(sse("[DONE]")), streamed_body()),
        ("refused upstream", lambda r: httpx.Response(400, content=b"no"), chat_body()),
        ("unreachable", lambda r: httpx.ConnectError("refused"), chat_body()),
        (
            "dropped",
            stream_reply(sse("{}", "[DONE]"), fail_after=1),
            streamed_body(),
        ),
        ("cut short", stream_reply(sse("{}")), streamed_body()),
    ]


@pytest.mark.parametrize(
    "name, reply, body", _endings(), ids=[e[0] for e in _endings()]
)
def test_settle_is_called_once_per_call(gw, name, reply, body):  # U9f
    if reply is not None:
        gw.upstream.reply = reply
    post(TestClient(mounted_app()), body)
    assert len(gw.metering.settles) == 1, name


# --- AC10: slots ------------------------------------------------------------------------


@pytest.mark.parametrize("limit", [1, 2])
def test_calls_past_the_slot_limit_get_429_busy(gw, monkeypatch, limit):  # U10
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_calls", limit)
    held = [slots().take() for _ in range(limit)]
    assert not any(isinstance(t, str) for t in held)
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 429
    assert answer.headers["retry-after"] == "30"
    assert answer.headers["x-reason"] == "ai-gateway-busy"
    assert gw.upstream.requests == [] and gw.metering.admits == []
    slots().free(held[0])
    assert post(TestClient(mounted_app()), chat_body()).status_code == 200


def _slot_endings() -> list[tuple[str, Any, dict[str, Any]]]:
    return [
        ("answered", None, chat_body()),
        ("refused upstream", lambda r: httpx.Response(400, content=b"no"), chat_body()),
        ("unreachable", lambda r: httpx.ConnectError("refused"), chat_body()),
        (
            "dropped",
            stream_reply(sse("{}", "[DONE]"), fail_after=1),
            streamed_body(),
        ),
        ("quota refused", "quota", chat_body()),
    ]


@pytest.mark.parametrize(
    "name, reply, body", _slot_endings(), ids=[e[0] for e in _slot_endings()]
)
def test_slot_is_freed_on_every_ending(gw, monkeypatch, name, reply, body):  # U10, S6
    held_during: list[bool] = []
    if reply == "quota":
        gw.metering.refusal = _refusal(resets_in=60)
        real_admit = gw.metering.admit

        async def watching_admit(**kwargs: Any) -> Any:
            held_during.append(slots().in_use == 1)
            return await real_admit(**kwargs)

        monkeypatch.setattr(ai_quota, "admit", watching_admit)
    else:
        answer = reply or gw.upstream.reply

        def watching(request: httpx.Request) -> Any:
            held_during.append(slots().in_use == 1)
            return answer(request)

        gw.upstream.reply = watching
    post(TestClient(mounted_app()), body)
    assert held_during == [True], f"{name}: the slot was not held during the call"
    assert slots().in_use == 0, f"{name}: the slot was not freed"


@pytest.mark.parametrize("when", ["mid-stream", "before the first chunk"])
@pytest.mark.parametrize("spec", ["2.3", "2.4"])
def test_slot_is_freed_and_settled_left_when_the_caller_disconnects(
    gw, spec, when
):  # U10, U9b (caller left)
    """Driven through the response's own ASGI call, as Starlette serves it.
    ASGI 2.3 reports the disconnect on `receive`, 2.4 by `send` raising
    OSError."""
    from starlette.requests import ClientDisconnect

    stream = Endless()
    gw.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )
    held_mid_stream: list[bool] = []

    async def run() -> tuple[int, bool]:
        gone = asyncio.Event()
        if when == "before the first chunk":
            gone.set()

        async def receive() -> dict[str, Any]:
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if spec == "2.4" and (
                when == "before the first chunk"
                or message["type"] == "http.response.body"
            ):
                raise OSError("connection reset by peer")
            await asyncio.sleep(0)
            if message["type"] != "http.response.body":
                return
            held_mid_stream.append(slots().in_use == 1)
            gone.set()
            await asyncio.sleep(10)  # cancelled by the disconnect

        answer = await forward(streamed_body())
        scope = {"type": "http", "asgi": {"spec_version": spec}, "headers": []}
        try:
            await answer(scope, receive, send)
        except (ClientDisconnect, OSError):
            pass
        return slots().in_use, stream.closed

    in_use, closed = asyncio.run(run())
    assert all(held_mid_stream), "the slot was not held while chunks were sent"
    assert in_use == 0, "the slot is still held after the caller left"
    assert closed, "SoundAI's stream is still open after the caller left"
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.LEFT
    assert settled["charge"].estimated is True


def test_a_caller_cancelled_mid_stream_is_still_settled(gw):  # U9b, U10
    """The full app stack (its middleware) cancels the task reading the body,
    so the cancellation lands inside the relay, under a cancelled scope that
    cancels every await after it: the settlement must be shielded from it."""
    import anyio

    stream = Endless()
    gw.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )

    async def run() -> None:
        answer = await forward(streamed_body())

        async def consume() -> None:
            async for _ in answer.body_iterator:
                pass

        async with anyio.create_task_group() as group:
            group.start_soon(consume)
            await asyncio.sleep(0.01)
            group.cancel_scope.cancel()

    asyncio.run(run())
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.LEFT
    assert slots().in_use == 0
    assert stream.closed


def test_a_slot_held_past_the_reclaim_is_taken_as_leaked(gw, monkeypatch):  # U10
    module = gateway_router_module()
    now = [1_000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    leaked = slots().take()
    assert not isinstance(leaked, str)
    now[0] += module.SLOT_LEAK_SECONDS - 1
    assert slots().take() == "ai-gateway-busy"
    now[0] += 2
    successor = slots().take()
    assert not isinstance(successor, str)
    slots().free(leaked)  # the leaked holder's late cleanup
    assert slots().take() == "ai-gateway-busy", "it must not free its successor's slot"


@pytest.mark.parametrize("refusal", ["401", "422", "busy", "quota"])
def test_refusals_take_no_slot_and_write_no_row(gw, refusal):  # S5
    client = TestClient(mounted_app())
    if refusal == "401":
        assert post(client, chat_body(), key=None).status_code == 401
    elif refusal == "422":
        assert post(client, chat_body(max_tokens=0)).status_code == 422
    elif refusal == "busy":
        held = slots().take()
        assert post(client, chat_body()).status_code == 429
        slots().free(held)
    else:
        gw.metering.refusal = _refusal(resets_in=60)
        assert post(client, chat_body()).status_code == 429
        gw.metering.refusal = None
        gw.metering.admits.clear()
    assert gw.metering.admits == [] and gw.metering.settles == []
    assert post(client, chat_body()).status_code == 200
    assert len(gw.metering.admits) == 1 and len(gw.metering.settles) == 1


# --- AC14: logs -------------------------------------------------------------------------


def test_logs_carry_outcome_but_no_key_text_or_user(gw, monkeypatch):  # U14
    logger = MagicMock()
    monkeypatch.setattr(gateway_router_module(), "logger", logger)
    client = TestClient(mounted_app())
    post(client, chat_body())
    gw.metering.refusal = _refusal(resets_in=60)
    post(client, chat_body())

    lines = [str(c) for c in logger.mock_calls]
    assert [
        line
        for line in lines
        if "answered" in line
        and "caller=observer" in line
        and "model=brainstorm-observer" in line
        and "status=200" in line
        and "seconds=" in line
        and "tokens=14" in line
    ], "no one line carries the outcome, caller, model, status, duration and tokens"
    assert [
        line for line in lines if "over quota" in line and "caller=observer" in line
    ]
    logged = " ".join(lines)
    for secret in (SOUNDAI_KEY, OBSERVER_KEY, BENCH_KEY, SECRET_TEXT, READER):
        assert secret not in logged


# --- AC15: the trial is gone -------------------------------------------------------------


def test_the_trial_route_and_settings_are_gone():  # U15
    from app.api import app

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.routers.soundai_trial")
    assert not [
        p for p in app.openapi()["paths"] if p.startswith("/admin/soundaiTrial")
    ]
    assert "soundai_trial_enabled" not in Settings.model_fields
    assert "soundai_trial_models" not in Settings.model_fields


# --- the reads' route order (AC12) --------------------------------------------------------


def test_user_ai_usage_is_not_answered_as_a_profile(gw, monkeypatch):  # U12b
    """On the real router order: `/user/aiUsage` reaches the usage handler,
    not the public `/user/{pubkey}` profile."""
    from app.schemas.schemas import AiUsageSummary

    summary = AsyncMock(
        return_value=AiUsageSummary(
            used_tokens=5,
            limit_tokens=None,
            window_seconds=2_592_000,
            resets_at=None,
            policy="Free",
        )
    )
    monkeypatch.setattr(ai_quota, "usage_summary", summary)
    # The aggregate router was built at import with the gateway off: rebuild
    # it as app.api would with the gateway on.
    import app.routers.router as router_module

    reloaded = importlib.reload(router_module)
    try:
        app = FastAPI()
        app.include_router(reloaded.router)

        async def _as(request: Request) -> None:
            request.state.jwt_data = JWTData(nostr_pubkey=READER)

        async def _db():
            yield FakeDb()

        app.dependency_overrides[verify_token] = _as
        app.dependency_overrides[get_db] = _db
        answer = TestClient(app).get("/user/aiUsage")
        assert answer.status_code == 200
        assert answer.json()["data"]["used_tokens"] == 5
        summary.assert_awaited_once()
    finally:
        monkeypatch.setattr(settings, "ai_gateway_enabled", False)
        importlib.reload(router_module)


# --- The call's deadline (audit 2): a live call never outlasts the reclaim ------------------


def test_the_reclaim_is_past_the_deadline():  # U10
    module = gateway_router_module()
    assert module.SLOT_LEAK_SECONDS > module.CALL_DEADLINE_SECONDS


def _short_deadline(monkeypatch) -> None:
    monkeypatch.setattr(gateway_router_module(), "CALL_DEADLINE_SECONDS", 0.05)


def test_a_stream_past_the_deadline_ends_and_settles_dropped(gw, monkeypatch):  # U10
    _short_deadline(monkeypatch)
    stream = Endless()
    gw.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )

    async def run() -> int:
        answer = await forward(streamed_body())
        return sum([1 async for _ in answer.body_iterator])

    assert asyncio.run(run()) > 0, "chunks before the deadline still reach the caller"
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.DROPPED
    assert settled["charge"].estimated is True
    assert slots().in_use == 0 and stream.closed


def test_a_body_past_the_deadline_is_a_502_settled_dropped(gw, monkeypatch):  # U8c
    _short_deadline(monkeypatch)
    stream = Endless()
    gw.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "application/json"}, stream=stream
    )
    answer = asyncio.run(forward(chat_body()))
    assert answer.status_code == 502
    assert answer.headers["X-Reason"] == "soundai-unreachable"
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.DROPPED
    assert slots().in_use == 0 and stream.closed


def test_no_answer_by_the_deadline_is_unreachable(gw, monkeypatch):  # U8
    _short_deadline(monkeypatch)

    async def never(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    fake = httpx.AsyncClient(transport=httpx.MockTransport(never))
    from app.routers.ai_gateway import client as soundai_client

    monkeypatch.setattr(soundai_client, "get_client", lambda: fake)
    answer = asyncio.run(forward(chat_body()))
    assert answer.status_code == 502
    [settled] = gw.metering.settles
    assert settled["status"] is AiUsageStatus.UNREACHABLE
    assert settled["charge"].charged_tokens == 0
    assert slots().in_use == 0


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
def test_a_caller_that_stops_reading_is_cut_off_at_the_deadline(
    gw, monkeypatch, spec
):  # U10 (audit, 2026-12-15)
    """A send held by a caller that stopped reading is inside the deadline: the
    call settles `dropped` and frees its slot then, long before the reclaim."""
    module = gateway_router_module()
    monkeypatch.setattr(module, "CALL_DEADLINE_SECONDS", 0.2)
    monkeypatch.setattr(module, "SLOT_LEAK_SECONDS", 30)
    stream = Endless()
    gw.upstream.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )

    async def run() -> tuple[list[Any], int, float]:
        never = asyncio.Event()

        async def receive() -> dict[str, Any]:
            await never.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.body":
                await asyncio.sleep(30)  # not reading: the socket's buffer is full

        answer = await forward(streamed_body())
        scope = {"type": "http", "asgi": {"spec_version": spec}, "headers": []}
        task = asyncio.create_task(answer(scope, receive, send))
        started = asyncio.get_running_loop().time()
        await asyncio.wait_for(task, 5)
        took = asyncio.get_running_loop().time() - started
        return [s["status"] for s in gw.metering.settles], slots().in_use, took

    settled, in_use, took = asyncio.run(run())
    assert settled == [AiUsageStatus.DROPPED]
    assert in_use == 0 and stream.closed
    assert took < 2, "the call outlived its deadline"


def test_a_client_gone_mid_body_is_a_quiet_400(gw):  # audit, 2026-12-15
    """Hung up before the body was whole: a 400 nobody reads, nothing sent."""
    app = mounted_app()

    async def run() -> list[dict[str, Any]]:
        sent: list[dict[str, Any]] = []
        parts = [
            {"type": "http.request", "body": b'{"model":', "more_body": True},
            {"type": "http.disconnect"},
        ]

        async def receive() -> dict[str, Any]:
            return parts.pop(0)

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": CHAT,
            "raw_path": CHAT.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"authorization", f"Bearer {OBSERVER_KEY}".encode()),
                (b"content-type", b"application/json"),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("test", 80),
        }
        await app(scope, receive, send)
        return sent

    [start, *_] = asyncio.run(run())
    assert start["type"] == "http.response.start" and start["status"] == 400
    assert gw.upstream.requests == [] and gw.metering.settles == []
