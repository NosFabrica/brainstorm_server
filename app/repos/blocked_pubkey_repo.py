"""Accounts our services don't show (`blocked_pubkey`), and the set held at 0:
those and the compromised ones."""

from typing import cast

from sqlalchemy import delete, func, select, union
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import BlockedPubkey, CompromisedPubkey


async def select_held_pubkeys_on_db(db: AsyncDBSession) -> set[str]:
    """Every account held at rank 0, compromised or blocked: what the pipeline
    reads. It never says which, so nothing downstream can tell a blocked account
    from a compromised one."""
    result = await db.execute(
        union(select(CompromisedPubkey.pubkey), select(BlockedPubkey.pubkey))
    )
    return set(result.scalars().all())


async def select_blocked_pubkeys_on_db(db: AsyncDBSession) -> set[str]:
    result = await db.execute(select(BlockedPubkey.pubkey))
    return set(result.scalars().all())


async def select_blocked_in_on_db(db: AsyncDBSession, pubkeys: list[str]) -> set[str]:
    """Which of `pubkeys` are blocked (a primary-key lookup)."""
    result = await db.execute(
        select(BlockedPubkey.pubkey).where(BlockedPubkey.pubkey.in_(pubkeys))
    )
    return set(result.scalars().all())


async def select_blocked_on_db(db: AsyncDBSession, pubkey: str) -> BlockedPubkey | None:
    result = await db.execute(
        select(BlockedPubkey).where(BlockedPubkey.pubkey == pubkey)
    )
    return result.scalar_one_or_none()


async def list_blocked_on_db(db: AsyncDBSession) -> list[BlockedPubkey]:
    result = await db.execute(
        select(BlockedPubkey).order_by(BlockedPubkey.created_at.desc())
    )
    return list(result.scalars().all())


async def upsert_blocked_on_db(
    db: AsyncDBSession, pubkey: str, case_ref: str | None, added_by: str | None
) -> BlockedPubkey:
    """Insert, or ask for the zeroing again; no `case_ref` keeps the stored one."""
    stmt = insert(BlockedPubkey).values(
        pubkey=pubkey, case_ref=case_ref, added_by=added_by
    )
    upsert = stmt.on_conflict_do_update(
        index_elements=[BlockedPubkey.pubkey],
        set_={
            "case_ref": func.coalesce(stmt.excluded.case_ref, BlockedPubkey.case_ref),
            "added_by": stmt.excluded.added_by,
            "updated_at": func.now(),
            "zero_requested_at": func.now(),
        },
    ).returning(BlockedPubkey)
    result = await db.execute(upsert)
    return result.scalar_one()


async def delete_blocked_on_db(db: AsyncDBSession, pubkey: str) -> bool:
    result = cast(
        CursorResult,
        await db.execute(delete(BlockedPubkey).where(BlockedPubkey.pubkey == pubkey)),
    )
    return bool(result.rowcount)
