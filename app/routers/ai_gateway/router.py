"""The gateway's two routes (ADR ai-gateway/0001): SoundAI's model list, and
chat completions checked against SoundAI's rules and metering's, admitted by the
reader's quota, forwarded as sent, and settled with what they cost.

Answers are SoundAI's own shapes, unwrapped (a pass-through). Nothing here logs
a key, a message's text or the `user` value.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

import anyio
import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from app.core.config import parse_chat_models, settings
from app.core.loggr import loggr
from app.db_models import AiUsageStatus
from app.routers.ai_gateway import client as soundai
from app.routers.ai_gateway.usage import unavailable_response
from app.services import ai_quota
from app.services.ai_metering import NOTHING, BodyMeter, Charge, StreamMeter, charge_for
from app.utils.nostr import HEX64_PUBKEY

logger = loggr.get_logger(__name__)

router = APIRouter()

# SoundAI's own limit on one answer.
MAX_TOKENS = 32_000
# Plain OpenAI chat fields: the ones SoundAI takes, and the tool fields the
# Assistant's chat drafts with (ADR ai-gateway/0002 D5).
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
        "tools",
        "tool_choice",
    }
)
# The most a whole call may take, admission to the last byte sent to the
# caller. The client's timeouts are between bytes, and a caller that stops
# reading holds a stream's send, so without it a call could run on past the
# reclaim below and a second call would share SoundAI's key with it. It is
# checked at each wait on SoundAI and around the whole streamed response, sends
# included (`_Relayed`). Reaching it is a timeout like the client's own at the
# same point: before an answer, `unreachable`; during one, `dropped`.
CALL_DEADLINE_SECONDS = 30 * 60
# A slot held this long is taken as leaked: the backstop, should a call's
# cleanup never run. Past the deadline, so it never takes a live call's slot.
SLOT_LEAK_SECONDS = ai_quota.LONGEST_CALL_SECONDS
BUSY_RETRY_AFTER_SECONDS = "30"
UNREACHABLE_REASON = "soundai-unreachable"
# On the gateway's own 429s, so neither can be taken for SoundAI's.
BUSY_REASON = "ai-gateway-busy"
QUOTA_REASON = "ai-token-quota"
# A reader already has as many calls running as they may (ADR 0002 D6).
READER_BUSY_REASON = "ai-reader-busy"
READER_BUSY_RETRY_AFTER_SECONDS = "10"


class Slots:
    """At most AI_GATEWAY_MAX_CONCURRENT_CALLS calls in this process on the
    Observer's key, and AI_GATEWAY_MAX_CONCURRENT_CHAT_CALLS on the chat's (a
    SoundAI key's own limit; more would wait in its queue). Each key's slots are
    its own, so a chat never holds up a paper (ADR ai-gateway/0003 D3).

    Timestamps, not a semaphore: a call's cleanup frees its slot, but a slot
    some unforeseen ending failed to free would stay taken until a restart, so
    one older than SLOT_LEAK_SECONDS is reclaimed. Each holder gets a token, so
    a leaked holder that cleans up late can't free its successor's slot."""

    def __init__(self) -> None:
        # token -> (when taken, the reader holding it, or None for a service,
        # whether it is on the chat key)
        self._held: dict[object, tuple[float, str | None, bool]] = {}

    def take(self, reader: str | None = None, *, chat: bool = False) -> object | str:
        """A token for the slot taken, or the X-Reason it was refused with. A
        reader's call also counts against their own cap and, on the Observer's
        key, the readers' share (ADR ai-gateway/0002 D6). The chat key has no
        such share: it is the readers'."""
        now = time.monotonic()
        for token, (since, _, _) in list(self._held.items()):
            if now - since >= SLOT_LEAK_SECONDS:
                del self._held[token]
        held = [who for _, who, on_chat in self._held.values() if on_chat is chat]
        readers = [who for who in held if who is not None]
        most = (
            settings.ai_gateway_max_concurrent_chat_calls
            if chat
            else settings.ai_gateway_max_concurrent_calls
        )
        # Their own call first: it may be what fills the gateway, and is over
        # sooner than a wait for everyone's.
        if (
            reader is not None
            and readers.count(reader) >= settings.ai_gateway_max_calls_per_reader
        ):
            return READER_BUSY_REASON
        if len(held) >= most:
            return BUSY_REASON
        if (
            reader is not None
            and not chat
            and len(readers) >= settings.ai_gateway_max_reader_calls
        ):
            return BUSY_REASON
        token = object()
        self._held[token] = (now, reader, chat)
        return token

    def free(self, token: object) -> None:
        self._held.pop(token, None)

    @property
    def in_use(self) -> int:
        return len(self._held)


slots = Slots()


def configured_models() -> list[str]:
    """AI_GATEWAY_MODELS' names, in the order configured."""
    return [m.strip() for m in settings.ai_gateway_models.split(",") if m.strip()]


def chat_models() -> dict[str, str]:
    """The chat key's models, by what each is for; none without the key."""
    if not settings.soundai_chat_key.strip():
        return {}
    return parse_chat_models(settings.ai_gateway_chat_models)


def allowed_models() -> set[str]:
    return {*configured_models(), *chat_models().values()}


class _RepeatedField(ValueError):
    pass


def _no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    built = dict(pairs)
    if len(built) != len(pairs):
        raise _RepeatedField
    return built


def checked(
    raw: bytes, *, user_required: bool = True
) -> tuple[dict[str, Any], None] | tuple[None, str]:
    """The chat body parsed, or why it is refused: checked before anything is
    read or sent, and parsed once. The reasons name the rule, never a value.
    `user_required=False` (a signed-in reader's call) lets `user` be left
    out; given, it is held to the same rule."""
    try:
        # A repeated field would be checked on its last value but forwarded
        # with both, and SoundAI might read the first.
        body = json.loads(raw, object_pairs_hook=_no_repeats)
    except _RepeatedField:
        return None, "the body must not repeat a field"
    except (ValueError, RecursionError):  # nested past the recursion limit
        return None, "the body must be JSON"
    why = _breaks_a_rule(body, user_required=user_required)
    return (None, why) if why is not None else (body, None)


def _breaks_a_rule(body: Any, *, user_required: bool = True) -> str | None:
    if not isinstance(body, dict):
        return "the body must be a JSON object"
    extra = sorted(set(body) - ALLOWED_FIELDS)
    if extra:
        return f"fields SoundAI doesn't take: {', '.join(extra)}"
    models = allowed_models()
    model = body.get("model")
    if not isinstance(model, str) or model not in models:
        return f"model must be one of: {', '.join(sorted(models))}"
    if user_required or "user" in body:
        user = body.get("user")
        if not isinstance(user, str) or not HEX64_PUBKEY.fullmatch(user):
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
    stream = body.get("stream", False)
    if not isinstance(stream, bool):
        # SoundAI might stream on a truthy value the usage rule below skips.
        return "stream must be true or false"
    if stream:
        options = body.get("stream_options")
        if not isinstance(options, dict) or options.get("include_usage") is not True:
            # Metering reads the usage SoundAI reports at the end of a stream.
            return "a streamed call needs stream_options.include_usage: true"
    if "tools" in body:
        tools = body["tools"]
        if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
            return "tools must be a list of objects"
    if "tool_choice" in body and not isinstance(body["tool_choice"], (str, dict)):
        return "tool_choice must be a string or an object"
    return None


def _passed_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """The headers of SoundAI's answer that are passed on: Content-Type, and
    Retry-After on its own 429s and 503s."""
    kept = {
        "Content-Type": headers.get("content-type"),
        "Retry-After": headers.get("retry-after"),
    }
    return {name: value for name, value in kept.items() if value}


def _passed(status_code: int, body: bytes, headers: Mapping[str, str]) -> Response:
    return Response(
        content=body, status_code=status_code, headers=_passed_headers(headers)
    )


class _Stream:
    """SoundAI's streamed answer as it is relayed: its meter, and the one
    ending that closes it and settles the call."""

    def __init__(
        self,
        upstream: httpx.Response,
        *,
        body_bytes: int,
        settle: Callable[[AiUsageStatus, int | None, Charge], Awaitable[None]],
        deadline: float,
    ) -> None:
        self.upstream = upstream
        self.deadline = deadline
        self.meter = StreamMeter()
        self._body_bytes = body_bytes
        self._settle = settle
        self._ended = False

    async def end(self, status: AiUsageStatus) -> None:
        """Close SoundAI's answer and settle the call: once, whichever of the
        body's `finally` and `_Relayed` gets here first. Torn down once the
        deadline has passed, the call ended by it, not by the caller."""
        if self._ended:
            return
        self._ended = True
        with anyio.CancelScope(shield=True):  # a cancelled caller still closes it
            await self.upstream.aclose()
        self.meter.finish()
        if status is AiUsageStatus.LEFT and _left(self.deadline) == 0:
            status = AiUsageStatus.DROPPED
        if status is AiUsageStatus.ANSWERED and not self.meter.done:
            # The stream ended without `[DONE]`: an answer cut off.
            status = AiUsageStatus.CUT_SHORT
        charge = charge_for(self.meter.usage, self._body_bytes, self.meter.text_chars)
        await self._settle(status, self.upstream.status_code, charge)

    async def relay(self) -> AsyncIterator[bytes]:
        status = AiUsageStatus.LEFT
        try:
            # Decoded: httpx asks for gzip, and only Content-Type is passed on,
            # so raw bytes could reach the caller compressed and unlabelled.
            chunks = self.upstream.aiter_bytes().__aiter__()
            while True:
                # The deadline covers each wait for a chunk, never the yield:
                # a cancel scope must not stay open across it. The sends are
                # `_Relayed`'s to bound.
                with anyio.fail_after(_left(self.deadline)):
                    try:
                        chunk = await chunks.__anext__()
                    except StopAsyncIteration:
                        break
                self.meter.feed(chunk)
                yield chunk
            status = AiUsageStatus.ANSWERED
        except (httpx.RequestError, TimeoutError):
            # The caller's stream just ends: an answer without its last frame
            # (`[DONE]`, `finish_reason`) reads as cut off, which it is.
            status = AiUsageStatus.DROPPED
        except Exception:
            status = AiUsageStatus.FAILED
            raise
        except BaseException:  # GeneratorExit, cancellation: the caller left
            status = AiUsageStatus.LEFT
            raise
        finally:
            await self.end(status)

    def response(self) -> _Relayed:
        return _Relayed(
            self,
            status_code=self.upstream.status_code,
            # nginx, in front of us, holds a proxied answer back until its buffer
            # fills (some 16 KB: seconds of a reader's chat) unless told not to.
            headers={
                **_passed_headers(self.upstream.headers),
                "X-Accel-Buffering": "no",
            },
        )


class _Relayed(StreamingResponse):
    """A StreamingResponse that ends the call whenever the response ends, the
    caller's leaving included. Starlette never closes the body iterator, and
    closing one that never started (the caller was gone before the first
    chunk) doesn't run its `finally`: so `end`, which is idempotent, is called
    here as well as from the body's own `finally`.

    The call's deadline covers the whole response here, the sends included: a
    caller that stops reading blocks a send, where `relay`'s per-chunk deadline
    never looks. Reached, the response is cut off (the server closes the
    connection) and the call settles `dropped`."""

    def __init__(
        self, stream: _Stream, *, status_code: int, headers: Mapping[str, str]
    ) -> None:
        super().__init__(stream.relay(), status_code=status_code, headers=headers)
        self._stream = stream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            with anyio.move_on_after(_left(self._stream.deadline)):
                await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()  # type: ignore[attr-defined]
                await self._stream.end(AiUsageStatus.LEFT)


def _unreachable() -> Response:
    return JSONResponse(
        status_code=502,
        content={"detail": "SoundAI could not be reached"},
        headers={"X-Reason": UNREACHABLE_REASON},
    )


def _busy(reason: str = BUSY_REASON, *, retry_after: str | None = None) -> Response:
    if reason == READER_BUSY_REASON:
        return JSONResponse(
            status_code=429,
            content={
                "detail": "You already have an AI call running; try again shortly."
            },
            headers={
                "Retry-After": READER_BUSY_RETRY_AFTER_SECONDS,
                "X-Reason": READER_BUSY_REASON,
            },
        )
    return JSONResponse(
        status_code=429,
        content={"detail": "The AI gateway is busy; try again shortly."},
        headers={
            "Retry-After": retry_after or BUSY_RETRY_AFTER_SECONDS,
            "X-Reason": BUSY_REASON,
        },
    )


def _over_quota(refusal: ai_quota.QuotaRefused) -> Response:
    headers = {"X-Reason": QUOTA_REASON}
    if refusal.retry_after is not None:
        headers["Retry-After"] = str(refusal.retry_after)
    return JSONResponse(
        status_code=429, content={"detail": refusal.detail}, headers=headers
    )


def _log(
    outcome: str,
    *,
    caller: str,
    model: str,
    status: int | None,
    started: float,
    charge: Charge | None = None,
) -> None:
    seconds = time.monotonic() - started
    tokens = ""
    if charge is not None:
        tokens = f" tokens={charge.charged_tokens}" + (
            " (estimated)" if charge.estimated else ""
        )
    logger.info(
        f"ai gateway: {outcome} caller={caller} model={model} status={status} "
        f"seconds={seconds:.1f}{tokens}"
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
    summary="One chat completion from SoundAI, charged to the reader `user` names",
)
async def chat_completions(request: Request) -> Response:
    # No get_db session: admission and settlement open their own.
    raw = await whole_body(request.body())
    body, why = checked(raw)
    if body is None:
        return JSONResponse(status_code=422, content={"detail": why})
    return await forward_chat(raw, body, caller=request.state.ai_caller)


async def whole_body(read: Awaitable[bytes]) -> bytes:
    """The body `read` gives, or a quiet 400 when the client hung up before it
    was whole: nobody reads that answer, and a client hanging up is no server
    error to log."""
    try:
        return await read
    except ClientDisconnect:
        raise HTTPException(status_code=400, detail="the body was not sent whole")


async def forward_chat(
    raw: bytes, body: dict[str, Any], *, caller: str, reader: str | None = None
) -> Response:
    """Admit a checked call, send it to SoundAI as it is, pass the answer back
    (a stream as it arrives, a body once read whole), and settle it once it
    ends. Holds a slot for the whole call, the stream included. `reader` is the
    signed-in reader on their own route, whose slots are limited too."""
    model: str = body["model"]
    # The key the model belongs to, and that key's slots.
    chat = model in chat_models().values()
    client = soundai.get_client()
    # Built before the slot is taken, so a request that can't be built leaves
    # it free.
    outgoing = client.build_request(
        "POST",
        soundai.url("/chat/completions", chat=chat),
        content=raw,
        headers={
            **soundai.auth_headers(chat=chat),
            "Content-Type": "application/json",
            # Uncompressed: a proxy compressing the event stream would hold
            # tokens back to fill a block.
            "Accept-Encoding": "identity",
        },
    )
    token = slots.take(reader, chat=chat)
    if isinstance(token, str):
        return _busy(token)
    started = time.monotonic()
    deadline = started + CALL_DEADLINE_SECONDS
    try:
        admitted = await ai_quota.admit(
            pubkey=body["user"],
            caller=caller,
            model=model,
            reserved_tokens=ai_quota.reservation_for(len(raw), body["max_tokens"]),
        )
    except ai_quota.QuotaRefused as refusal:
        slots.free(token)
        _log("over quota", caller=caller, model=model, status=None, started=started)
        return _over_quota(refusal)
    except ai_quota.CallRunning:
        slots.free(token)
        _log("call running", caller=caller, model=model, status=None, started=started)
        return _busy(BUSY_REASON if reader is None else READER_BUSY_REASON)
    except ai_quota.AiUsageUnavailable:
        slots.free(token)
        _log(
            "usage unavailable",
            caller=caller,
            model=model,
            status=None,
            started=started,
        )
        return unavailable_response()
    except BaseException:
        slots.free(token)
        raise

    async def settle(
        status: AiUsageStatus, upstream_status: int | None, charge: Charge
    ) -> None:
        """Free the slot, log and record the cost. Shielded: a cancelled
        caller's call is still settled."""
        slots.free(token)
        _log(
            status.value,
            caller=caller,
            model=model,
            status=upstream_status,
            started=started,
            charge=charge,
        )
        with anyio.CancelScope(shield=True):
            await ai_quota.settle(
                admitted.usage_id,
                status=status,
                upstream_status=upstream_status,
                charge=charge,
            )

    try:
        with anyio.fail_after(_left(deadline)):
            upstream = await client.send(outgoing, stream=True)
    except (httpx.RequestError, TimeoutError):
        await settle(AiUsageStatus.UNREACHABLE, None, NOTHING)
        return _unreachable()
    except BaseException:
        await settle(AiUsageStatus.FAILED, None, NOTHING)
        raise

    if not upstream.is_success:
        try:
            with anyio.fail_after(_left(deadline)):
                refused_body = await upstream.aread()
        except (httpx.RequestError, TimeoutError):
            await settle(AiUsageStatus.UNREACHABLE, upstream.status_code, NOTHING)
            return _unreachable()
        except BaseException:
            await settle(AiUsageStatus.FAILED, upstream.status_code, NOTHING)
            raise
        finally:
            await upstream.aclose()
        # SoundAI refused it: nothing to charge.
        await settle(AiUsageStatus.REFUSED_UPSTREAM, upstream.status_code, NOTHING)
        if reader is not None and upstream.status_code in (401, 403):
            # It is our key SoundAI refused. Passed on, it would read as the
            # reader's own session refused, and their app would sign them out.
            logger.error(
                f"ai gateway: SoundAI refused the {'chat' if chat else 'observer'} "
                f"key ({upstream.status_code})"
            )
            return _unreachable()
        if reader is not None and upstream.status_code == 429:
            # Said as our own busy, which a reader's app knows to wait on.
            return _busy(retry_after=upstream.headers.get("retry-after"))
        return _passed(upstream.status_code, refused_body, upstream.headers)

    is_stream = upstream.headers.get("content-type", "").startswith("text/event-stream")
    if not is_stream:
        return await _answer_whole(upstream, len(raw), settle, deadline)

    return _Stream(
        upstream, body_bytes=len(raw), settle=settle, deadline=deadline
    ).response()


def _left(deadline: float) -> float:
    """Seconds until the call's deadline; 0 once it has passed."""
    return max(0.0, deadline - time.monotonic())


async def _answer_whole(
    upstream: httpx.Response,
    body_bytes: int,
    settle: Callable[[AiUsageStatus, int | None, Charge], Awaitable[None]],
    deadline: float,
) -> Response:
    """A non-streamed 2xx: read whole before anything is sent, so a body that
    won't decode is still a 502 (AC8) rather than a 200 cut short."""
    # Any ending before the body is read: SoundAI answered, and billed it, so
    # it is charged by estimate, the answer text unseen.
    unread = charge_for(None, body_bytes, 0)
    try:
        with anyio.fail_after(_left(deadline)):
            content = await upstream.aread()
    except (httpx.RequestError, TimeoutError):
        await settle(AiUsageStatus.DROPPED, upstream.status_code, unread)
        return _unreachable()
    except Exception:
        await settle(AiUsageStatus.FAILED, upstream.status_code, unread)
        raise
    except BaseException:  # cancellation: the caller left
        await settle(AiUsageStatus.LEFT, upstream.status_code, unread)
        raise
    finally:
        with anyio.CancelScope(shield=True):
            await upstream.aclose()
    meter = BodyMeter()
    meter.feed(content)
    meter.finish()
    charge = charge_for(meter.usage, body_bytes, meter.text_chars)
    await settle(AiUsageStatus.ANSWERED, upstream.status_code, charge)
    return Response(
        content=content,
        status_code=upstream.status_code,
        headers=_passed_headers(upstream.headers),
    )
