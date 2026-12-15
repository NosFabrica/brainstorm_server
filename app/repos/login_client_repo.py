from sqlalchemy import ColumnElement, ScalarSelect, desc, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import execute_db_statement
from app.db_models import BrainstormNsec, LoginClient
from app.utils.datetimes import utc_now

_RECENT_FIRST = (desc(LoginClient.last_seen), desc(LoginClient.id))


async def upsert_login_client_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, client_tag: str | None, origin_host: str | None
) -> str | None:
    """Upsert the login's row; returns its `client` (null = unknown)."""
    now = utc_now()
    stmt = insert(LoginClient).values(
        pubkey=pubkey,
        client_tag=client_tag,
        origin_host=origin_host,
        first_seen=now,
        last_seen=now,
    )
    result = await execute_db_statement(
        db,
        stmt.on_conflict_do_update(
            constraint="uq_login_client_pubkey_client",
            set_={
                "login_count": LoginClient.login_count + 1,
                "last_seen": now,
                "client_tag": stmt.excluded.client_tag,
                "origin_host": stmt.excluded.origin_host,
            },
        ).returning(LoginClient.client),
        __name__,
    )
    return result.scalar_one()


async def set_signup_client_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, client: str | None
) -> None:
    await execute_db_statement(
        db,
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(signup_client=client),
        __name__,
    )


async def list_login_clients_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> list[LoginClient]:
    rows = await execute_db_statement(
        db,
        select(LoginClient)
        .where(LoginClient.pubkey == pubkey)
        .order_by(*_RECENT_FIRST),
        __name__,
    )
    return list(rows.scalars())


def build_last_login_client_subquery(
    pubkey: ColumnElement[str],
) -> ScalarSelect[str | None]:
    return (
        select(LoginClient.client)
        .where(LoginClient.pubkey == pubkey)
        .order_by(*_RECENT_FIRST)
        .limit(1)
        .scalar_subquery()
    )
