"""The SoundAI trial route (stories/soundai-trial/1; handles from its test plan).

SoundAI is faked with httpx.MockTransport; the routes are mounted on a fresh
app, never app.api's. Nothing here reaches the network. The trial's modules are
imported inside each test, so a missing one fails that test alone.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.database import get_db
from app.utils.api_validators import verify_token
from app.utils.auth.auth_models import JWTData
from tests.route_table import routes_of

KEY = "sk-trial-test-key-0001"
BASE = "https://soundai.test.example/v1"
ADMIN = "a" * 64
STRANGER = "b" * 64
USER = "c" * 64
TRIAL = "/admin/soundaiTrial"
CHAT = f"{TRIAL}/v1/chat/completions"
MODELS = f"{TRIAL}/v1/models"
SECRET_TEXT = "the reader's private question about lunch"


def chat_body(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "brainstorm-observer",
        "messages": [{"role": "user", "content": SECRET_TEXT}],
        "user": USER,
        "max_tokens": 50,
    }
    body.update(changes)
    return {k: v for k, v in body.items() if v is not _DROP}


_DROP = object()
_REPEATED_MODEL = (
    '{"model": "gpt-5", "messages": [{"role": "user", "content": "hi"}], '
    f'"user": "{USER}", "max_tokens": 5, "model": "brainstorm-observer"}}'
)


class Upstream:
    """A fake SoundAI: records what it receives, answers with `reply`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[bytes] = []
        self.reply: Any = lambda request: httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"id": "chatcmpl-1", "choices": [{"message": {"content": "ready"}}]},
        )

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.bodies.append(await request.aread())
        reply = self.reply(request)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Chunks(httpx.AsyncByteStream):
    """A streamed body that records how far it has been read; `fail_after`
    raises a transport error after that many chunks."""

    def __init__(
        self,
        chunks: list[bytes],
        fail_after: int | None = None,
        error: Exception | None = None,
    ) -> None:
        self.chunks = chunks
        self.fail_after = fail_after
        self.error = error or httpx.ReadError("dropped")
        self.pulled = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for i, chunk in enumerate(self.chunks):
            if self.fail_after is not None and i == self.fail_after:
                raise self.error
            self.pulled += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def trial(monkeypatch):
    """The trial on, SoundAI faked, a fresh slot, ADMIN on the whitelist."""
    monkeypatch.setattr(settings, "soundai_trial_enabled", True, raising=False)
    monkeypatch.setattr(settings, "soundai_base_url", BASE, raising=False)
    monkeypatch.setattr(settings, "soundai_observer_key", KEY, raising=False)
    monkeypatch.setattr(
        settings, "soundai_trial_models", "brainstorm-observer", raising=False
    )
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr(
        "app.routers.admin.router.get_whitelisted_pubkeys", lambda: {ADMIN}
    )
    from app.routers.soundai_trial import client as soundai_client
    from app.routers.soundai_trial import router as trial_router

    upstream = Upstream()
    fake = httpx.AsyncClient(transport=httpx.MockTransport(upstream.handle))
    monkeypatch.setattr(soundai_client, "get_client", lambda: fake)
    monkeypatch.setattr(trial_router, "slot", trial_router.Slot())
    return upstream


class FakeSession:
    """Stands in for the request's database session; records `close()`."""

    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


def mounted_app(
    as_pubkey: str | None = ADMIN, real_token_check: bool = False
) -> FastAPI:
    from app.routers.soundai_trial import include_soundai_trial_router

    target = APIRouter()
    include_soundai_trial_router(target)
    app = FastAPI()
    app.include_router(target)

    session = FakeSession()
    app.state.fake_session = session

    async def _db():
        yield session

    app.dependency_overrides[get_db] = _db
    if not real_token_check:

        async def _as(request: Request) -> None:
            request.state.jwt_data = JWTData(nostr_pubkey=as_pubkey or "")

        app.dependency_overrides[verify_token] = _as
    return app


def post(
    client: TestClient, body: Any, headers: dict[str, str] | None = None
) -> httpx.Response:
    raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
    return client.post(
        CHAT,
        content=raw,
        headers={"Content-Type": "application/json", **(headers or {})},
    )


# --- AC1: off by default ------------------------------------------------------------


def test_off_by_default_the_app_serves_no_trial_route():  # U1
    from app.api import app

    paths = [getattr(r, "path", "") for r in routes_of(app)]
    assert not [p for p in paths if p.startswith(TRIAL)]
    assert not [p for p in app.openapi()["paths"] if p.startswith(TRIAL)]
    assert TestClient(app).get(MODELS).status_code == 404


def test_include_mounts_nothing_when_off_and_both_routes_when_on(monkeypatch):  # U1b
    from app.routers.soundai_trial import include_soundai_trial_router

    monkeypatch.setattr(settings, "soundai_trial_enabled", False, raising=False)
    off = APIRouter()
    include_soundai_trial_router(off)
    assert routes_of(off) == []

    monkeypatch.setattr(settings, "soundai_trial_enabled", True, raising=False)
    on = APIRouter()
    include_soundai_trial_router(on)
    assert sorted(r.path for r in routes_of(on)) == [CHAT, MODELS]


def test_settings_load_without_soundai_values_when_off():  # U1c (sentinel)
    loaded = Settings(soundai_trial_enabled=False)
    assert loaded.soundai_trial_enabled is False


# --- AC2: on needs a key and an https URL -------------------------------------------


@pytest.mark.parametrize(
    "key", ["", "   ", "sk-clé"], ids=["missing", "whitespace", "not ASCII"]
)
def test_on_needs_a_key(key):  # U2
    with pytest.raises(ValidationError) as refused:
        Settings(soundai_trial_enabled=True, soundai_observer_key=key)
    assert "SOUNDAI_OBSERVER_KEY" in str(refused.value)


@pytest.mark.parametrize(
    "url",
    ["http://soundai.test.example/v1", "soundai.test.example/v1", "https:///v1"],
    ids=["http", "no scheme", "no host"],
)
def test_on_needs_an_https_base_url(url):  # U2b
    with pytest.raises(ValidationError) as refused:
        Settings(
            soundai_trial_enabled=True, soundai_observer_key=KEY, soundai_base_url=url
        )
    assert "SOUNDAI_BASE_URL" in str(refused.value)
    assert KEY not in str(refused.value)


def test_key_is_not_in_the_settings_repr():  # U2c
    loaded = Settings(soundai_trial_enabled=True, soundai_observer_key=KEY)
    assert loaded.soundai_observer_key == KEY
    assert KEY not in repr(loaded)


# --- AC3: admins only -----------------------------------------------------------------


@pytest.mark.parametrize(
    "header", [None, "Bearer garbage"], ids=["no header", "bad token"]
)
def test_no_or_bad_token_is_refused_before_anything_is_sent(trial, header):  # U3
    client = TestClient(mounted_app(real_token_check=True))
    headers = {"Authorization": header} if header else {}
    assert client.get(MODELS, headers=headers).status_code == 401
    assert post(client, chat_body(), headers=headers).status_code == 401
    assert trial.requests == []


def test_signed_in_non_admin_gets_403(trial):  # U3b
    client = TestClient(mounted_app(as_pubkey=STRANGER))
    assert client.get(MODELS).status_code == 403
    assert post(client, chat_body()).status_code == 403
    assert trial.requests == []


def test_admin_disabled_gets_403_even_for_a_whitelisted_admin(
    trial, monkeypatch
):  # U3c
    monkeypatch.setattr(settings, "admin_enabled", False)
    client = TestClient(mounted_app())
    assert client.get(MODELS).status_code == 403
    assert post(client, chat_body()).status_code == 403
    assert trial.requests == []


# --- AC4: the model list passes through ---------------------------------------------------


def test_models_passes_status_body_and_content_type_through(trial):  # U4
    listing = {"data": [{"id": "brainstorm-observer"}]}
    trial.reply = lambda r: httpx.Response(200, json=listing)
    client = TestClient(mounted_app())
    answer = client.get(MODELS)
    assert answer.status_code == 200
    assert answer.json() == listing
    assert answer.headers["content-type"] == "application/json"
    sent = trial.requests[0]
    assert sent.method == "GET" and str(sent.url) == f"{BASE}/models"
    assert sent.headers["authorization"] == f"Bearer {KEY}"

    trial.reply = lambda r: httpx.Response(
        401, headers={"content-type": "text/plain"}, content=b"key switched off"
    )
    refused = client.get(MODELS)
    assert refused.status_code == 401
    assert refused.content == b"key switched off"
    assert refused.headers["content-type"].startswith("text/plain")


# --- AC5: SoundAI's rules are checked here first --------------------------------------


@pytest.mark.parametrize(
    "body, rule",
    [
        (b"{not json", "JSON"),
        (b"[" * 100_000, "JSON"),  # nested past Python's recursion limit
        ([chat_body()], "JSON object"),
        (chat_body(model="gpt-5"), "model"),
        (chat_body(model=["brainstorm-observer"]), "model"),
        (chat_body(user=_DROP), "user"),
        (chat_body(user="c" * 63), "user"),
        (chat_body(user="z" * 64), "user"),
        (chat_body(user="C" * 64), "user"),  # S3
        (chat_body(max_tokens=_DROP), "max_tokens"),
        (chat_body(max_tokens=0), "max_tokens"),
        (chat_body(max_tokens=32_001), "max_tokens"),
        (chat_body(max_tokens="100"), "max_tokens"),
        (chat_body(max_tokens=1.5), "max_tokens"),
        (chat_body(max_tokens=True), "max_tokens"),  # S2
        (chat_body(messages=_DROP), "messages"),
        (chat_body(messages=[]), "messages"),
        (chat_body(messages="hi"), "messages"),
        (chat_body(reasoning_effort="high"), "reasoning_effort"),
        # checked on the last "model", forwarded with both: refused instead
        (_REPEATED_MODEL, "repeat"),
    ],
)
def test_invalid_chat_body_is_a_422_and_nothing_is_sent(trial, body, rule):  # U5
    answer = post(TestClient(mounted_app()), body)
    assert answer.status_code == 422
    assert rule in answer.json()["detail"]
    assert USER not in answer.text
    assert trial.requests == []


@pytest.mark.parametrize("max_tokens", [1, 32_000])
def test_max_tokens_boundaries_accepted(trial, max_tokens):  # U5b
    assert (
        post(TestClient(mounted_app()), chat_body(max_tokens=max_tokens)).status_code
        == 200
    )


def test_models_setting_is_comma_separated(trial, monkeypatch):  # U5b
    monkeypatch.setattr(settings, "soundai_trial_models", "a, b", raising=False)
    client = TestClient(mounted_app())
    assert post(client, chat_body(model="a")).status_code == 200
    assert post(client, chat_body(model="b")).status_code == 200
    assert post(client, chat_body(model="brainstorm-observer")).status_code == 422


# --- AC6: a valid call is forwarded as sent -----------------------------------------------


def test_valid_call_is_forwarded_as_sent_with_the_servers_key(trial):  # U6
    raw = (
        b'{"max_tokens":50,  "user":"'
        + USER.encode()
        + b'","model":"brainstorm-observer",'
        b'"messages":[{"role":"user","content":"hi"}],"stream":false}'
    )
    assert post(TestClient(mounted_app()), raw).status_code == 200
    sent = trial.requests[0]
    assert str(sent.url) == f"{BASE}/chat/completions"
    assert trial.bodies[0] == raw
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.headers["content-type"] == "application/json"
    # Uncompressed, so no proxy holds tokens back to fill a gzip block.
    assert sent.headers["accept-encoding"] == "identity"


def test_db_session_is_closed_before_soundai_is_called(trial):  # S8
    """The sign-in check's session would otherwise stay checked out, idle in
    a transaction, for the whole streamed answer."""
    app = mounted_app()
    session = app.state.fake_session
    answer_as_default = trial.reply
    closed_when_sent: list[bool] = []

    def watching(request: httpx.Request) -> Any:
        closed_when_sent.append(session.closed)
        return answer_as_default(request)

    trial.reply = watching
    assert post(TestClient(app), chat_body()).status_code == 200
    assert closed_when_sent == [True]


def test_callers_authorization_and_headers_are_not_forwarded(trial):  # S1
    headers = {
        "Authorization": "Bearer the-admins-own-jwt",
        "Cookie": "session=the-admins-cookie",
        "X-Forwarded-For": "203.0.113.7",
    }
    assert (
        post(TestClient(mounted_app()), chat_body(), headers=headers).status_code == 200
    )
    sent = trial.requests[0]
    assert sent.headers.get_list("authorization") == [f"Bearer {KEY}"]
    forwarded = " ".join(f"{k}: {v}" for k, v in sent.headers.items())
    for value in headers.values():
        assert value not in forwarded


def test_non_streamed_answer_passes_through(trial):  # U6b
    trial.reply = lambda r: httpx.Response(
        200, headers={"content-type": "application/json"}, content=b'{"choices":[]}'
    )
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 200
    assert answer.content == b'{"choices":[]}'
    assert answer.headers["content-type"] == "application/json"


def test_answers_are_not_wrapped_in_the_success_envelope(trial):  # S5
    answer = post(TestClient(mounted_app()), chat_body())
    assert set(answer.json()) == {"id", "choices"}


def test_stream_is_passed_through_chunk_by_chunk(trial):  # U6c
    from app.routers.soundai_trial import router as trial_router

    frames = [b'data: {"a":1}\n\n', b'data: {"a":2}\n\n', b"data: [DONE]\n\n"]
    stream = Chunks(frames)
    trial.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )

    async def run() -> list[bytes]:
        answer = await trial_router.forward_chat(
            json.dumps(chat_body(stream=True)).encode(), "brainstorm-observer"
        )
        assert answer.headers["content-type"] == "text/event-stream"
        body = answer.body_iterator
        first = await body.__anext__()
        assert (
            stream.pulled == 1
        ), "the first chunk must leave before the second is read"
        rest = [chunk async for chunk in body]
        return [first, *rest]

    assert asyncio.run(run()) == frames


# --- AC7: SoundAI's errors pass through; unreachable is a 502 -------------------------------


@pytest.mark.parametrize("status", [400, 403, 429, 500])
def test_upstream_error_passes_through(trial, status):  # U7
    trial.reply = lambda r: httpx.Response(
        status, headers={"content-type": "application/json"}, content=b'{"error":"no"}'
    )
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == status
    assert answer.content == b'{"error":"no"}'
    assert answer.headers["content-type"] == "application/json"


def test_soundais_retry_after_passes_through(trial):  # U7
    trial.reply = lambda r: httpx.Response(
        429, headers={"retry-after": "7"}, content=b'{"error":"busy"}'
    )
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 429
    assert answer.headers["retry-after"] == "7"


def _corrupt(status: int) -> Any:
    return lambda r: httpx.Response(
        status,
        headers={"content-encoding": "gzip", "content-type": "application/json"},
        content=b"this is not gzip",
    )


def test_an_undecodable_answer_is_a_502(trial):  # U7b
    trial.reply = _corrupt(200)
    client = TestClient(mounted_app())
    assert client.get(MODELS).status_code == 502
    trial.reply = _corrupt(500)
    answer = post(client, chat_body())
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"


def test_an_undecodable_stream_is_logged_as_dropped(trial, monkeypatch):  # U7b
    from app.routers.soundai_trial import router as trial_router

    logger = MagicMock()
    monkeypatch.setattr(trial_router, "logger", logger)
    undecodable = httpx.DecodingError("incorrect header check")
    trial.reply = lambda r: httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        stream=Chunks([b"a", b"b"], fail_after=1, error=undecodable),
    )
    post(TestClient(mounted_app()), chat_body(stream=True))
    assert "dropped by SoundAI" in str(logger.mock_calls)
    assert trial_router.slot.take() is not None


def _error_body_stalls(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        500,
        headers={"content-type": "text/plain"},
        stream=Chunks([b"half"], fail_after=0),
    )


@pytest.mark.parametrize(
    "reply",
    [
        lambda r: httpx.ConnectError("refused: 10.0.0.1 secret detail"),
        lambda r: httpx.ConnectTimeout("connect timed out: secret detail"),
        lambda r: httpx.ReadTimeout("no headers in time: secret detail"),
        _error_body_stalls,
    ],
    ids=[
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout before headers",
        "error body stalls",
    ],
)
def test_unreachable_soundai_is_a_502(trial, reply):  # U7b
    trial.reply = reply
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"
    assert "secret detail" not in answer.text


def test_unreachable_models_is_a_502(trial):  # U7b, the list's half
    trial.reply = lambda r: httpx.ConnectError("refused")
    answer = TestClient(mounted_app()).get(MODELS)
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"


# --- AC8: one chat call at a time -----------------------------------------------------------


def test_second_call_while_one_runs_gets_429(trial):  # U8
    from app.routers.soundai_trial import router as trial_router

    held = trial_router.slot.take()
    assert held is not None
    answer = post(TestClient(mounted_app()), chat_body())
    assert answer.status_code == 429
    assert answer.headers["retry-after"] == "30"
    # Told apart from SoundAI's own 429, whose Retry-After passes through.
    assert answer.headers["x-reason"] == "soundai-trial-busy"
    assert trial.requests == []


def _endings():
    def streamed(r):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Chunks([b"a", b"b"]),
        )

    def dropped(r):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Chunks([b"a", b"b"], fail_after=1),
        )

    return [
        ("streamed to the end", streamed),
        ("non-streamed", None),
        ("upstream error", lambda r: httpx.Response(400, content=b"no")),
        ("unreachable", lambda r: httpx.ConnectError("refused")),
        ("upstream drops mid-stream", dropped),
    ]


@pytest.mark.parametrize("name, reply", _endings(), ids=[e[0] for e in _endings()])
def test_slot_is_freed_when_the_call_ends(trial, name, reply):  # U8b
    from app.routers.soundai_trial import router as trial_router

    answer = reply or trial.reply
    held_during: list[bool] = []

    def watching(request: httpx.Request) -> Any:
        probe = trial_router.slot.take()  # None while the call holds the slot
        held_during.append(probe is None)
        if probe is not None:
            trial_router.slot.free(probe)
        return answer(request)

    trial.reply = watching
    client = TestClient(mounted_app())
    post(client, chat_body())
    assert held_during == [True], f"{name}: the slot was not held during the call"
    assert trial_router.slot.take() is not None, f"{name}: the slot was not freed"


class Endless(httpx.AsyncByteStream):
    """A stream SoundAI never finishes; records whether it was closed."""

    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            await asyncio.sleep(0)
            yield b"data: tok\n\n"

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("when", ["mid-stream", "before the first chunk"])
@pytest.mark.parametrize("spec", ["2.3", "2.4"])
def test_slot_is_freed_when_the_caller_disconnects(  # U8b
    trial, monkeypatch, spec, when
):
    """Driven through the response's own ASGI call, as Starlette serves it:
    it never closes the body iterator itself. ASGI 2.3 reports the disconnect
    on `receive`, 2.4 by `send` raising OSError. Mid-stream: the caller leaves
    while a chunk is being sent (a slow socket). Before the first chunk: the
    caller was already gone when SoundAI's headers came (a client that timed
    out on a long prompt), so the body is never started."""
    from starlette.requests import ClientDisconnect

    from app.routers.soundai_trial import router as trial_router

    logger = MagicMock()
    monkeypatch.setattr(trial_router, "logger", logger)
    stream = Endless()
    trial.reply = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )
    held_mid_stream: list[bool] = []

    async def run() -> tuple[bool, bool]:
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
            await asyncio.sleep(0)  # a real send yields to the loop
            if message["type"] != "http.response.body":
                return
            probe = trial_router.slot.take()  # None while the call holds it
            held_mid_stream.append(probe is None)
            if probe is not None:
                trial_router.slot.free(probe)
            gone.set()
            await asyncio.sleep(10)  # cancelled by the disconnect

        answer = await trial_router.forward_chat(
            json.dumps(chat_body(stream=True)).encode(), "brainstorm-observer"
        )
        scope = {"type": "http", "asgi": {"spec_version": spec}, "headers": []}
        try:
            await answer(scope, receive, send)
        except ClientDisconnect:
            pass
        # Checked before asyncio.run's shutdown closes leftover generators.
        return trial_router.slot.take() is not None, stream.closed

    freed, closed = asyncio.run(run())
    assert all(held_mid_stream), "the slot was not held while chunks were sent"
    assert freed, "the slot is still held after the caller left"
    assert closed, "SoundAI's stream is still open after the caller left"
    assert "left by the caller" in str(logger.mock_calls)


def test_an_unexpected_error_mid_stream_is_logged_as_failed(trial, monkeypatch):
    from app.routers.soundai_trial import router as trial_router

    logger = MagicMock()
    monkeypatch.setattr(trial_router, "logger", logger)
    trial.reply = lambda r: httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        stream=Chunks([b"a", b"b"], fail_after=1, error=RuntimeError("boom")),
    )

    async def run() -> None:
        answer = await trial_router.forward_chat(
            json.dumps(chat_body(stream=True)).encode(), "brainstorm-observer"
        )
        with pytest.raises(RuntimeError):
            async for _ in answer.body_iterator:
                pass

    asyncio.run(run())
    logged = str(logger.mock_calls)
    assert "failed" in logged and "left by the caller" not in logged
    assert trial_router.slot.take() is not None


def test_slot_older_than_15_minutes_is_taken_as_leaked(trial, monkeypatch):  # U8c
    from app.routers.soundai_trial import router as trial_router

    now = [1_000.0]
    monkeypatch.setattr(trial_router.time, "monotonic", lambda: now[0])
    leaked = trial_router.slot.take()
    assert leaked is not None
    now[0] += 899
    assert trial_router.slot.take() is None
    now[0] += 2
    successor = trial_router.slot.take()
    assert successor is not None
    trial_router.slot.free(leaked)  # the leaked holder's late cleanup
    assert trial_router.slot.take() is None, "it must not free its successor's slot"


def test_models_is_not_limited_by_the_slot(trial):  # U8d
    from app.routers.soundai_trial import router as trial_router

    assert trial_router.slot.take() is not None
    trial.reply = lambda r: httpx.Response(200, json={"data": []})
    assert TestClient(mounted_app()).get(MODELS).status_code == 200


def test_refused_calls_do_not_take_the_slot(trial):  # S4
    from app.routers.soundai_trial import router as trial_router

    assert post(TestClient(mounted_app()), chat_body(max_tokens=0)).status_code == 422
    assert (
        post(TestClient(mounted_app(as_pubkey=STRANGER)), chat_body()).status_code
        == 403
    )
    assert post(TestClient(mounted_app()), chat_body()).status_code == 200

    assert trial_router.slot.take() is not None
    assert post(TestClient(mounted_app()), chat_body(max_tokens=0)).status_code == 422


# --- AC9: nothing secret in the logs -----------------------------------------------------------


def test_logs_carry_outcome_but_no_key_text_or_user(trial, monkeypatch):  # U9
    from app.routers.soundai_trial import router as trial_router

    logger = MagicMock()
    monkeypatch.setattr(trial_router, "logger", logger)
    client = TestClient(mounted_app())
    post(client, chat_body())
    trial.reply = lambda r: httpx.Response(500, content=b"boom")
    post(client, chat_body())

    lines = [str(c) for c in logger.mock_calls]
    for status in ("status=200", "status=500"):
        assert [
            line
            for line in lines
            if "model=brainstorm-observer" in line
            and status in line
            and "seconds=" in line
        ], f"no one line carries the model, {status} and the duration"
    logged = " ".join(lines)
    for secret in (KEY, SECRET_TEXT, USER):
        assert secret not in logged


# --- S6: the trial prefix and /admin don't shadow each other --------------------------------


def test_trial_prefix_and_admin_router_both_answer(trial):  # S6
    from app.routers.admin.router import router as admin_router
    from app.routers.soundai_trial import include_soundai_trial_router

    target = APIRouter()
    include_soundai_trial_router(target)
    target.include_router(admin_router, prefix="/admin")
    app = FastAPI()
    app.include_router(target)

    async def _as(request: Request) -> None:
        request.state.jwt_data = JWTData(nostr_pubkey=ADMIN)

    app.dependency_overrides[verify_token] = _as
    trial.reply = lambda r: httpx.Response(200, json={"data": []})
    assert TestClient(app).get(MODELS).json() == {"data": []}
    served = {getattr(r, "path", "") for r in routes_of(app)}
    for route in routes_of(admin_router):
        assert "/admin" + route.path in served


def test_a_gzipped_answer_reaches_the_caller_decoded(trial):  # S7
    import gzip

    frames = b'data: {"a":1}\n\ndata: [DONE]\n\n'
    trial.reply = lambda r: httpx.Response(
        200,
        headers={"content-type": "text/event-stream", "content-encoding": "gzip"},
        stream=Chunks([gzip.compress(frames)]),
    )
    answer = post(TestClient(mounted_app()), chat_body(stream=True))
    assert answer.status_code == 200
    assert answer.content == frames
