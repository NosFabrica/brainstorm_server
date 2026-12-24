"""Fakes shared by the AI gateway's tests (stories/ai-gateway/1): SoundAI as an
httpx transport, streamed bodies, a metering recorder, and the exceptions the
stack really raises when PostgreSQL is out of reach."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import sqlalchemy.exc
from fastapi import HTTPException

from app.db_models import AiAdmission
from app.services import ai_quota
from tests.limiter_script import RunsLimiterScript

SOUNDAI_KEY = "sk-soundai-test-key-0001"
BASE = "https://soundai.test.example/v1"
OBSERVER_KEY = "obs-" + "k" * 40
BENCH_KEY = "bench-" + "q" * 40
CALLER_KEYS = f"observer:{OBSERVER_KEY},bench:{BENCH_KEY}"
READER = "c" * 64
ADMIN = "a" * 64
STRANGER = "b" * 64
SECRET_TEXT = "the reader's private question about lunch"
CHAT = "/ai/v1/chat/completions"
MODELS = "/ai/v1/models"

_DROP = object()


def chat_body(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "brainstorm-observer",
        "messages": [{"role": "user", "content": SECRET_TEXT}],
        "user": READER,
        "max_tokens": 50,
    }
    body.update(changes)
    return {k: v for k, v in body.items() if v is not _DROP}


def streamed_body(**changes: Any) -> dict[str, Any]:
    return chat_body(stream=True, stream_options={"include_usage": True}, **changes)


class Upstream:
    """A fake SoundAI: records what it receives, answers with `reply`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[bytes] = []
        self.reply: Any = lambda request: httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "id": "chatcmpl-1",
                "choices": [{"message": {"content": "ready"}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3},
            },
        )

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.bodies.append(await request.aread())
        reply = self.reply(request)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class Chunks(httpx.AsyncByteStream):
    """A streamed body that records how far it has been read; `fail_after`
    raises `error` (a transport error by default) after that many chunks."""

    def __init__(
        self,
        chunks: list[bytes],
        fail_after: int | None = None,
        error: BaseException | None = None,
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


class Endless(httpx.AsyncByteStream):
    """A stream SoundAI never finishes; records whether it was closed."""

    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            await asyncio.sleep(0)
            yield b'data: {"choices":[{"delta":{"content":"tok"}}]}\n\n'

    async def aclose(self) -> None:
        self.closed = True


def sse(*frames: str) -> list[bytes]:
    return [f"data: {frame}\n\n".encode() for frame in frames]


def stream_reply(chunks: list[bytes], **kwargs: Any) -> Any:
    return lambda r: httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        stream=Chunks(chunks, **kwargs),
    )


class Metering:
    """Stands in for `ai_quota.admit` / `settle`: records each, admits as
    `admission` unless `refusal` is set."""

    def __init__(self) -> None:
        self.admits: list[dict[str, Any]] = []
        self.settles: list[dict[str, Any]] = []
        self.refusal: BaseException | None = None
        self.admission = AiAdmission.UNDER_LIMIT
        self.admitted_returned = 0

    async def admit(self, **kwargs: Any) -> ai_quota.Admitted:
        self.admits.append(kwargs)
        if self.refusal is not None:
            raise self.refusal
        self.admitted_returned += 1
        return ai_quota.Admitted(usage_id=len(self.admits), admission=self.admission)

    async def settle(self, usage_id: int, **kwargs: Any) -> None:
        # Yields first, as the real one's database write does: a settle left
        # unshielded from a leaving caller's cancellation never records.
        await asyncio.sleep(0)
        self.settles.append({"usage_id": usage_id, **kwargs})


# What the stack raises when PostgreSQL can't be used: asyncpg's connect
# errors arrive unwrapped; `execute_db_statement` turns a SQLAlchemyError into
# a 500; a pool timeout is SQLAlchemy's TimeoutError.
STORE_FAILURES = [
    ConnectionRefusedError(111, "Connect call failed ('10.0.0.5', 5432)"),
    OSError(101, "Network is unreachable"),
    HTTPException(status_code=500, detail="OperationalError('server closed')"),
    sqlalchemy.exc.TimeoutError("QueuePool limit of size 5 overflow 10 reached"),
    sqlalchemy.exc.OperationalError(
        "SELECT 1", {}, Exception("server closed the connection unexpectedly")
    ),
]
STORE_FAILURE_IDS = [
    "ConnectionRefusedError at connect",
    "OSError",
    "HTTPException 500 from execute_db_statement",
    "sqlalchemy TimeoutError (pool)",
    "OperationalError",
]


class FakeDb:
    """A session whose statements raise `fails_with` (if set); records commits."""

    def __init__(self, fails_with: BaseException | None = None) -> None:
        self.fails_with = fails_with
        self.commits = 0
        self.added: list[Any] = []

    async def execute(self, statement: Any) -> Any:
        if self.fails_with is not None:
            raise self.fails_with
        raise AssertionError("FakeDb runs no SQL: patch the repo function")

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        pass


def fake_db_session(db: FakeDb) -> Any:
    @asynccontextmanager
    async def _session() -> AsyncIterator[FakeDb]:
        yield db

    return _session


READER_CHAT = "/user/ai/v1/chat/completions"
READER_MODELS = "/user/ai/v1/models"


class FakeRedis(RunsLimiterScript):
    """The rate limiter's Redis: INCR/EXPIRE/TTL over a dict. `down` names
    what every command raises instead: "ConnectionError" (redis.asyncio's,
    when the server is gone) or "OSError"."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.ttls: dict[str, int] = {}
        self.down: str | None = None

    def _check(self) -> None:
        if self.down == "OSError":
            raise OSError(111, "Connection refused")
        if self.down:
            import redis.exceptions

            raise redis.exceptions.ConnectionError("Error 111 connecting")

    async def incr(self, key: str) -> int:
        self._check()
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, seconds: int) -> bool:
        self._check()
        self.ttls[key] = seconds
        return True

    async def ttl(self, key: str) -> int:
        self._check()
        return self.ttls.get(key, -1)
