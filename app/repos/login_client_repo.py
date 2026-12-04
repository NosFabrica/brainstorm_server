from sqlalchemy import desc, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import BrainstormNsec, LoginClient
from app.utils.datetimes import utc_now

LOGIN_CLIENT_RECENT_FIRST = (desc(LoginClient.last_seen), desc(LoginClient.id))


async def record_login_client_on_db(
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
    result = await db.execute(
        stmt.on_conflict_do_update(
            constraint="uq_login_client_pubkey_client",
            set_={
                "login_count": LoginClient.login_count + 1,
                "last_seen": now,
                "client_tag": stmt.excluded.client_tag,
                "origin_host": stmt.excluded.origin_host,
            },
        ).returning(LoginClient.client)
    )
    return result.scalar_one()


async def set_signup_client_on_db(
    db: AsyncDBSession, pubkey: str, client: str | None
) -> None:
    await db.execute(
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(signup_client=client)
    )


async def list_login_clients_on_db(
    db: AsyncDBSession, pubkey: str
) -> list[LoginClient]:
    rows = await db.execute(
        select(LoginClient)
        .where(LoginClient.pubkey == pubkey)
        .order_by(*LOGIN_CLIENT_RECENT_FIRST)
    )
    return list(rows.scalars())
