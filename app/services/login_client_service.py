"""Login attribution: which client a login came from, per user."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.loggr import loggr
from app.db_models import LOGIN_CLIENT_LENGTH, LOGIN_CLIENT_TAG_LENGTH, LoginClient
from app.repos.login_client_repo import (
    list_login_clients_by_pubkey_on_db,
    set_signup_client_by_pubkey_on_db,
    upsert_login_client_by_pubkey_on_db,
)
from app.utils.nostr import first_tag_value

logger = loggr.get_logger(__name__)


@dataclass(frozen=True)
class LoginSource:
    client_tag: str | None
    origin_host: str | None


def _origin_host(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if not origin:
        return None
    try:
        host = urlsplit(origin).hostname
    except ValueError:
        return None
    return host[:LOGIN_CLIENT_LENGTH] if host else None


def login_source(request: Request, tags: list[list[str]]) -> LoginSource:
    tag = first_tag_value(tags, "client")
    return LoginSource(
        client_tag=tag[:LOGIN_CLIENT_TAG_LENGTH] if tag else None,
        origin_host=_origin_host(request),
    )


async def record_login_client(
    db: AsyncDBSession, pubkey: str, source: LoginSource, *, signup: bool
) -> None:
    # Attribution never blocks a login: a failed write rolls back to the savepoint.
    try:
        async with db.begin_nested():
            client = await upsert_login_client_by_pubkey_on_db(
                db, pubkey, source.client_tag, source.origin_host
            )
            if signup:
                await set_signup_client_by_pubkey_on_db(db, pubkey, client)
    except Exception:
        logger.exception("Could not record the login client for %s", pubkey)


async def list_login_clients(db: AsyncDBSession, pubkey: str) -> list[LoginClient]:
    return await list_login_clients_by_pubkey_on_db(db, pubkey)
