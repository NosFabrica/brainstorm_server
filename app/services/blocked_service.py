"""Blocked accounts: not shown by our services, and held at rank 0.

An admin adds an account to `blocked_pubkey` (`/admin/blocked`). GrapeRank then
treats it as it does a compromised one (`compromised_service`): every Observer's
Trusted Assertion about it is re-signed at rank 0 now, no later run brings its
score back, and what it follows, mutes or reports counts for nothing. Brainstorm-UI
drops what it published, by asking the public `/blocked` check.

Unlike the compromised list, this one is private. The check answers yes or no for
the accounts asked about and never says why; there is no public list, and the row
itself holds only a case number. What the account did belongs in the case file, not
in this database, its logs or an answer.

It hides the account from our own surfaces only. Its events stay on every relay
that holds them until each relay bans it.
"""

import time

from app.core.database import db_session
from app.core.loggr import loggr
from app.db_models import BlockedPubkey
from app.repos.blocked_pubkey_repo import (
    delete_blocked_on_db,
    list_blocked_on_db,
    select_blocked_in_on_db,
    select_blocked_on_db,
    select_blocked_pubkeys_on_db,
    upsert_blocked_on_db,
)
from app.services.compromised_authors import forget_compromised_authors

logger = loggr.get_logger(__name__)

# How much of a blocked pubkey `/blocked/prefixes` gives away: 3 hex characters
# are 1 in 4096, so each matches hundreds of accounts or more besides the blocked one.
PREFIX_LENGTH = 3

# Every visit asks for the prefixes, signed in or not, so they are kept this long
# in-process. Another pod learns of a change by then; a failed read is not kept.
PREFIX_CACHE_SECONDS = 30.0
_prefixes: tuple[float, list[str]] | None = None


def forget_blocked_prefixes() -> None:
    global _prefixes
    _prefixes = None


async def check_blocked(pubkeys: list[str]) -> list[tuple[str, bool]]:
    """(pubkey, blocked) for each, in the order asked."""
    async with db_session() as db:
        blocked = await select_blocked_in_on_db(db, pubkeys)
    return [(pk, pk in blocked) for pk in pubkeys]


async def blocked_prefixes() -> list[str]:
    """The starts of the blocked pubkeys, so a client asks only about accounts
    that could be blocked and shows everyone else without waiting."""
    global _prefixes
    if _prefixes is not None and time.monotonic() < _prefixes[0]:
        return _prefixes[1]
    async with db_session() as db:
        blocked = await select_blocked_pubkeys_on_db(db)
    prefixes = sorted({pk[:PREFIX_LENGTH] for pk in blocked})
    _prefixes = (time.monotonic() + PREFIX_CACHE_SECONDS, prefixes)
    return prefixes


async def list_blocked() -> list[BlockedPubkey]:
    async with db_session() as db:
        return await list_blocked_on_db(db)


async def get_blocked(pubkey: str) -> BlockedPubkey | None:
    async with db_session() as db:
        return await select_blocked_on_db(db, pubkey)


async def add_blocked(
    pubkey: str, case_ref: str | None, added_by: str | None
) -> BlockedPubkey:
    """Record the account, committed before returning: every later run holds it at
    0 from then on. The caller zeroes it (`compromised_service.zero_now`)."""
    async with db_session() as db:
        row = await upsert_blocked_on_db(db, pubkey, case_ref, added_by)
        await db.commit()
        forget_compromised_authors()
        forget_blocked_prefixes()
        await db.refresh(row)
    logger.info(f"blocked {pubkey} by {added_by}")
    return row


async def remove_blocked(pubkey: str, removed_by: str | None) -> bool:
    """Show the account again and stop holding it at 0. Its score and its own
    ratings come back as a compromised account's do
    (`compromised_service.remove_compromised`)."""
    async with db_session() as db:
        removed = await delete_blocked_on_db(db, pubkey)
        await db.commit()
        forget_compromised_authors()
        forget_blocked_prefixes()
    if removed:
        logger.info(f"unblocked {pubkey} by {removed_by}")
    return removed
