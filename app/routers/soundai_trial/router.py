"""The trial's two routes: SoundAI's model list, and chat completions checked
against SoundAI's rules, then forwarded as sent, one call at a time.

Answers are SoundAI's own shapes, unwrapped (the admin surface's raw-shape
exception). Nothing here logs the key, a message's text or the `user` value.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

import anyio
import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession
from starlette.types import Receive, Scope, Send

from app.core.config import settings
from app.core.database import get_db
from app.core.loggr import loggr
from app.routers.soundai_trial import client as soundai

logger = loggr.get_logger(__name__)

router = APIRouter()

# SoundAI's own limit on one answer.
MAX_TOKENS = 32_000
# Plain OpenAI chat fields: the ones SoundAI takes and a benchmark needs.
ALLOWED_FIELDS = frozenset(
    {
        "model",
        "messages",
        "user",
        "max_tokens",
        "stream",
        "stream_options",
        "temperature",
        "top_p",
        "stop",
    }
)
_PUBKEY_HEX = re.compile(r"[0-9a-f]{64}")
# A slot held this long is taken as leaked: the backstop, should a call's
# cleanup never run.
SLOT_LEAK_SECONDS = 15 * 60
RETRY_AFTER_SECONDS = "30"
UNREACHABLE_REASON = "soundai-unreachable"
# On this route's own 429, so it can't be taken for SoundAI's.
BUSY_REASON = "soundai-trial-busy"


class Slot:
    """One chat call at a time in this process, matching a staging key's one
    call at a time (more would wait in SoundAI's queue and blur the timings).

    A timestamp, not a lock: `_Relayed` closes the stream when the caller
    leaves, but a lock that some unforeseen ending failed to free would stay
    taken until a restart. Each holder gets a token, so a leaked holder that
    cleans up late can't free its successor's slot."""

    def __init__(self) -> None:
        self._holder: object | None = None
        self._since = 0.0

    def take(self) -> object | None:
        now = time.monotonic()
        if self._holder is not None and now - self._since < SLOT_LEAK_SECONDS:
            return None
        self._holder = object()
        self._since = now
        return self._holder

    def free(self, token: object) -> None:
        if self._holder is token:
            self._holder = None


slot = Slot()


def allowed_models() -> set[str]:
    return {m.strip() for m in settings.soundai_trial_models.split(",") if m.strip()}


class _RepeatedField(ValueError):
    pass


def _no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    built = dict(pairs)
    if len(built) != len(pairs):
        raise _RepeatedField
    return built


def checked(raw: bytes) -> tuple[dict[str, Any], None] | tuple[None, str]:
    """The chat body parsed, or why SoundAI would refuse it: checked before
    anything is sent, and parsed once. The reasons name the rule, never a
    value."""
    try:
        # A repeated field would be checked on its last value but forwarded
        # with both, and SoundAI might read the first.
        body = json.loads(raw, object_pairs_hook=_no_repeats)
    except _RepeatedField:
        return None, "the body must not repeat a field"
    except (ValueError, RecursionError):  # nested past the recursion limit
        return None, "the body must be JSON"
    why = _breaks_a_rule(body)
    return (None, why) if why is not None else (body, None)


def _breaks_a_rule(body: Any) -> str | None:
    if not isinstance(body, dict):
        return "the body must be a JSON object"
    extra = sorted(set(body) - ALLOWED_FIELDS)
    if extra:
        return f"fields SoundAI doesn't take: {', '.join(extra)}"
    models = allowed_models()
    model = body.get("model")
    if not isinstance(model, str) or model not in models:
        return f"model must be one of: {', '.join(sorted(models))}"
    user = body.get("user")
    if not isinstance(user, str) or not _PUBKEY_HEX.fullmatch(user):
        return "user must be the end user's pubkey, 64 lowercase hex characters"
    max_tokens = body.get("max_tokens")
    if (
        isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or not 1 <= max_tokens <= MAX_TOKENS
    ):
        return f"max_tokens must be an integer from 1 to {MAX_TOKENS}"
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return "messages must be a non-empty list"
    return None


def _passed_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """The headers of SoundAI's answer that are passed on: Content-Type, and
    Retry-After on its own 429s and 503s."""
    kept = {"Content-Type": headers.get("content-type")}
    kept["Retry-After"] = headers.get("retry-after")
    return {name: value for name, value in kept.items() if value}


def _passed(status_code: int, body: bytes, headers: Mapping[str, str]) -> Response:
    """SoundAI's answer as it came: status, body, Content-Type, Retry-After."""
    return Response(
        content=body, status_code=status_code, headers=_passed_headers(headers)
    )


class _Relayed(StreamingResponse):
    """A StreamingResponse that ends the call whenever the response ends, the
    caller's leaving included. Starlette never closes the body iterator, and
    closing one that never started (the caller was gone before the first
    chunk) doesn't run its `finally`: so `on_end`, which is idempotent, is
    called here as well as from the body's own `finally`."""

    def __init__(
        self,
        content: AsyncIterator[bytes],
        *,
        on_end: Callable[[str], Awaitable[None]],
        status_code: int,
        headers: Mapping[str, str],
    ) -> None:
        super().__init__(content, status_code=status_code, headers=headers)
        self._on_end = on_end

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()  # type: ignore[attr-defined]
                await self._on_end("left by the caller")


def _unreachable() -> Response:
    return JSONResponse(
        status_code=502,
        content={"detail": "SoundAI could not be reached"},
        headers={"X-Reason": UNREACHABLE_REASON},
    )


def _log(outcome: str, model: str, status: int | None, started: float) -> None:
    seconds = time.monotonic() - started
    logger.info(
        f"soundai trial: {outcome} model={model} status={status} seconds={seconds:.1f}"
    )


@router.get("/v1/models", summary="SoundAI's model list, as it answers it")
async def models() -> Response:
    try:
        answer = await soundai.get_client().get(
            soundai.url("/models"), headers=soundai.auth_headers()
        )
    except httpx.RequestError:  # transport failures, and a body that won't decode
        return _unreachable()
    return _passed(answer.status_code, answer.content, answer.headers)


@router.post(
    "/v1/chat/completions",
    summary="One chat completion from SoundAI, checked against its rules first",
)
async def chat_completions(
    request: Request, db: AsyncDBSession = Depends(get_db)
) -> Response:
    raw = await request.body()
    body, why = checked(raw)
    if body is None:
        return JSONResponse(status_code=422, content={"detail": why})
    # The sign-in check's session (the same one, cached for the request) would
    # otherwise stay checked out, idle in a transaction, until the answer has
    # streamed: get_db commits only after the response. Closed, it holds no
    # connection, and that commit takes none.
    await db.close()
    return await forward_chat(raw, body["model"])


async def forward_chat(raw: bytes, model: str) -> Response:
    """Send a checked body to SoundAI as it is, and pass the answer back as it
    arrives. Takes the slot for the whole call, the stream included."""
    client = soundai.get_client()
    # Built before the slot is taken, so a request that can't be built leaves
    # it free.
    outgoing = client.build_request(
        "POST",
        soundai.url("/chat/completions"),
        content=raw,
        headers={
            **soundai.auth_headers(),
            "Content-Type": "application/json",
            # Uncompressed: a proxy compressing the event stream would hold
            # tokens back to fill a block, and skew the timings measured.
            "Accept-Encoding": "identity",
        },
    )
    token = slot.take()
    if token is None:
        return JSONResponse(
            status_code=429,
            content={"detail": "a SoundAI call is already running here"},
            headers={"Retry-After": RETRY_AFTER_SECONDS, "X-Reason": BUSY_REASON},
        )
    started = time.monotonic()
    try:
        upstream = await client.send(outgoing, stream=True)
    except httpx.RequestError:
        slot.free(token)
        _log("unreachable", model, None, started)
        return _unreachable()
    except BaseException:
        slot.free(token)
        raise

    if not upstream.is_success:
        try:
            body = await upstream.aread()
        except httpx.RequestError:
            _log("unreachable", model, upstream.status_code, started)
            return _unreachable()
        finally:
            slot.free(token)
            await upstream.aclose()
        _log("refused by SoundAI", model, upstream.status_code, started)
        return _passed(upstream.status_code, body, upstream.headers)

    ended = False

    async def end(outcome: str) -> None:
        """Free the slot, log and close SoundAI's answer: once, whichever of
        the body's `finally` and `_Relayed` gets here first."""
        nonlocal ended
        if ended:
            return
        ended = True
        slot.free(token)
        _log(outcome, model, upstream.status_code, started)
        with anyio.CancelScope(shield=True):  # a cancelled caller still closes it
            await upstream.aclose()

    async def relay() -> AsyncIterator[bytes]:
        outcome = "cut short"
        try:
            # Decoded: httpx asks for gzip, and only Content-Type is passed on,
            # so raw bytes could reach the caller compressed and unlabelled.
            async for chunk in upstream.aiter_bytes():
                yield chunk
            outcome = "answered"
        except httpx.RequestError:
            # The caller's stream just ends: an answer without its last frame
            # (`[DONE]`, `finish_reason`) reads as cut off, which it is.
            outcome = "dropped by SoundAI"
        except Exception:
            outcome = "failed"
            raise
        except BaseException:  # GeneratorExit, cancellation: the caller left
            outcome = "left by the caller"
            raise
        finally:
            await end(outcome)

    return _Relayed(
        relay(),
        on_end=end,
        status_code=upstream.status_code,
        headers=_passed_headers(upstream.headers),
    )
