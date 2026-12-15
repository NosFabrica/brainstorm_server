"""The gateway for signed-in readers (ADR ai-gateway/0002): `/user/ai/v1`, called
from the reader's own app with their session. Each call is charged to the
reader signed in, never to one a body names, then admitted, forwarded and
settled as a service's call is (`router.forward_chat`, caller `reader`).

Nothing here logs the pubkey, a token or a message's text.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request, Response, Security
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import ClientDisconnect

from app.core.config import READER_CALLER
from app.core.database import db_session
from app.core.loggr import loggr
from app.routers.ai_gateway import router as gateway
from app.routers.ai_gateway.usage import USAGE_UNAVAILABLE_REASON
from app.utils.api_validators import auth_jwt_header, verify_token
from app.utils.auth.auth_models import JWTData
from app.utils.rate_limiting.rate_limiting import validate_ai_reader_call_allowed

logger = loggr.get_logger(__name__)

reader_router = APIRouter()

# What the stores raise when they can't be used: as `ai_quota` reads them.
_STORE_ERRORS = (SQLAlchemyError, OSError, asyncio.TimeoutError)
# Well past a 128k-token context: a body larger than this is no chat call.
READER_MAX_BODY_BYTES = 2 * 1024 * 1024
RATE_REASON = "ai-reader-rate"
_NOT_YOU = "user must be left out, or be you"


def _unavailable_exception() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="AI usage can't be checked right now; try again shortly.",
        headers={"X-Reason": USAGE_UNAVAILABLE_REASON},
    )


async def verify_reader_session(
    request: Request, auth_token: Optional[str] = Security(auth_jwt_header)
) -> None:
    """The body read under the cap, then `verify_token`, unchanged, on a
    session of its own that is closed before the handler runs.

    The cap comes first because a NIP-98 sign-in hashes the whole body: after
    it, the cap would bound nothing. The bytes are kept where Starlette's
    `Request.body()` caches them, so the sign-in and the handler read the
    same ones. `get_db`'s session would stay open, in a transaction, until a
    streamed answer ends. A store the check can't use is a 503, as the
    gateway's other store failures are; its 401s are its own."""
    await keep_capped_body(request)
    try:
        async with db_session() as db:
            await verify_token(request, auth_token, db)
    except HTTPException as e:
        if e.status_code >= 500:
            logger.error("ai gateway: the session couldn't be checked")
            raise _unavailable_exception() from e
        raise
    except _STORE_ERRORS as e:
        logger.error(f"ai gateway: the session couldn't be checked: {type(e).__name__}")
        raise _unavailable_exception() from e


class _TooLarge(Exception):
    pass


async def keep_capped_body(request: Request) -> None:
    """The body read under READER_MAX_BODY_BYTES (413 past it) and kept where
    Starlette's `Request.body()` caches it, for every later reader."""
    try:
        request._body = await _capped_body(request)
    except ClientDisconnect:
        # Gone before the body was whole: nobody reads this answer, and a
        # client hanging up is no server error to log.
        raise HTTPException(status_code=400, detail="the body was not sent whole")
    except _TooLarge:
        raise HTTPException(
            status_code=413,
            detail=f"the body must be at most {READER_MAX_BODY_BYTES} bytes",
        )


async def _capped_body(request: Request) -> bytes:
    """The body, refused as soon as it passes READER_MAX_BODY_BYTES: on its
    declared length, or as it is read, so a larger one is never held whole."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > READER_MAX_BODY_BYTES:
        raise _TooLarge
    read = bytearray()
    async for chunk in request.stream():
        read += chunk
        if len(read) > READER_MAX_BODY_BYTES:
            raise _TooLarge
    return bytes(read)


def _rate_refused(refusal: HTTPException) -> Response:
    headers = {"X-Reason": RATE_REASON}
    retry_after = (refusal.headers or {}).get("Retry-After")
    if retry_after:
        headers["Retry-After"] = retry_after
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many AI calls this minute; try again shortly."},
        headers=headers,
    )


def _usage_unavailable() -> Response:
    return JSONResponse(
        status_code=503,
        content={"detail": "AI usage can't be checked right now; try again shortly."},
        headers={"X-Reason": USAGE_UNAVAILABLE_REASON},
    )


@reader_router.get("/v1/models", summary="The models a signed-in reader may ask for")
async def reader_models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {
                "id": name,
                "object": "model",
                "owned_by": "brainstorm",
                "max_tokens": gateway.MAX_TOKENS,
            }
            for name in gateway.configured_models()
        ],
    }


@reader_router.post(
    "/v1/chat/completions",
    summary="One chat completion from SoundAI, charged to you",
)
async def reader_chat_completions(request: Request) -> Response:
    jwt_data: JWTData = request.state.jwt_data
    pubkey = jwt_data.nostr_pubkey
    raw = await request.body()  # read, under the cap, by verify_reader_session
    body, why = gateway.checked(raw, user_required=False)
    if body is None:
        return JSONResponse(status_code=422, content={"detail": why})
    if body.get("user", pubkey) != pubkey:
        return JSONResponse(status_code=422, content={"detail": _NOT_YOU})
    body["user"] = pubkey
    try:
        sent = json.dumps(
            body, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    except ValueError:  # NaN or Infinity, which json.loads accepts
        return JSONResponse(
            status_code=422, content={"detail": "the body must be JSON"}
        )
    try:
        await validate_ai_reader_call_allowed(pubkey)
    except HTTPException as refusal:
        if refusal.status_code != 429:
            raise
        return _rate_refused(refusal)
    except (RedisError, OSError):
        logger.warning("ai gateway: the reader rate can't be read")
        return _usage_unavailable()
    return await gateway.forward_chat(sent, body, caller=READER_CALLER, reader=pubkey)
