"""`blocked_pubkey` against Postgres: the held set, the merge on a second block, and
the zeroing bookkeeping it shares with `compromised_pubkey`."""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.core.database import async_session_factory, engine
from app.db_models import CompromisedPubkey
from app.repos.blocked_pubkey_repo import (
    delete_blocked_on_db,
    select_blocked_in_on_db,
    select_blocked_on_db,
    select_held_pubkeys_on_db,
    upsert_blocked_on_db,
)
from app.repos.compromised_pubkey_repo import (
    record_zero_report_on_db,
    select_zeroing_due_on_db,
)

pytestmark = pytest.mark.integration

BLOCKED, COMPROMISED, BOTH = "blocked-b", "blocked-c", "blocked-both"
OURS = {BLOCKED, COMPROMISED, BOTH}
LANDED = {"complete": True, "relay_read": True}


def test_blocked_accounts_are_held_zeroed_and_retried():
    async def body():
        await engine.dispose()
        async with async_session_factory() as db:
            try:
                await _scenario(db)
            finally:
                await db.rollback()
                await engine.dispose()

    asyncio.run(body())


async def _scenario(db):
    async def due() -> set[str]:
        found = await select_zeroing_due_on_db(
            db, timedelta(minutes=2), timedelta(minutes=10)
        )
        assert len(found) == len(set(found))
        return set(found) & OURS

    for pubkey in (COMPROMISED, BOTH):
        db.add(CompromisedPubkey(pubkey=pubkey, proof_event={}, proof_event_id="x"))
    await db.flush()
    for pubkey in (BLOCKED, BOTH):
        await upsert_blocked_on_db(db, pubkey, "CASE-1", "admin")

    assert await select_held_pubkeys_on_db(db) & OURS == OURS
    assert await select_blocked_in_on_db(db, sorted(OURS)) == {BLOCKED, BOTH}

    # Blocking again without a case number keeps the one on file.
    row = await upsert_blocked_on_db(db, BLOCKED, None, "other")
    await db.refresh(row)
    assert (row.case_ref, row.added_by) == ("CASE-1", "other")

    # Just asked for: given time to report. Later, due, once each.
    assert await due() == set()
    for table in ("blocked_pubkey", "compromised_pubkey"):
        await db.execute(
            text(f"UPDATE {table} SET zero_requested_at = now() - interval '1 hour'")
        )
    assert await due() == OURS

    # One report settles an account on both lists.
    for pubkey in OURS:
        await record_zero_report_on_db(db, pubkey, LANDED)
    assert await due() == set()

    await record_zero_report_on_db(db, BLOCKED, {"error": "relay down"})
    assert await due() == set()  # not before the retry delay
    await db.execute(
        text("UPDATE blocked_pubkey SET last_zeroed_at = now() - interval '11 minutes'")
    )
    assert await due() == {BLOCKED}

    assert await delete_blocked_on_db(db, BLOCKED)
    assert not await delete_blocked_on_db(db, BLOCKED)
    assert await select_blocked_on_db(db, BLOCKED) is None
    # Unblocked, but its key is still compromised: still held.
    assert await delete_blocked_on_db(db, BOTH)
    assert await select_held_pubkeys_on_db(db) & OURS == {COMPROMISED, BOTH}
