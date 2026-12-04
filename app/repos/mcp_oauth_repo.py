"""The Brainstorm MCP's OAuth clients and grants (`mcp_client`, `mcp_grant`).

ADR public-mcp/0001. Only hashes of refresh tokens are stored. Nothing here
commits: `services/mcp_oauth_service.py` commits before it answers.
"""

from datetime import datetime
from typing import NamedTuple, cast

from sqlalchemy import CursorResult, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import BrainstormNsec, McpClient, McpGrant


async def insert_mcp_client_on_db(db: AsyncDBSession, client: McpClient) -> None:
    db.add(client)
    await db.flush()


async def select_mcp_client_on_db(
    db: AsyncDBSession, client_id: str
) -> McpClient | None:
    result = await db.execute(select(McpClient).where(McpClient.client_id == client_id))
    return result.scalar_one_or_none()


async def insert_mcp_grant_on_db(db: AsyncDBSession, grant: McpGrant) -> None:
    db.add(grant)
    await db.flush()


async def select_mcp_grant_on_db(db: AsyncDBSession, grant_id: str) -> McpGrant | None:
    result = await db.execute(select(McpGrant).where(McpGrant.id == grant_id))
    return result.scalar_one_or_none()


class GrantAndAccount(NamedTuple):
    """A grant, and what /mcp needs of its person's account, in one read."""

    grant: McpGrant
    has_account: bool
    session_version: int
    scores_calculated_at: datetime | None
    graperank_preset: str | None


async def select_mcp_grant_with_account_on_db(
    db: AsyncDBSession, grant_id: str
) -> GrantAndAccount | None:
    """The grant by id, with its person's session version, last GrapeRank time
    and saved preset (`brainstorm_nsec`, joined on the pubkey; none of its key
    columns): the one statement behind an MCP call's checks. A person without
    an account row is version 0, no scores, no preset."""
    result = await db.execute(
        select(
            McpGrant,
            BrainstormNsec.pubkey,
            BrainstormNsec.session_version,
            BrainstormNsec.last_time_calculated_graperank,
            BrainstormNsec.graperank_preset,
        )
        .outerjoin(BrainstormNsec, BrainstormNsec.pubkey == McpGrant.pubkey)
        .where(McpGrant.id == grant_id)
    )
    row = result.first()
    if row is None:
        return None
    grant, account_pubkey, version, calculated, preset = row
    return GrantAndAccount(
        grant=grant,
        has_account=account_pubkey is not None,
        session_version=version or 0,
        scores_calculated_at=calculated,
        graperank_preset=preset,
    )


async def find_mcp_grant_id_by_refresh_hash_on_db(
    db: AsyncDBSession, refresh_hash: str
) -> str | None:
    """The grant holding a refresh token that hashes to `refresh_hash`, live,
    sibling, previous or retired. Not locked: the caller locks the grant by id
    (`lock_mcp_grant_on_db`) and reads where the token stands from that."""
    result = await db.execute(
        select(McpGrant.id)
        .where(
            or_(
                McpGrant.refresh_hash == refresh_hash,
                McpGrant.sibling_refresh_hash == refresh_hash,
                McpGrant.prev_refresh_hash == refresh_hash,
                McpGrant.retired_refresh_hashes.contains([refresh_hash]),
            )
        )
        .limit(1)
    )
    return result.scalar_one_or_none()


async def lock_mcp_grant_on_db(db: AsyncDBSession, grant_id: str) -> McpGrant | None:
    """The grant, locked until commit and read fresh: refreshes of one grant
    run one at a time, each seeing what the one before it committed."""
    result = await db.execute(
        select(McpGrant)
        .where(McpGrant.id == grant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def select_live_mcp_grants_for_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, now: datetime
) -> list[McpGrant]:
    """`pubkey`'s grants that are not ended and whose refresh token hasn't
    lapsed, newest first."""
    result = await db.execute(
        select(McpGrant)
        .where(
            McpGrant.pubkey == pubkey,
            McpGrant.ended_at.is_(None),
            McpGrant.refresh_expires_at > now,
        )
        .order_by(McpGrant.created_at.desc(), McpGrant.id)
    )
    return list(result.scalars().all())


async def rotate_mcp_refresh_on_db(
    db: AsyncDBSession,
    grant_id: str,
    *,
    new_hash: str,
    old_hash: str,
    retired_hashes: list[str],
    retired_times: list[datetime],
    expires_at: datetime,
    now: datetime,
) -> None:
    """`old_hash` (the live token or the sibling) is spent for `new_hash`, and
    the retired tokens become `retired_hashes` (with when each was retired):
    the service computed them on the locked grant, the other of a sibling pair
    added and those past the refresh lifetime dropped."""
    await db.execute(
        update(McpGrant)
        .where(McpGrant.id == grant_id)
        .values(
            refresh_hash=new_hash,
            sibling_refresh_hash=None,
            prev_refresh_hash=old_hash,
            refresh_rotated_at=now,
            refresh_expires_at=expires_at,
            last_used_at=now,
            retired_refresh_hashes=retired_hashes,
            retired_refresh_times=retired_times,
        )
    )


async def add_mcp_refresh_sibling_on_db(
    db: AsyncDBSession,
    grant_id: str,
    *,
    sibling_hash: str,
    expires_at: datetime,
    now: datetime,
) -> None:
    """A retry within the reuse grace: a second live token beside the one the
    rotation gave. The rotation's time and the previous token stay, so the
    grace isn't extended by retrying."""
    await db.execute(
        update(McpGrant)
        .where(McpGrant.id == grant_id)
        .values(
            sibling_refresh_hash=sibling_hash,
            refresh_expires_at=expires_at,
            last_used_at=now,
        )
    )


async def end_mcp_grant_on_db(
    db: AsyncDBSession, grant_id: str, reason: str, now: datetime
) -> bool:
    """End one grant; an ended grant keeps its first reason. True if it ended now."""
    result = cast(
        CursorResult,
        await db.execute(
            update(McpGrant)
            .where(McpGrant.id == grant_id, McpGrant.ended_at.is_(None))
            .values(ended_at=now, ended_reason=reason)
        ),
    )
    return result.rowcount > 0


async def end_mcp_grants_for_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, reason: str, now: datetime
) -> int:
    """End every live grant of `pubkey`: how many ended."""
    result = cast(
        CursorResult,
        await db.execute(
            update(McpGrant)
            .where(McpGrant.pubkey == pubkey, McpGrant.ended_at.is_(None))
            .values(ended_at=now, ended_reason=reason)
        ),
    )
    return result.rowcount


async def select_session_version_on_db(db: AsyncDBSession, pubkey: str) -> int:
    """The person's session version, read from PostgreSQL itself: no Redis
    cache (its 60 s are a window a sign-out-everywhere could slip through), and
    a store failure comes through as itself (`STORE_UNAVAILABLE`), never as
    `execute_db_statement`'s 500 carrying the SQL. 0 without an account row."""
    result = await db.execute(
        select(BrainstormNsec.session_version).where(BrainstormNsec.pubkey == pubkey)
    )
    return result.scalar_one_or_none() or 0


async def touch_mcp_grant_on_db(
    db: AsyncDBSession, grant_id: str, now: datetime
) -> None:
    await db.execute(
        update(McpGrant).where(McpGrant.id == grant_id).values(last_used_at=now)
    )


async def count_unused_mcp_clients_on_db(
    db: AsyncDBSession, created_after: datetime
) -> int:
    """Registrations no grant names, made since `created_after`: the ones the
    sweep (which forgets them after a day) hasn't reached. A range on
    `ix_mcp_client_created_at`, then the anti-join on those rows only."""
    result = await db.execute(
        select(func.count())
        .select_from(McpClient)
        .where(
            McpClient.created_at >= created_after,
            ~exists().where(McpGrant.client_id == McpClient.client_id),
        )
    )
    return int(result.scalar_one())


async def delete_unused_mcp_clients_on_db(
    db: AsyncDBSession, created_before: datetime
) -> int:
    """Registrations no grant names, made before `created_before`."""
    result = cast(
        CursorResult,
        await db.execute(
            delete(McpClient).where(
                McpClient.created_at < created_before,
                ~exists().where(McpGrant.client_id == McpClient.client_id),
            )
        ),
    )
    return result.rowcount


async def delete_stale_mcp_grants_on_db(db: AsyncDBSession, before: datetime) -> int:
    """Grants that ended, or whose refresh token lapsed, before `before`."""
    result = cast(
        CursorResult,
        await db.execute(
            delete(McpGrant).where(
                or_(McpGrant.ended_at < before, McpGrant.refresh_expires_at < before)
            )
        ),
    )
    return result.rowcount
