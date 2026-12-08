"""The trial's two routes: SoundAI's model list, and chat completions checked
against SoundAI's rules, then forwarded as sent, one call at a time.

Answers are SoundAI's own shapes, unwrapped (the admin surface's raw-shape
exception). Nothing here logs the key, a message's text or the `user` value.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Mapping

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from app.core.config import settings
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
# A slot held this long is taken as leaked: its stream never ran its cleanup.
SLOT_LEAK_SECONDS = 15 * 60
RETRY_AFTER_SECONDS = "30"
UNREACHABLE_REASON = "soundai-unreachable"


class Slot:
    """One chat call at a time in this process, matching a staging key's one
    call at a time (more would wait in SoundAI's queue and blur the timings).

    A timestamp, not a lock: a caller who leaves between the headers and the
    first chunk leaves a generator that never runs its `finally`, and a lock
    would stay taken until a restart. Each holder gets a token, so a leaked
    holder that cleans up late can't free its successor's slot."""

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


def refusal(raw: bytes) -> str | None:
    """Why SoundAI would refuse this chat body, checked before anything is
    sent; None when it may go. The reasons name the rule, never a value."""
    try:
        body = json.loads(raw)
    except ValueError:
        return "the body must be JSON"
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


def _passed(status_code: int, body: bytes, headers: Mapping[str, str]) -> Response:
    """SoundAI's answer as it came: status, body and Content-Type."""
    content_type = headers.get("content-type")
    return Response(
        content=body,
        status_code=status_code,
        headers={"Content-Type": content_type} if content_type else None,
    )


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
    except httpx.TransportError:
        return _unreachable()
    return _passed(answer.status_code, answer.content, answer.headers)


@router.post(
    "/v1/chat/completions",
    summary="One chat completion from SoundAI, checked against its rules first",
)
async def chat_completions(request: Request) -> Response:
    raw = await request.body()
    why = refusal(raw)
    if why is not None:
        return JSONResponse(status_code=422, content={"detail": why})
    return await forward_chat(raw, json.loads(raw)["model"])


async def forward_chat(raw: bytes, model: str) -> Response:
    """Send a checked body to SoundAI as it is, and pass the answer back as it
    arrives. Takes the slot for the whole call, the stream included."""
    token = slot.take()
    if token is None:
        return JSONResponse(
            status_code=429,
            content={"detail": "a SoundAI call is already running here"},
            headers={"Retry-After": RETRY_AFTER_SECONDS},
        )
    started = time.monotonic()
    client = soundai.get_client()
    outgoing = client.build_request(
        "POST",
        soundai.url("/chat/completions"),
        content=raw,
        headers={**soundai.auth_headers(), "Content-Type": "application/json"},
    )
    try:
        upstream = await client.send(outgoing, stream=True)
    except httpx.TransportError:
        slot.free(token)
        _log("unreachable", model, None, started)
        return _unreachable()
    except BaseException:
        slot.free(token)
        raise

    if not upstream.is_success:
        try:
            body = await upstream.aread()
        except httpx.TransportError:
            _log("unreachable", model, upstream.status_code, started)
            return _unreachable()
        finally:
            slot.free(token)
            await upstream.aclose()
        _log("refused by SoundAI", model, upstream.status_code, started)
        return _passed(upstream.status_code, body, upstream.headers)

    async def relay() -> AsyncIterator[bytes]:
        outcome = "left by the caller"
        try:
            # Decoded: httpx asks for gzip, and only Content-Type is passed on,
            # so raw bytes could reach the caller compressed and unlabelled.
            async for chunk in upstream.aiter_bytes():
                yield chunk
            outcome = "answered"
        except httpx.TransportError:
            # The caller's stream just ends: an answer without its last frame
            # (`[DONE]`, `finish_reason`) reads as cut off, which it is.
            outcome = "dropped by SoundAI"
        finally:
            slot.free(token)
            _log(outcome, model, upstream.status_code, started)
            await upstream.aclose()

    content_type = upstream.headers.get("content-type")
    return StreamingResponse(
        relay(),
        status_code=upstream.status_code,
        headers={"Content-Type": content_type} if content_type else None,
    )
