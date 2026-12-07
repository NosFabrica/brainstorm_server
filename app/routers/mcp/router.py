"""`POST /mcp`: the Brainstorm MCP, Streamable HTTP, stateless, JSON answers.

Order of checks: the bearer token's signature, audience and expiry (401 with
the resource metadata's URL before anything is parsed), the body, its protocol
version and era (`negotiate`: an unknown version, and for a 2026-07-28 request
missing `_meta` or headers that don't match the body, are 400s), the
per-person rate limit on the token's subject (a refused `tools/call` is a tool
error saying how long to wait; anything else a 429), and only then the grant,
in one PostgreSQL read (401 when it doesn't stand; 503 with Retry-After while
the database can't be reached). Every era, `server/discover` included, passes
all of them. GET and DELETE are 405: the server sends nothing unasked and
keeps no session.
"""

import hashlib
import json
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import get_db
from app.core.loggr import loggr
from app.routers.mcp.metadata import MCP_PATH, SERVER_CARD_MEDIA_TYPE, server_card
from app.routers.mcp.protocol import (
    DEFAULT_PROTOCOL_VERSION,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    PROTOCOL_VERSIONS,
    ToolContext,
    check_message,
    for_version,
    handle_request,
    is_modern,
    needs_answer,
    negotiate,
    rpc_error,
    rpc_result,
    text_result,
)
from app.routers.mcp.tools import TOOLS_BY_NAME
from app.services.mcp_oauth_service import (
    STORE_UNAVAILABLE,
    rollback_quietly,
    verify_mcp_grant,
)
from app.utils.auth.mcp_origins import origin_allowed
from app.utils.auth.mcp_tokens import SCOPE, decode_access_token
from app.utils.rate_limiting.rate_limiting import validate_mcp_call_allowed

logger = loggr.get_logger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 256 * 1024
NO_STORE = {"Cache-Control": "no-store"}


def resource_metadata_url() -> str:
    """The protected-resource metadata of the endpoint clients connect to,
    `<base>/mcp`: the well-known URL built from it (RFC 9728 § 3.1), whose
    `resource` is that endpoint (§ 3.3; ADR D25)."""
    return f"{settings.mcp_public_url}/.well-known/oauth-protected-resource{MCP_PATH}"


def unauthorized(token_given: bool) -> JSONResponse:
    """RFC 6750 / 9728: point the client at the resource metadata to sign in,
    and name the scope a token needs (MCP authorization § Scope Selection
    Strategy: SHOULD; our one scope, as in scopes_supported)."""
    challenge = f'Bearer resource_metadata="{resource_metadata_url()}", scope="{SCOPE}"'
    if token_given:
        challenge += ', error="invalid_token"'
    return JSONResponse(
        {
            "error": "invalid_token" if token_given else "unauthorized",
            "error_description": "Sign in to Brainstorm to use this server.",
        },
        status_code=401,
        headers={**NO_STORE, "WWW-Authenticate": challenge},
    )


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header[:7].lower() != "bearer ":
        return None
    token = header[7:].strip()
    return token or None


def _answer(body: dict[str, Any], version: str, status: int = 200) -> JSONResponse:
    return JSONResponse(
        for_version(body, version),
        status_code=status,
        headers={**NO_STORE, "Mcp-Protocol-Version": version},
    )


def origin_refusal(request: Request) -> Response | None:
    """The 403 for a browser origin that may not call the MCP endpoint, or None
    (Streamable HTTP § Security: an Origin present and invalid MUST be a 403,
    its body MAY be a JSON-RPC error with no id; ADR D24). Before the token
    and the limit: a page on another origin gets nothing further, token or
    not. No Origin (desktop and CLI clients) passes."""
    origins = request.headers.getlist("origin")
    if not origins:
        return None
    if len(origins) == 1 and origin_allowed(
        origins[0], settings.mcp_public_url, settings.mcp_allowed_origins
    ):
        return None
    shown = ", ".join(origins)[:200]
    logger.info("mcp: refused a request from origin %r", shown)
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "error": {
                "code": INVALID_REQUEST,
                "message": f"Origin {shown} may not call this MCP server; its "
                "operator can allow it in MCP_ALLOWED_ORIGINS.",
            },
        },
        status_code=403,
        headers={**NO_STORE, "X-Reason": "origin-not-allowed"},
    )


@router.post("/mcp", include_in_schema=False)
async def mcp_post(request: Request, db: AsyncDBSession = Depends(get_db)) -> Response:
    refused = origin_refusal(request)
    if refused is not None:
        return refused
    token = _bearer(request)
    # The token's signature, audience and expiry first: no store is asked.
    claims = decode_access_token(token) if token else None
    if claims is None:
        return unauthorized(token is not None)

    # The version a fault before `negotiate` is answered with.
    asked_version = request.headers.get("mcp-protocol-version")
    if asked_version is None:
        version = DEFAULT_PROTOCOL_VERSION
    elif asked_version in PROTOCOL_VERSIONS:
        version = asked_version
    else:
        version = PROTOCOL_VERSIONS[0]

    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return _answer(
            rpc_error(None, INVALID_REQUEST, "The request body is too large."),
            version,
            413,
        )
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY_BYTES:
            return _answer(
                rpc_error(None, INVALID_REQUEST, "The request body is too large."),
                version,
                413,
            )
    try:
        message = json.loads(raw)
    except ValueError:
        return _answer(
            rpc_error(None, PARSE_ERROR, "The request body is not valid JSON."),
            version,
            400,
        )
    fault = check_message(message)
    if fault is not None:
        return _answer(fault, version, 400)
    negotiated = negotiate(message, request.headers)
    version = negotiated.version
    if negotiated.refusal is not None:
        return _answer(negotiated.refusal, version, 400)

    # The per-person limit, on the signed token's subject, before any database
    # read: a client in a loop costs a Redis INCR, not a PostgreSQL round trip.
    refused = await _over_the_limit(claims.pubkey, message, version)
    if refused is not None:
        return refused

    try:
        caller = await verify_mcp_grant(db, claims)
    except STORE_UNAVAILABLE:
        # The grant can't be checked, so the token isn't taken: a 503 the
        # client retries, not a 401 that would send it to sign in again.
        await rollback_quietly(db)
        logger.warning("mcp: the database is unreachable")
        return JSONResponse(
            {
                "error": "temporarily_unavailable",
                "error_description": "Brainstorm can't reach its database right "
                "now; try again shortly.",
            },
            status_code=503,
            headers={**NO_STORE, "Retry-After": "5"},
        )
    if caller is None:
        return unauthorized(True)
    if not needs_answer(message):
        return Response(status_code=202, headers=NO_STORE)

    ctx = ToolContext(caller=caller, db=db, protocol_version=version)
    answer = await handle_request(message, ctx, TOOLS_BY_NAME)
    if message.get("method") == "initialize":
        version = answer.get("result", {}).get("protocolVersion", version)
    if message.get("method") == "tools/call":
        logger.info(
            "mcp tools/call tool=%s grant_id=%s version=%s error=%s",
            (message.get("params") or {}).get("name"),
            caller.grant_id,
            version,
            bool(answer.get("result", {}).get("isError")),
        )
    # 2026-07-28 answers a method it doesn't have with 404, so a client can tell
    # it from a legacy server's 404 for the endpoint (transports § Protocol
    # Version Header); a 2025 one keeps the 200 it always got.
    status = 200
    if is_modern(version) and answer.get("error", {}).get("code") == METHOD_NOT_FOUND:
        status = 404
    return _answer(answer, version, status)


async def _over_the_limit(
    pubkey: str, message: dict[str, Any], version: str
) -> Response | None:
    """The refusal for a person past MCP_RATE_LIMIT_PER_MINUTE, or None. A
    refused `tools/call` is a tool error saying how long to wait; any other
    request a 429; a notification or response a bare 429."""
    try:
        await validate_mcp_call_allowed(pubkey)
    except RedisError:
        # Fail open: the caller holds a token this server signed, nothing else
        # in a call needs Redis, and the ingress still limits per IP; failing
        # closed would take the whole MCP down with Redis (ADR D17).
        logger.warning("mcp: Redis is unreachable; the per-person limit is off")
        return None
    except HTTPException as e:
        if e.status_code != 429:
            raise
        wait = (e.headers or {}).get("Retry-After", "60")
        if not needs_answer(message):
            return Response(status_code=429, headers={**NO_STORE, "Retry-After": wait})
        refusal = (
            f"You have made {settings.mcp_rate_limit_per_minute} Brainstorm "
            "requests in the last minute, the most allowed, shared by every app "
            f"connected as you. Try again in {wait} seconds."
        )
        if message.get("method") == "tools/call":
            return _answer(
                rpc_result(message["id"], text_result(refusal, is_error=True)), version
            )
        return JSONResponse(
            rpc_error(message["id"], INVALID_REQUEST, refusal),
            status_code=429,
            headers={**NO_STORE, "Retry-After": wait, "Mcp-Protocol-Version": version},
        )
    return None


@router.api_route("/mcp", methods=["GET", "DELETE"], include_in_schema=False)
async def mcp_other(request: Request) -> Response:
    refused = origin_refusal(request)
    if refused is not None:
        return refused
    return JSONResponse(
        {"error": "This server takes POST only; it keeps no stream or session."},
        status_code=405,
        headers={"Allow": "POST"},
    )


# --- GET /mcp/server-card: the server card, unauthenticated (ADR D23) ------------

# The extension's CORS (a MUST, so a browser-based client can read the card).
# The app-wide CORS middleware also answers a browser's preflight and adds its
# own Allow-Origin and Expose-Headers (ETag among them) to the GET.
CARD_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET",
    "Access-Control-Allow-Headers": "Content-Type, If-None-Match",
    "Access-Control-Expose-Headers": "ETag",
}


@lru_cache(maxsize=1)
def _card() -> tuple[bytes, str]:
    """The card's bytes and ETag, built once: nothing in it changes while the
    process runs (MCP_PUBLIC_URL, server.json and the versions are fixed)."""
    body = json.dumps(
        server_card(settings.mcp_public_url, list(PROTOCOL_VERSIONS)),
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return body, f'"{hashlib.sha256(body).hexdigest()[:32]}"'


def _etag_matches(if_none_match: str, etag: str) -> bool:
    for tag in if_none_match.split(","):
        tag = tag.strip()
        if tag == "*" or tag.removeprefix("W/") == etag:
            return True
    return False


@router.get("/mcp/server-card", include_in_schema=False)
async def mcp_server_card(request: Request) -> Response:
    """Public metadata only (the registry entry and this endpoint's URL and
    versions): no token, no store, nothing about anyone."""
    body, etag = _card()
    headers = {**CARD_CORS, "Cache-Control": "public, max-age=3600", "ETag": etag}
    if _etag_matches(request.headers.get("if-none-match", ""), etag):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type=SERVER_CARD_MEDIA_TYPE, headers=headers)


@router.options("/mcp/server-card", include_in_schema=False)
async def mcp_server_card_options() -> Response:
    return Response(status_code=204, headers={**CARD_CORS, "Allow": "GET, OPTIONS"})
