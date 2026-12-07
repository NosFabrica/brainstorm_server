"""The Brainstorm MCP's OAuth 2.1 authorization server (ADR public-mcp/0001).

The flow, end to end:

1. A client is known by a metadata document (an https `client_id`, fetched by
   `mcp_client_metadata`, cached in Redis an hour) or by a registration
   (`register_client`, RFC 7591, public clients only, table `mcp_client`).
2. `GET /oauth/authorize` -> `start_authorization`: the client and its callback
   are checked first, and until both stand nothing redirects anywhere (the
   router shows a page). Then PKCE (S256 only), the resource and the rest; a
   fault there goes back to the verified callback with `error=`. A request that
   stands is kept in Redis for `REQUEST_TTL_SECONDS` under a random id, and the
   browser goes to Brainstorm-UI's `/connect?request=<id>`.
3. The UI reads it (`read_authorization_request`) and the signed-in person
   decides (`decide`, behind `verify_token`): the request is spent (GETDEL), and
   an approval mints a one-time code bound to the person, the client, the
   callback, the PKCE challenge, the resource and their session version.
4. `POST /oauth/token`: `exchange_code` spends the code (GETDEL), checks every
   binding and the verifier, and only then creates the grant (`mcp_grant`) and
   its first tokens. A code presented again ends the grant it made.
   `refresh` rotates the refresh token; a replaced one presented again ends the
   grant. Both commit before they answer.
5. `POST /mcp` -> `verify_mcp_access_token`: the JWT, then its grant, live, and
   the person's session version. `revoke_sessions` ends every grant.

Every secret (code, request id, refresh token) is 32 random bytes and is kept
only as its sha256. Nothing here logs one.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import unicodedata
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, TypeGuard
from urllib.parse import unquote_plus, urlsplit

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.loggr import loggr
from app.core.redis_db import redis_client
from app.db_models import McpClient, McpGrant
from app.repos.mcp_oauth_repo import (
    add_mcp_refresh_sibling_on_db,
    count_unused_mcp_clients_on_db,
    delete_stale_mcp_grants_on_db,
    delete_unused_mcp_clients_on_db,
    end_mcp_grant_on_db,
    find_mcp_grant_id_by_refresh_hash_on_db,
    insert_mcp_client_on_db,
    insert_mcp_grant_on_db,
    lock_mcp_grant_on_db,
    rotate_mcp_refresh_on_db,
    select_live_mcp_grants_for_pubkey_on_db,
    select_mcp_client_on_db,
    select_mcp_grant_on_db,
    select_mcp_grant_with_account_on_db,
    select_session_version_on_db,
    touch_mcp_grant_on_db,
)
from app.services.mcp_client_metadata import ClientMetadataError, fetch_client_metadata
from app.services.mcp_redirect_uris import (
    MAX_URI_LENGTH,
    RULES,
    is_allowed_redirect_uri,
    redirect_host,
    redirect_kind,
    redirect_uri_matches,
    with_params,
)
from app.utils.auth.mcp_tokens import (
    SCOPE,
    AccessTokenClaims,
    decode_access_token,
    mint_access_token,
)
from app.utils.datetimes import as_naive_utc, iso_utc_z, utc_now
from app.utils.rate_limiting.rate_limiting import (
    validate_client_document_fetch_allowed,
    validate_mcp_refresh_allowed,
)

logger = loggr.get_logger(__name__)

REQUEST_TTL_SECONDS = 600
CODE_TTL_SECONDS = 300
# How long a spent code is remembered, so a second use can end its grant.
USED_CODE_TTL_SECONDS = 600
CLIENT_DOCUMENT_TTL_SECONDS = 3600
# A grant's last_used_at moves at most this often (one write per window).
TOUCH_INTERVAL = timedelta(minutes=5)
# Registrations no grant uses are forgotten after this; ended grants after the other.
UNUSED_CLIENT_AGE = timedelta(days=1)
ENDED_GRANT_AGE = timedelta(days=30)
# How often the sweep runs (app/cronjobs/mcp_oauth_sweep.py): an unused
# registration lives at most UNUSED_CLIENT_AGE and one interval.
SWEEP_INTERVAL = timedelta(hours=6)

REGISTERED_CLIENT_PREFIX = "bmc_"
REFRESH_TOKEN_PREFIX = "bsr_"
MAX_REDIRECT_URIS = 10
# All of a client's callbacks together, in characters (each is ASCII).
MAX_REDIRECT_URIS_LENGTH = 2048
# Tokens a grant remembers as retired within one refresh lifetime (one per
# retry within the grace that was then raced): a retry past this ends the grant
# instead (ADR D15). Older ones are forgotten at the next rotation.
MAX_RETIRED_REFRESH_TOKENS = 16
# The 503's Retry-After when registrations are past MCP_MAX_UNUSED_CLIENTS.
UNUSED_CAP_RETRY_SECONDS = 3600
MAX_NAME_LENGTH = 100
MAX_STATE_LENGTH = 1024
CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")
VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
SECRET = re.compile(r"^[A-Za-z0-9_-]{43}$")
_REGISTERED_ID = re.compile(r"^bmc_[A-Za-z0-9_-]{22}$")


class OAuthError(Exception):
    """An RFC 6749 error for the token, registration or revocation endpoint."""

    def __init__(
        self,
        error: str,
        description: str,
        status: int = 400,
        headers: Mapping[str, str] | None = None,
    ):
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status
        self.headers = dict(headers or {})


class AuthorizeRefused(Exception):
    """An authorization request that isn't sent back to its client: shown on a
    page, never redirected. Until the client and callback stand, because the
    callback isn't verified; after, for a `web` callback, because anyone may
    register one, and the MCP's domain mustn't redirect to it on a stranger's
    link (RFC 9700 § 4.11.2)."""

    def __init__(
        self,
        message: str,
        status: int = 400,
        headers: Mapping[str, str] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.headers = dict(headers or {})


class AuthorizeRedirect(Exception):
    """An authorization request refused back to its verified callback."""

    def __init__(self, location: str):
        super().__init__(location)
        self.location = location


# What a store out of reach raises: asyncpg's connect errors come through
# unwrapped (`ConnectionRefusedError`, a DNS failure: OSError), the rest as
# SQLAlchemy's (a pool timeout included); Redis's as RedisError. The token
# endpoint and /mcp answer 503 for them, not a 500 (ADR D17).
STORE_UNAVAILABLE: tuple[type[BaseException], ...] = (
    OperationalError,
    InterfaceError,
    SQLAlchemyTimeoutError,
    OSError,
    RedisError,
)


async def rollback_quietly(db: AsyncDBSession) -> None:
    """Leave a session whose connection failed clean for `get_db`'s teardown."""
    with suppress(*STORE_UNAVAILABLE):
        await db.rollback()


@dataclass(frozen=True)
class ClientInfo:
    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]
    client_uri: str | None = None
    logo_uri: str | None = None


@dataclass(frozen=True)
class McpAccount:
    """What the grant check's one read also says of the person's account, so
    a tool needn't read it again: whether a row exists, whether their scores
    do (`last_time_calculated_graperank`), and their saved preset."""

    exists: bool
    scores_ready: bool
    graperank_preset: str | None


@dataclass(frozen=True)
class McpCaller:
    """Who an MCP request is from, once its token and grant stand."""

    pubkey: str
    grant_id: str
    client_id: str
    client_name: str
    # None when not read with the grant (tools then read it themselves).
    account: McpAccount | None = None


# --- small pieces -----------------------------------------------------------


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def resources() -> tuple[str, str]:
    """The resource indicators this server answers for: the MCP endpoint,
    `<base>/mcp`, the one clients meet (ADR D25), and the bare origin, still
    taken (D12). Both are one audience, the base."""
    base = settings.mcp_public_url
    return base, f"{base}/mcp"


def _resource_of(value: str | None) -> str | None:
    """The canonical resource for `value` (absent means ours), or None."""
    if value is None:
        return settings.mcp_public_url
    if value.rstrip("/") in resources():
        return settings.mcp_public_url
    return None


def clean_name(value: Any) -> str:
    """A display name: printable, single-spaced, at most 100 characters. Format
    characters (bidi overrides) and controls are dropped."""
    if not isinstance(value, str):
        return ""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in value
        if ch.isspace() or not unicodedata.category(ch).startswith("C")
    )
    return " ".join(kept.split())[:MAX_NAME_LENGTH]


def build_redirect(redirect_uri: str, params: Mapping[str, str | None]) -> str:
    """`redirect_uri`, exactly as registered, with `params` and our `iss`
    (RFC 9207) after a `?`, or an `&` when it already has a query."""
    query = [(k, v) for k, v in params.items() if v is not None]
    query.append(("iss", settings.mcp_public_url))
    return with_params(redirect_uri, query)


def _https_uri(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > MAX_URI_LENGTH:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        return None
    return value


# --- clients ----------------------------------------------------------------


def _callbacks_stand(uris: Any) -> TypeGuard[list[str]]:
    return (
        isinstance(uris, list)
        and 1 <= len(uris) <= MAX_REDIRECT_URIS
        and all(is_allowed_redirect_uri(u) for u in uris)
        and sum(len(u) for u in uris) <= MAX_REDIRECT_URIS_LENGTH
    )


async def register_client(db: AsyncDBSession, body: Any) -> dict[str, Any]:
    """RFC 7591 registration of a public client. Its callbacks must each pass
    `is_allowed_redirect_uri`; it gets no secret, whatever method it asks for
    (§ 3.2.1 lets the server choose)."""
    if not isinstance(body, dict):
        raise OAuthError(
            "invalid_client_metadata", "The registration is a JSON object."
        )
    uris = body.get("redirect_uris")
    if not _callbacks_stand(uris):
        raise OAuthError(
            "invalid_redirect_uri",
            f"redirect_uris is a list of 1 to 10 callbacks, at most "
            f"{MAX_REDIRECT_URIS_LENGTH} characters in all, {RULES}.",
        )
    for field, allowed in (
        ("grant_types", {"authorization_code", "refresh_token"}),
        ("response_types", {"code"}),
    ):
        asked = body.get(field)
        if asked is not None and (
            not isinstance(asked, list) or not set(map(str, asked)) <= allowed
        ):
            raise OAuthError(
                "invalid_client_metadata",
                f"{field} may name only {', '.join(sorted(allowed))}.",
            )
    redirect_uris = list(dict.fromkeys(uris))
    unswept = utc_now() - UNUSED_CLIENT_AGE - SWEEP_INTERVAL
    if (
        await count_unused_mcp_clients_on_db(db, unswept)
        >= settings.mcp_max_unused_clients
    ):
        logger.warning("mcp registrations refused: too many unused registrations")
        raise OAuthError(
            "temporarily_unavailable",
            "This server is taking no new registrations for now; try again later.",
            503,
            headers={"Retry-After": str(UNUSED_CAP_RETRY_SECONDS)},
        )
    name = clean_name(body.get("client_name")) or redirect_host(redirect_uris[0])
    client = McpClient(
        client_id=REGISTERED_CLIENT_PREFIX + secrets.token_urlsafe(16),
        client_name=name,
        client_uri=_https_uri(body.get("client_uri")),
        logo_uri=_https_uri(body.get("logo_uri")),
        redirect_uris=redirect_uris,
    )
    await insert_mcp_client_on_db(db, client)
    await db.commit()
    logger.info("mcp client registered client_id=%s", client.client_id)
    answer: dict[str, Any] = {
        "client_id": client.client_id,
        "client_id_issued_at": int(time.time()),
        "client_name": name,
        "redirect_uris": redirect_uris,
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": SCOPE,
    }
    for field in ("client_uri", "logo_uri"):
        if getattr(client, field):
            answer[field] = getattr(client, field)
    return answer


def _client_from_document(client_id: str, document: dict[str, Any]) -> ClientInfo:
    if document.get("client_id") != client_id:
        raise ClientMetadataError(
            "The client's metadata document must give its own URL as its client_id."
        )
    method = document.get("token_endpoint_auth_method", "none")
    if method != "none":
        raise ClientMetadataError(
            "This server takes only public clients (token_endpoint_auth_method none)."
        )
    uris = document.get("redirect_uris")
    if not _callbacks_stand(uris):
        raise ClientMetadataError(
            "The client's metadata document needs 1 to 10 redirect_uris, at most "
            f"{MAX_REDIRECT_URIS_LENGTH} characters in all, {RULES}."
        )
    return ClientInfo(
        client_id=client_id,
        client_name=clean_name(document.get("client_name"))
        or (urlsplit(client_id).hostname or ""),
        redirect_uris=tuple(dict.fromkeys(uris)),
        client_uri=_https_uri(document.get("client_uri")),
        logo_uri=_https_uri(document.get("logo_uri")),
    )


async def _document_client(client_id: str, client_ip: str) -> ClientInfo:
    key = f"oauth:cimd:{_sha256(client_id)}"
    try:
        cached = await redis_client.get(key)
    except RedisError:
        cached = None
    if cached:
        data = json.loads(cached)
        return ClientInfo(**{**data, "redirect_uris": tuple(data["redirect_uris"])})
    # Only a fetch counts: each is an outbound request and a cache entry that
    # anyone can cause with a fresh URL.
    try:
        await validate_client_document_fetch_allowed(client_ip)
    except HTTPException as e:
        raise AuthorizeRefused(
            "Too many apps were looked up from your address in the last minute; "
            "wait a minute and try again.",
            429,
            e.headers,
        ) from None
    client = _client_from_document(client_id, await fetch_client_metadata(client_id))
    try:
        await redis_client.set(
            key, json.dumps(asdict(client)), ex=CLIENT_DOCUMENT_TTL_SECONDS
        )
    except RedisError:
        logger.warning("could not cache a client metadata document")
    return client


async def resolve_client(
    db: AsyncDBSession, client_id: str | None, client_ip: str
) -> ClientInfo:
    """The client `client_id` names; AuthorizeRefused saying why not. A
    metadata document not cached is fetched, limited per `client_ip`."""
    if not client_id:
        raise AuthorizeRefused("The request names no client_id.")
    if client_id.startswith("https://"):
        try:
            return await _document_client(client_id, client_ip)
        except ClientMetadataError as e:
            raise AuthorizeRefused(
                f"The app's metadata document couldn't be used: {e}"
            ) from None
    row = (
        await select_mcp_client_on_db(db, client_id)
        if _REGISTERED_ID.match(client_id)
        else None
    )
    if row is None:
        raise AuthorizeRefused(
            "This server has no registration for that client_id, or it went "
            "unused for a day. Add Brainstorm to the app again."
        )
    return ClientInfo(
        client_id=row.client_id,
        client_name=row.client_name,
        redirect_uris=tuple(row.redirect_uris),
        client_uri=row.client_uri,
        logo_uri=row.logo_uri,
    )


# --- authorize, read, decide ------------------------------------------------


def consent_url(request_id: str) -> str:
    return f"{settings.frontend_url.rstrip('/')}/connect?request={request_id}"


def _single(params: Mapping[str, list[str]], name: str) -> str | None:
    values = params.get(name) or []
    if len(values) > 1:
        raise ValueError(name)
    return values[0] if values else None


async def start_authorization(
    db: AsyncDBSession, params: Mapping[str, list[str]], *, client_ip: str
) -> str:
    """Check an authorization request and keep it; the consent page's URL.

    AuthorizeRefused until the client and its callback both stand. Then any
    other fault is AuthorizeRedirect back to a loopback or app callback, and
    AuthorizeRefused (a page) for a web one: a stranger's link must not make
    this domain redirect to a site anyone may register (RFC 9700 § 4.11.2)."""
    try:
        client_id = _single(params, "client_id")
        redirect_uri = _single(params, "redirect_uri")
    except ValueError as e:
        raise AuthorizeRefused(f"The request names {e} more than once.")
    client = await resolve_client(db, client_id, client_ip)
    if not redirect_uri or not redirect_uri_matches(client.redirect_uris, redirect_uri):
        raise AuthorizeRefused(
            f"That callback ({redirect_uri or 'none'}) is not one {client.client_name} "
            "registered."
        )
    state_values = params.get("state") or []
    state = state_values[0] if len(state_values) == 1 else None
    if state is not None and len(state) > MAX_STATE_LENGTH:
        state = None

    def refuse(error: str, description: str) -> Exception:
        if redirect_kind(redirect_uri) == "web":
            return AuthorizeRefused(
                f"{client.client_name} sent a request this server can't take "
                f"({error}: {description})"
            )
        return AuthorizeRedirect(
            build_redirect(
                redirect_uri,
                {"error": error, "error_description": description, "state": state},
            )
        )

    try:
        fields = {
            name: _single(params, name)
            for name in (
                "response_type",
                "code_challenge",
                "code_challenge_method",
                "resource",
                "scope",
                "state",
            )
        }
    except ValueError as e:
        raise refuse("invalid_request", f"{e} is given more than once.")
    if fields["state"] is not None and state is None:
        raise refuse("invalid_request", "state is too long.")
    if fields["response_type"] != "code":
        raise refuse("unsupported_response_type", "response_type must be code.")
    if fields["code_challenge_method"] != "S256":
        raise refuse(
            "invalid_request", "PKCE with code_challenge_method S256 is required."
        )
    challenge = fields["code_challenge"] or ""
    if not CHALLENGE.match(challenge):
        raise refuse(
            "invalid_request", "code_challenge must be 43 base64url characters."
        )
    resource = _resource_of(fields["resource"])
    if resource is None:
        raise refuse(
            "invalid_target", f"resource must be {settings.mcp_public_url}/mcp."
        )

    request_id = _new_secret()
    # Epoch seconds from the clock itself: a naive UTC datetime's .timestamp()
    # reads it as the host's local time.
    expires_at = int(time.time()) + REQUEST_TTL_SECONDS
    pending = {
        "client_id": client.client_id,
        "client_name": client.client_name,
        "client_uri": client.client_uri,
        "logo_uri": client.logo_uri,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "state": state,
        "resource": resource,
        "expires_at": expires_at,
    }
    await redis_client.set(
        f"oauth:req:{_sha256(request_id)}", json.dumps(pending), ex=REQUEST_TTL_SECONDS
    )
    logger.info("mcp authorization request kept client_id=%s", client.client_id)
    return consent_url(request_id)


async def read_authorization_request(request_id: str) -> dict[str, Any] | None:
    """What the consent page shows of a pending request; None when unknown or expired."""
    if not SECRET.match(request_id):
        return None
    raw = await redis_client.get(f"oauth:req:{_sha256(request_id)}")
    if not raw:
        return None
    pending = json.loads(raw)
    answer = {
        "client_id": pending["client_id"],
        "client_name": pending["client_name"],
        "client_uri": pending.get("client_uri"),
        "redirect_kind": redirect_kind(pending["redirect_uri"]),
        "redirect_uri": pending["redirect_uri"],
        "redirect_host": redirect_host(pending["redirect_uri"]),
        "resource": pending["resource"],
        "expires_at": _iso(pending["expires_at"]),
    }
    if pending.get("logo_uri"):
        answer["logo_uri"] = pending["logo_uri"]
    return answer


def _iso(epoch_seconds: int) -> str:
    return (
        datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


async def decide(
    db: AsyncDBSession, request_id: str, pubkey: str, approve: bool
) -> str | None:
    """Spend a pending request on the signed-in person's decision: where the
    browser goes next, or None when the request is unknown or expired."""
    if not SECRET.match(request_id):
        return None
    raw = await redis_client.getdel(f"oauth:req:{_sha256(request_id)}")
    if not raw:
        return None
    pending = json.loads(raw)
    if not approve:
        logger.info("mcp authorization denied client_id=%s", pending["client_id"])
        return build_redirect(
            pending["redirect_uri"],
            {
                "error": "access_denied",
                "error_description": "The person did not allow it.",
                "state": pending.get("state"),
            },
        )
    code = _new_secret()
    bound = {
        "pubkey": pubkey,
        "client_id": pending["client_id"],
        "client_name": pending["client_name"],
        "client_uri": pending.get("client_uri"),
        "redirect_uri": pending["redirect_uri"],
        "code_challenge": pending["code_challenge"],
        "resource": pending["resource"],
        "session_version": await select_session_version_on_db(db, pubkey),
        # So an exchange a store failure interrupted can put the code back
        # for no longer than it had left (`_restore_code`).
        "expires_at": int(time.time()) + CODE_TTL_SECONDS,
    }
    await redis_client.set(
        f"oauth:code:{_sha256(code)}", json.dumps(bound), ex=CODE_TTL_SECONDS
    )
    logger.info(
        "mcp authorization approved client_id=%s pubkey=%s",
        pending["client_id"],
        pubkey,
    )
    return build_redirect(
        pending["redirect_uri"], {"code": code, "state": pending.get("state")}
    )


# --- token endpoint ----------------------------------------------------------


def token_client_id(form: Mapping[str, str], authorization: str | None) -> str | None:
    """The caller's client_id, from the form or HTTP Basic (RFC 6749 § 2.3.1).
    A public client has no secret, so one sent is not checked; only the id counts."""
    form_id = form.get("client_id")
    if authorization and authorization[:6].lower() == "basic ":
        try:
            decoded = base64.b64decode(authorization[6:].strip(), validate=True)
            basic_id = decoded.decode("utf-8").split(":", 1)[0]
        except (ValueError, UnicodeDecodeError):
            raise OAuthError(
                "invalid_client", "HTTP Basic credentials are client_id:secret.", 401
            )
        basic_id = unquote_plus(basic_id)
        if form_id is not None and form_id != basic_id:
            raise OAuthError(
                "invalid_client",
                "The form's client_id isn't the one in HTTP Basic.",
                401,
            )
        return basic_id
    return form_id


def _token_answer(grant: McpGrant, refresh_token: str) -> dict[str, Any]:
    access_token, lifetime = mint_access_token(
        pubkey=grant.pubkey,
        client_id=grant.client_id,
        grant_id=grant.id,
        session_version=grant.session_version,
    )
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": lifetime,
        "refresh_token": refresh_token,
        "scope": SCOPE,
    }


def _refresh_expiry():
    return utc_now() + timedelta(days=settings.mcp_refresh_token_days)


async def exchange_code(
    db: AsyncDBSession, form: Mapping[str, str], client_id: str | None
) -> dict[str, Any]:
    code = form.get("code")
    redirect_uri = form.get("redirect_uri")
    verifier = form.get("code_verifier")
    if not code or not redirect_uri or not verifier or not client_id:
        raise OAuthError(
            "invalid_request",
            "code, redirect_uri, client_id and code_verifier are needed.",
        )
    if not SECRET.match(code):
        raise OAuthError("invalid_grant", "That code is not one this server gave.")
    code_hash = _sha256(code)
    raw = await redis_client.getdel(f"oauth:code:{code_hash}")
    if not raw:
        used = await redis_client.get(f"oauth:code_used:{code_hash}")
        if used:
            await end_mcp_grant_on_db(db, used, "code_reuse", utc_now())
            await db.commit()
            logger.warning("mcp code reused; its grant ended grant_id=%s", used)
            raise OAuthError(
                "invalid_grant",
                "That code was already used, so the connection it made has ended.",
            )
        raise OAuthError(
            "invalid_grant", "That code is unknown or expired; start again."
        )
    bound = json.loads(raw)
    if client_id != bound["client_id"] or redirect_uri != bound["redirect_uri"]:
        raise OAuthError(
            "invalid_grant", "That code was given to another client or callback."
        )
    if "resource" in form and _resource_of(form.get("resource")) != bound["resource"]:
        raise OAuthError("invalid_grant", "That code was given for another resource.")
    if not VERIFIER.match(verifier) or not hmac.compare_digest(
        s256(verifier), bound["code_challenge"]
    ):
        raise OAuthError(
            "invalid_grant", "The code_verifier does not match the code's challenge."
        )
    try:
        return await _grant_for_code(db, bound, code_hash)
    except STORE_UNAVAILABLE:
        # Every check passed and nothing was committed: the code goes back, so
        # the client's retry after the 503 works instead of starting over.
        await _restore_code(code_hash, raw, bound)
        raise


async def _restore_code(code_hash: str, raw: str, bound: dict[str, Any]) -> None:
    """Put a spent code back for the rest of its life, unless another exchange
    took its place meanwhile (NX). Best effort: Redis may be what failed."""
    left = int(bound.get("expires_at", 0)) - int(time.time())
    if left <= 0:
        return
    try:
        await redis_client.set(f"oauth:code:{code_hash}", raw, ex=left, nx=True)
    except RedisError:
        logger.warning("could not put back a code a store failure interrupted")


async def _grant_for_code(
    db: AsyncDBSession, bound: dict[str, Any], code_hash: str
) -> dict[str, Any]:
    current = await select_session_version_on_db(db, bound["pubkey"])
    if current > bound["session_version"]:
        raise OAuthError(
            "invalid_grant",
            "The person signed out everywhere after allowing this; connect again.",
        )

    refresh_token = REFRESH_TOKEN_PREFIX + _new_secret()
    grant = McpGrant(
        id=secrets.token_hex(16),
        pubkey=bound["pubkey"],
        client_id=bound["client_id"],
        client_name=bound["client_name"],
        client_uri=bound.get("client_uri"),
        redirect_uri=bound["redirect_uri"],
        refresh_hash=_sha256(refresh_token),
        retired_refresh_hashes=[],
        retired_refresh_times=[],
        refresh_expires_at=_refresh_expiry(),
        session_version=current,
        last_used_at=utc_now(),
    )
    await insert_mcp_grant_on_db(db, grant)
    await db.commit()
    try:
        await redis_client.set(
            f"oauth:code_used:{code_hash}", grant.id, ex=USED_CODE_TTL_SECONDS
        )
    except RedisError:
        logger.warning("could not remember a spent code grant_id=%s", grant.id)
    logger.info(
        "mcp grant made grant_id=%s client_id=%s pubkey=%s",
        grant.id,
        grant.client_id,
        grant.pubkey,
    )
    return _token_answer(grant, refresh_token)


def _refresh_hash(token: str | None) -> str | None:
    if (
        not token
        or not token.startswith(REFRESH_TOKEN_PREFIX)
        or not SECRET.match(token[len(REFRESH_TOKEN_PREFIX) :])
    ):
        return None
    return _sha256(token)


def _token_place(grant: McpGrant, token_hash: str) -> str | None:
    """Where a presented refresh token stands in its (locked, fresh) grant."""
    if token_hash == grant.refresh_hash:
        return "live"
    if token_hash == grant.sibling_refresh_hash:
        return "sibling"
    if token_hash == grant.prev_refresh_hash:
        return "previous"
    if token_hash in (grant.retired_refresh_hashes or []):
        return "retired"
    return None


async def refresh(
    db: AsyncDBSession, form: Mapping[str, str], client_id: str | None
) -> dict[str, Any]:
    """Rotate a refresh token (ADR public-mcp/0001 D4, D15).

    Refreshes of one grant run one at a time: the grant is found by any of its
    tokens, then locked and read fresh, so a second refresh with the same token
    sees the first one's rotation. Then, by where the token stands:

    - the live token, or the sibling a retry minted: rotated; if both existed,
      the one not used is retired for good;
    - the previous token, within the grace, the first time since the rotation:
      a retry of a refresh whose answer was lost. It gets a sibling, a second
      live token, and the rotation's token stays live too, so whichever answer
      the client kept works;
    - the previous token any other time (after the grace, or a second retry),
      or a retired one: reuse, which ends the grant.
    """
    token = form.get("refresh_token")
    if not token or not client_id:
        raise OAuthError("invalid_request", "refresh_token and client_id are needed.")
    if "resource" in form and _resource_of(form.get("resource")) is None:
        raise OAuthError(
            "invalid_target", f"resource must be {settings.mcp_public_url}/mcp."
        )
    token_hash = _refresh_hash(token)
    unknown = OAuthError(
        "invalid_grant", "This refresh token is not one this server knows."
    )
    if token_hash is None:
        raise unknown
    grant_id = await find_mcp_grant_id_by_refresh_hash_on_db(db, token_hash)
    grant = await lock_mcp_grant_on_db(db, grant_id) if grant_id else None
    place = _token_place(grant, token_hash) if grant is not None else None
    if grant is None or place is None:
        # (None after the lock: two rotations moved past it meanwhile.)
        raise unknown
    if grant.client_id != client_id:
        raise OAuthError(
            "invalid_grant", "This refresh token belongs to another client."
        )
    try:
        await validate_mcp_refresh_allowed(grant.id)
    except HTTPException as e:
        raise OAuthError(
            "invalid_request",
            "This connection is refreshing too often; wait a minute.",
            429,
            headers=e.headers,
        )
    if grant.ended_at is not None:
        raise OAuthError("invalid_grant", "This connection has ended; connect again.")
    now = utc_now()
    retry = place == "previous" and _may_retry(grant, now)
    if place in ("previous", "retired") and not retry:
        reason = (
            "refresh_retry_limit"
            if place == "previous" and _retries_exhausted(grant, now)
            else "refresh_reuse"
        )
        if await end_mcp_grant_on_db(db, grant.id, reason, now):
            logger.warning(
                "mcp refresh token reused; grant ended grant_id=%s reason=%s",
                grant.id,
                reason,
            )
        await db.commit()
        raise OAuthError(
            "invalid_grant",
            "This refresh token was already used, so the connection has ended; "
            "connect again.",
        )
    if as_naive_utc(grant.refresh_expires_at) <= now:
        await end_mcp_grant_on_db(db, grant.id, "idle", now)
        await db.commit()
        raise OAuthError(
            "invalid_grant",
            f"This connection went unused for {settings.mcp_refresh_token_days} days, "
            "so it has ended; connect again.",
        )
    if grant.session_version < await select_session_version_on_db(db, grant.pubkey):
        await end_mcp_grant_on_db(db, grant.id, "sessions_revoked", now)
        await db.commit()
        raise OAuthError(
            "invalid_grant",
            "The person signed out everywhere, so this connection has ended; "
            "connect again.",
        )
    new_token = REFRESH_TOKEN_PREFIX + _new_secret()
    if retry:
        await add_mcp_refresh_sibling_on_db(
            db,
            grant.id,
            sibling_hash=_sha256(new_token),
            expires_at=_refresh_expiry(),
            now=now,
        )
        logger.info("mcp refresh retried within the grace grant_id=%s", grant.id)
    else:
        if place == "live":
            retire = grant.sibling_refresh_hash
        else:
            retire = grant.refresh_hash
        kept = _live_retired(grant, now)
        if retire is not None:
            kept.append((retire, now))
        await rotate_mcp_refresh_on_db(
            db,
            grant.id,
            new_hash=_sha256(new_token),
            old_hash=token_hash,
            retired_hashes=[h for h, _ in kept],
            retired_times=[t for _, t in kept],
            expires_at=_refresh_expiry(),
            now=now,
        )
    await db.commit()
    return _token_answer(grant, new_token)


def _within_reuse_grace(grant: McpGrant, now: datetime) -> bool:
    """Whether `grant`'s previous refresh token was replaced recently enough
    that presenting it again may be a retry, not a reuse."""
    grace = settings.mcp_refresh_reuse_grace_seconds
    if grace <= 0 or grant.refresh_rotated_at is None:
        return False
    return now - as_naive_utc(grant.refresh_rotated_at) <= timedelta(seconds=grace)


def _live_retired(grant: McpGrant, now: datetime) -> list[tuple[str, datetime]]:
    """The grant's retired tokens that could still have refreshed: retired
    within the refresh lifetime. A token's own expiry came at most a lifetime
    after it was issued, so one retired longer ago can refresh nothing, and is
    forgotten like any token older than the previous one (presented, it is
    unknown). One without a time (made before its column) counts as retired
    at the grant's last rotation."""
    hashes = list(grant.retired_refresh_hashes or [])
    times = list(grant.retired_refresh_times or [])
    fallback = grant.refresh_rotated_at or now
    times += [fallback] * (len(hashes) - len(times))
    oldest = now - timedelta(days=settings.mcp_refresh_token_days)
    return [(h, t) for h, t in zip(hashes, times) if as_naive_utc(t) > oldest]


def _retries_exhausted(grant: McpGrant, now: datetime) -> bool:
    return len(_live_retired(grant, now)) >= MAX_RETIRED_REFRESH_TOKENS


def _may_retry(grant: McpGrant, now: datetime) -> bool:
    """The previous token may be retried once per rotation, within the grace,
    while the grant has room to remember another retired token (within the
    refresh lifetime)."""
    return (
        grant.sibling_refresh_hash is None
        and _within_reuse_grace(grant, now)
        and not _retries_exhausted(grant, now)
    )


async def revoke(db: AsyncDBSession, token: str | None, client_id: str | None) -> None:
    """RFC 7009: end the grant behind a refresh or access token. Silent for a
    token it doesn't know, or one another client holds."""
    if not token:
        raise OAuthError("invalid_request", "token is needed.")
    grant_id: str | None = None
    owner: str | None = None
    token_hash = _refresh_hash(token)
    if token_hash is not None:
        found = await find_mcp_grant_id_by_refresh_hash_on_db(db, token_hash)
        grant = await select_mcp_grant_on_db(db, found) if found else None
        if grant is not None:
            grant_id, owner = grant.id, grant.client_id
    else:
        claims = decode_access_token(token)
        if claims is not None:
            grant_id, owner = claims.grant_id, claims.client_id
    if grant_id is None or (client_id is not None and client_id != owner):
        return
    if await end_mcp_grant_on_db(db, grant_id, "revoked", utc_now()):
        logger.info("mcp grant revoked grant_id=%s", grant_id)
    await db.commit()


# --- connected apps (the person's own list) -----------------------------------


def _iso_datetime(value: datetime | None) -> str | None:
    return None if value is None else iso_utc_z(value)


def _connected_app(grant: McpGrant) -> dict[str, Any]:
    return {
        "id": grant.id,
        "client_id": grant.client_id,
        "client_name": grant.client_name,
        "client_uri": grant.client_uri,
        "redirect_kind": redirect_kind(grant.redirect_uri) or "web",
        "redirect_host": redirect_host(grant.redirect_uri),
        "created_at": _iso_datetime(grant.created_at),
        "last_used_at": _iso_datetime(grant.last_used_at),
    }


async def list_connected_apps(db: AsyncDBSession, pubkey: str) -> list[dict[str, Any]]:
    """The person's grants that can still be used (not ended, refresh token not
    lapsed), newest first, as the Settings page's Connected apps lists them."""
    grants = await select_live_mcp_grants_for_pubkey_on_db(db, pubkey, utc_now())
    return [_connected_app(g) for g in grants]


async def disconnect_app(db: AsyncDBSession, pubkey: str, grant_id: str) -> bool:
    """End one of the person's own grants; False when it isn't theirs or has
    already ended (the router's 404, the same for both). Committed before the
    answer, so the next MCP call with its access token is refused."""
    if not re.fullmatch(r"[0-9a-f]{32}", grant_id):
        return False
    grant = await select_mcp_grant_on_db(db, grant_id)
    if grant is None or grant.pubkey != pubkey or grant.ended_at is not None:
        return False
    ended = await end_mcp_grant_on_db(db, grant.id, "revoked_by_user", utc_now())
    await db.commit()
    if ended:
        logger.info("mcp grant ended by its person grant_id=%s", grant.id)
    return ended


# --- the resource server's check --------------------------------------------


async def verify_mcp_access_token(db: AsyncDBSession, token: str) -> McpCaller | None:
    """Who a bearer token at /mcp stands for, or None: a valid MCP access token
    (never a session token), then its grant (`verify_mcp_grant`)."""
    claims = decode_access_token(token)
    if claims is None:
        return None
    return await verify_mcp_grant(db, claims)


async def verify_mcp_grant(
    db: AsyncDBSession, claims: AccessTokenClaims
) -> McpCaller | None:
    """The caller behind a verified token's claims, or None: its grant live and
    still the same person's and client's, and no sign-out-everywhere since
    either was made. One statement (the grant with its person's account row:
    session version from PostgreSQL, never a cache, so a revocation counts at
    once); the transaction it opened is ended before returning, so the
    connection is back in the pool before the tool runs (ADR D5)."""
    found = await select_mcp_grant_with_account_on_db(db, claims.grant_id)
    if found is None:
        return None
    grant = found.grant
    if (
        grant.ended_at is not None
        or grant.pubkey != claims.pubkey
        or grant.client_id != claims.client_id
    ):
        return None
    now = utc_now()
    current = found.session_version
    if grant.session_version < current:
        await end_mcp_grant_on_db(db, grant.id, "sessions_revoked", now)
        await db.commit()
        return None
    if claims.session_version < current:
        return None
    last_used = as_naive_utc(grant.last_used_at) if grant.last_used_at else None
    if last_used is None or now - last_used >= TOUCH_INTERVAL:
        await touch_mcp_grant_on_db(db, grant.id, now)
    # Writes the touch if there was one; either way it ends the transaction.
    await db.commit()
    return McpCaller(
        pubkey=grant.pubkey,
        grant_id=grant.id,
        client_id=grant.client_id,
        client_name=grant.client_name,
        account=McpAccount(
            exists=found.has_account,
            scores_ready=found.scores_calculated_at is not None,
            graperank_preset=found.graperank_preset,
        ),
    )


async def sweep(db: AsyncDBSession) -> tuple[int, int]:
    """Forget registrations no grant used within a day, and grants that ended or
    lapsed over 30 days ago: (clients, grants) removed."""
    now = utc_now()
    # Grants first: a registration whose last grant goes now is unused now.
    grants = await delete_stale_mcp_grants_on_db(db, now - ENDED_GRANT_AGE)
    clients = await delete_unused_mcp_clients_on_db(db, now - UNUSED_CLIENT_AGE)
    return clients, grants
