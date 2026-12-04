import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.admin_whitelist import get_whitelisted_pubkeys
from app.core.config import settings
from app.core.loggr import loggr
from app.core.redis_db import redis_client
from app.db_models import LOGIN_CLIENT_LENGTH, LOGIN_CLIENT_TAG_LENGTH
from app.repos.brainstorm_nsec import (
    brainstorm_nsec_exists_by_pubkey_on_db,
    get_or_create_brainstorm_observer_nsec_by_pubkey_on_db,
)
from app.repos.login_client_repo import (
    record_login_client_on_db,
    set_signup_client_on_db,
)
from app.repos.user_id_repo import ids_for
from app.schemas.schemas import AuthSuccessfulToken
from app.services.session_service import current_session_version
from app.utils.auth.auth_util import create_jwt_token
from app.utils.nostr import event_tags, first_tag_value
from app.utils.rate_limiting.rate_limiting import rate_limit_login_new_observer
from app.utils.signed_event import Rejection, SignedEventRejected, verify_signed_event

CHALLENGE_TTL = 300  # seconds
LOGIN_KIND = 22242

logger = loggr.get_logger(__name__)


def _challenge_key(nonce: str) -> str:
    return f"nostr:challenge:{nonce}"


def _unauthorized(detail: str = "Invalid event") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def generate_authentication_token(
    nostr_pubkey: str, session_version: int = 0
) -> AuthSuccessfulToken:
    is_admin = settings.admin_enabled and nostr_pubkey in get_whitelisted_pubkeys()
    jwt_token = create_jwt_token(
        nostr_pubkey=nostr_pubkey,
        ttl=timedelta(minutes=settings.auth_access_token_expire_minutes),
        is_admin=is_admin,
        session_version=session_version,
    )

    return AuthSuccessfulToken(token=jwt_token)


async def generate_nostr_auth_challenge(pubkey: str) -> str:
    challenge = secrets.token_hex(16)
    await redis_client.set(_challenge_key(challenge), pubkey, ex=CHALLENGE_TTL)
    return challenge


async def _ensure_user_id(pubkey: str) -> None:
    # Best-effort: the follow-list write gives the id too.
    try:
        await ids_for([pubkey], create=True)
    except Exception:
        logger.exception("Could not give %s a user id at login", pubkey)


def _origin_host(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if not origin:
        return None
    try:
        host = urlsplit(origin).hostname
    except ValueError:
        return None
    return host[:LOGIN_CLIENT_LENGTH] if host else None


async def _record_login_client(
    db: AsyncDBSession,
    pubkey: str,
    created: bool,
    client_tag: str | None,
    origin_host: str | None,
) -> None:
    # Attribution never blocks a login: a failed write rolls back to the savepoint.
    try:
        async with db.begin_nested():
            client = await record_login_client_on_db(
                db, pubkey, client_tag, origin_host
            )
            if created:
                await set_signup_client_on_db(db, pubkey, client)
    except Exception:
        logger.exception("Could not record the login client for %s", pubkey)


async def verify_nostr_auth_challenge(
    db: AsyncDBSession, request: Request, pubkey: str, raw_event: dict
) -> AuthSuccessfulToken:
    """Consume the challenge the signed login event answers, then mint a session token."""
    try:
        signed_event = verify_signed_event(raw_event, kind=LOGIN_KIND, author=pubkey)
    except SignedEventRejected as exc:
        if exc.reason is Rejection.WRONG_AUTHOR:
            raise _unauthorized("Submited event has wrong author")
        raise _unauthorized()
    tags = event_tags(signed_event)
    if first_tag_value(tags, "t") != "brainstorm_login":
        raise _unauthorized()
    challenge = first_tag_value(tags, "challenge")
    if not challenge:
        raise _unauthorized()

    issued_for = await redis_client.getdel(_challenge_key(challenge))
    if issued_for is None or issued_for != pubkey:
        raise _unauthorized("No challenge found or expired")

    if not await brainstorm_nsec_exists_by_pubkey_on_db(db, pubkey):
        await rate_limit_login_new_observer(request)

    _, created = await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(
        db, pubkey
    )
    tag = first_tag_value(tags, "client")
    client_tag = tag[:LOGIN_CLIENT_TAG_LENGTH] if tag else None
    await _record_login_client(db, pubkey, created, client_tag, _origin_host(request))
    await db.commit()
    await _ensure_user_id(pubkey)
    return generate_authentication_token(
        pubkey, session_version=await current_session_version(db, pubkey)
    )
