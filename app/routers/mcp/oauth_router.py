"""The MCP's OAuth 2.1 endpoints and discovery documents (ADR public-mcp/0001).

Bodies are the specs' own shapes (RFC 8414, 9728, 7591, 6749, 7009), never the
`{data: ...}` envelope. Every endpoint is limited per IP (`rate_limit_oauth`;
registration per hour, `rate_limit_oauth_register`);
all are unauthenticated but the person's own: `/oauth/decide` and the Connected
apps pair, `GET /oauth/grants` and `DELETE /oauth/grants/{id}` (`verify_token`,
a session). The logic is
`services/mcp_oauth_service.py`; this file is HTTP only.
"""

import html
import json
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import get_db
from app.core.loggr import loggr
from app.services import mcp_oauth_service as oauth
from app.utils.api_validators import verify_token
from app.utils.auth.auth_models import JWTData
from app.utils.auth.mcp_tokens import SCOPE
from app.utils.rate_limiting.rate_limiting import (
    rate_limit_oauth,
    rate_limit_oauth_register,
    resolve_client_ip,
)

logger = loggr.get_logger(__name__)

router = APIRouter()

MAX_FORM_BYTES = 16 * 1024
# Seconds a client is told to wait while a store is out of reach.
STORE_RETRY_AFTER = "5"
EXPIRED = "This request expired or was already answered; start again from your app."
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
# The refusal page loads nothing, runs nothing and can't be framed.
PAGE_HEADERS = {
    **NO_STORE,
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


def protected_resource_metadata(resource: str) -> dict:
    return {
        "resource": resource,
        "authorization_servers": [settings.mcp_public_url],
        "bearer_methods_supported": ["header"],
        "scopes_supported": [SCOPE],
        "resource_name": "Brainstorm",
    }


@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
async def protected_resource() -> JSONResponse:
    return JSONResponse(protected_resource_metadata(settings.mcp_public_url))


@router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
async def protected_resource_mcp() -> JSONResponse:
    # RFC 9728 § 3.3: the resource is the one the well-known URL was built from.
    return JSONResponse(protected_resource_metadata(oauth.resources()[1]))


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
async def authorization_server() -> JSONResponse:
    issuer = settings.mcp_public_url
    return JSONResponse(
        {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/oauth/authorize",
            "token_endpoint": f"{issuer}/oauth/token",
            "registration_endpoint": f"{issuer}/oauth/register",
            "revocation_endpoint": f"{issuer}/oauth/revoke",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": [SCOPE],
            "client_id_metadata_document_supported": True,
            "authorization_response_iss_parameter_supported": True,
        }
    )


def _oauth_error(e: oauth.OAuthError) -> JSONResponse:
    return JSONResponse(
        {"error": e.error, "error_description": e.description},
        status_code=e.status,
        headers={**NO_STORE, **e.headers},
    )


def refused_page(
    message: str, status: int = 400, headers: dict[str, str] | None = None
) -> HTMLResponse:
    body = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>This connection can't go ahead</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:36rem;"
        "margin:4rem auto;padding:0 1rem;line-height:1.5}</style></head><body>"
        "<h1>This connection can't go ahead</h1>"
        f"<p>{html.escape(message)}</p>"
        "<p>Go back to the app that sent you here and try again.</p>"
        "</body></html>"
    )
    return HTMLResponse(
        body, status_code=status, headers={**PAGE_HEADERS, **(headers or {})}
    )


async def _form(request: Request) -> dict[str, str] | JSONResponse:
    """An application/x-www-form-urlencoded body, each field once."""
    content_type = request.headers.get("content-type", "").split(";")[0].strip()
    if content_type.lower() != "application/x-www-form-urlencoded":
        return _oauth_error(
            oauth.OAuthError("invalid_request", "The request is form-encoded.")
        )
    body = await _bounded_body(request)
    if body is None:
        return _oauth_error(
            oauth.OAuthError("invalid_request", "The request is too large.", 413)
        )
    try:
        fields = parse_qs(
            body.decode("utf-8"), keep_blank_values=True, strict_parsing=False
        )
    except UnicodeDecodeError:
        return _oauth_error(
            oauth.OAuthError("invalid_request", "The form is not UTF-8.")
        )
    repeated = sorted(k for k, v in fields.items() if len(v) > 1)
    if repeated:
        return _oauth_error(
            oauth.OAuthError(
                "invalid_request", f"{', '.join(repeated)} given more than once."
            )
        )
    return {k: v[0] for k, v in fields.items()}


async def _bounded_body(request: Request) -> bytes | None:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_FORM_BYTES:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_FORM_BYTES:
            return None
    return bytes(body)


@router.post(
    "/oauth/register",
    include_in_schema=False,
    dependencies=[Depends(rate_limit_oauth_register)],
)
async def register(request: Request, db: AsyncDBSession = Depends(get_db)) -> Response:
    body = await _bounded_body(request)
    if body is None:
        return _oauth_error(
            oauth.OAuthError(
                "invalid_client_metadata", "The registration is too large.", 413
            )
        )
    try:
        metadata = json.loads(body)
    except ValueError:
        return _oauth_error(
            oauth.OAuthError("invalid_client_metadata", "The registration is JSON.")
        )
    try:
        answer = await oauth.register_client(db, metadata)
    except oauth.OAuthError as e:
        return _oauth_error(e)
    return JSONResponse(answer, status_code=201, headers=NO_STORE)


@router.get(
    "/oauth/authorize",
    include_in_schema=False,
    dependencies=[Depends(rate_limit_oauth("authorize"))],
)
async def authorize(request: Request, db: AsyncDBSession = Depends(get_db)) -> Response:
    params = parse_qs(request.url.query, keep_blank_values=True)
    try:
        location = await oauth.start_authorization(
            db, params, client_ip=resolve_client_ip(request)
        )
    except oauth.AuthorizeRefused as e:
        return refused_page(str(e), e.status, e.headers)
    except oauth.AuthorizeRedirect as e:
        return RedirectResponse(e.location, status_code=302, headers=NO_STORE)
    return RedirectResponse(location, status_code=302, headers=NO_STORE)


@router.get(
    "/oauth/requests/{request_id}",
    include_in_schema=False,
    dependencies=[Depends(rate_limit_oauth("requests"))],
)
async def read_request(request_id: str) -> JSONResponse:
    pending = await oauth.read_authorization_request(request_id)
    if pending is None:
        return JSONResponse(
            {"detail": EXPIRED},
            status_code=404,
            headers=NO_STORE,
        )
    return JSONResponse(pending, headers=NO_STORE)


class DecideBody(BaseModel):
    request: str = Field(max_length=128)
    approve: bool


@router.post(
    "/oauth/decide",
    include_in_schema=False,
    dependencies=[Depends(verify_token), Depends(rate_limit_oauth("decide"))],
)
async def decide(
    body: DecideBody, request: Request, db: AsyncDBSession = Depends(get_db)
) -> JSONResponse:
    # A session (or NIP-98) caller only: an MCP access token is never one.
    jwt_data: JWTData = request.state.jwt_data
    redirect_to = await oauth.decide(
        db, body.request, jwt_data.nostr_pubkey, body.approve
    )
    if redirect_to is None:
        return JSONResponse(
            {"detail": EXPIRED},
            status_code=404,
            headers=NO_STORE,
        )
    return JSONResponse({"redirect_to": redirect_to}, headers=NO_STORE)


@router.get(
    "/oauth/grants",
    include_in_schema=False,
    dependencies=[Depends(verify_token), Depends(rate_limit_oauth("grants"))],
)
async def connected_apps(
    request: Request, db: AsyncDBSession = Depends(get_db)
) -> JSONResponse:
    """The signed-in person's Connected apps: their live grants, newest first.
    A bare body, as the other consent endpoints."""
    jwt_data: JWTData = request.state.jwt_data
    grants = await oauth.list_connected_apps(db, jwt_data.nostr_pubkey)
    return JSONResponse({"grants": grants}, headers=NO_STORE)


@router.delete(
    "/oauth/grants/{grant_id}",
    include_in_schema=False,
    dependencies=[Depends(verify_token), Depends(rate_limit_oauth("grants"))],
)
async def disconnect_app(
    grant_id: str, request: Request, db: AsyncDBSession = Depends(get_db)
) -> Response:
    """End one of the person's grants: 204, or 404 when it isn't theirs or has
    already ended (the same answer, so ids can't be probed)."""
    jwt_data: JWTData = request.state.jwt_data
    if not await oauth.disconnect_app(db, jwt_data.nostr_pubkey, grant_id):
        return JSONResponse(
            {"detail": "No such connected app; it may already be disconnected."},
            status_code=404,
            headers=NO_STORE,
        )
    return Response(status_code=204, headers=NO_STORE)


_token_limit = rate_limit_oauth("token")


@router.post("/oauth/token", include_in_schema=False)
async def token(request: Request, db: AsyncDBSession = Depends(get_db)) -> Response:
    try:
        # Here, not as a dependency, so Redis out of reach is this endpoint's
        # 503 (fail closed: the per-IP limit is the only bound on an
        # unauthenticated caller, and an exchange needs Redis anyway).
        await _token_limit(request)
    except RedisError:
        logger.warning("mcp token endpoint: Redis is unreachable")
        return _store_unavailable()
    form = await _form(request)
    if isinstance(form, JSONResponse):
        return form
    try:
        client_id = oauth.token_client_id(form, request.headers.get("authorization"))
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            answer = await oauth.exchange_code(db, form, client_id)
        elif grant_type == "refresh_token":
            answer = await oauth.refresh(db, form, client_id)
        else:
            raise oauth.OAuthError(
                "unsupported_grant_type",
                "grant_type is authorization_code or refresh_token.",
            )
    except oauth.OAuthError as e:
        return _oauth_error(e)
    except oauth.STORE_UNAVAILABLE:
        # Nothing was committed, so no token exists; the client may retry (a
        # code that passed every check was put back, ADR D17).
        await oauth.rollback_quietly(db)
        logger.warning("mcp token endpoint: a store is unreachable")
        return _store_unavailable()
    return JSONResponse(answer, headers=NO_STORE)


def _store_unavailable() -> JSONResponse:
    return _oauth_error(
        oauth.OAuthError(
            "temporarily_unavailable",
            "Brainstorm can't reach its database right now; try again shortly.",
            503,
            headers={"Retry-After": STORE_RETRY_AFTER},
        )
    )


@router.post(
    "/oauth/revoke",
    include_in_schema=False,
    dependencies=[Depends(rate_limit_oauth("revoke"))],
)
async def revoke(request: Request, db: AsyncDBSession = Depends(get_db)) -> Response:
    form = await _form(request)
    if isinstance(form, JSONResponse):
        return form
    try:
        client_id = oauth.token_client_id(form, request.headers.get("authorization"))
        await oauth.revoke(db, form.get("token"), client_id)
    except oauth.OAuthError as e:
        return _oauth_error(e)
    return Response(status_code=200, headers=NO_STORE)
