"""The Brainstorm MCP's OAuth clients and grants (`mcp_client`, `mcp_grant`).

ADR public-mcp/0001. Only hashes of refresh tokens are stored. Nothing here
commits: `services/mcp_oauth_service.py` commits before it answers.
"""

from datetime import datetime
from typing import cast

from sqlalchemy import CursorResult, delete, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import McpClient, McpGrant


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


async def lock_mcp_grant_by_refresh_hash_on_db(
    db: AsyncDBSession, refresh_hash: str
) -> McpGrant | None:
    """The grant whose live refresh token hashes to `refresh_hash`, locked until
    commit: two refreshes with one token can't both rotate it."""
    result = await db.execute(
        select(McpGrant).where(McpGrant.refresh_hash == refresh_hash).with_for_update()
    )
    return result.scalar_one_or_none()


async def lock_mcp_grant_by_prev_refresh_hash_on_db(
    db: AsyncDBSession, refresh_hash: str
) -> McpGrant | None:
    """The grant whose replaced refresh token hashes to `refresh_hash`, locked."""
    result = await db.execute(
        select(McpGrant)
        .where(McpGrant.prev_refresh_hash == refresh_hash)
        .with_for_update()
    )
    return result.scalars().first()


async def lock_mcp_grant_by_superseded_refresh_hash_on_db(
    db: AsyncDBSession, refresh_hash: str
) -> McpGrant | None:
    """The grant whose refresh token was superseded by a retry within the reuse
    grace (never handed out again), locked."""
    result = await db.execute(
        select(McpGrant)
        .where(McpGrant.superseded_refresh_hash == refresh_hash)
        .with_for_update()
    )
    return result.scalars().first()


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
    expires_at: datetime,
    now: datetime,
) -> None:
    await db.execute(
        update(McpGrant)
        .where(McpGrant.id == grant_id)
        .values(
            refresh_hash=new_hash,
            prev_refresh_hash=old_hash,
            refresh_rotated_at=now,
            refresh_expires_at=expires_at,
            last_used_at=now,
        )
    )


async def retry_mcp_refresh_on_db(
    db: AsyncDBSession,
    grant_id: str,
    *,
    new_hash: str,
    superseded_hash: str,
    expires_at: datetime,
    now: datetime,
) -> None:
    """A refresh retried within the reuse grace: a new live token, the one it
    replaces remembered as superseded; the previous token and the time of the
    rotation stay, so the grace isn't extended by retrying."""
    await db.execute(
        update(McpGrant)
        .where(McpGrant.id == grant_id)
        .values(
            refresh_hash=new_hash,
            superseded_refresh_hash=superseded_hash,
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


async def touch_mcp_grant_on_db(
    db: AsyncDBSession, grant_id: str, now: datetime
) -> None:
    await db.execute(
        update(McpGrant).where(McpGrant.id == grant_id).values(last_used_at=now)
    )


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
