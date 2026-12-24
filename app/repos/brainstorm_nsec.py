from datetime import datetime
from typing import cast

from nostr_sdk import Keys  # type: ignore
from sqlalchemy import select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession
from sqlalchemy.orm import defer

from app.core.database import execute_db_statement, handle_no_data
from app.core.loggr import loggr
from app.core.score_algorithms import DEFAULT_SCORE_ALGORITHM
from app.db_models import BrainstormNsec, Scheduling, SchedulingSource
from app.repos.scheduling_repo import get_default_scheduling_on_db, get_scheduling_on_db
from app.utils.assistant_nip05 import compute_assistant_nip05_local_part
from app.utils.datetimes import as_naive_utc, utc_now
from app.utils.encryption import decrypt_nsec, encrypt_nsec
from app.utils.nostr import generate_random_nsec

logger = loggr.get_logger(__name__)


def _plaintext_nsec(nsec: str, encrypted_nsec: str | None) -> str:
    """Prefer encrypted_nsec if present, otherwise fall back to plaintext nsec."""
    if encrypted_nsec:
        return decrypt_nsec(encrypted_nsec)
    return nsec


def _resolve_plaintext_nsec(row: BrainstormNsec) -> str:
    return _plaintext_nsec(row.nsec, row.encrypted_nsec)


def _assistant_pubkey(nsec: str, encrypted_nsec: str | None) -> str:
    """The Assistant pubkey: the public half of the row's nsec (not the owner
    `pubkey` column). Raises when the nsec won't decrypt or parse."""
    plaintext = _plaintext_nsec(nsec, encrypted_nsec)
    return Keys.parse(secret_key=plaintext).public_key().to_hex()


async def get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> tuple[BrainstormNsec, bool]:
    # Defer the heavy columns nobody on this path needs — most notably
    # last_published_pubkeys (LargeBinary, ~3MB for a big observer). Callers only
    # read nsec/pubkey/timestamps; deferring keeps the per-call SELECT off the
    # multi-MB blob. (Mirrors select_brainstorm_nsec_history_fields_on_db.)
    stmt = (
        select(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .options(
            defer(BrainstormNsec.last_published_pubkeys),
            defer(BrainstormNsec.last_published_graperank_request_id),
            defer(BrainstormNsec.graperank_custom_params),
        )
    )
    existing_data = await execute_db_statement(db, stmt, __name__)
    result: BrainstormNsec | None = existing_data.scalar_one_or_none()
    if result:
        result.nsec = _resolve_plaintext_nsec(result)
        return result, False

    # Create new one - dual-write: plaintext in nsec, encrypted in encrypted_nsec
    nsec = generate_random_nsec()
    assistant_pubkey = _assistant_pubkey(nsec, None)
    instance = BrainstormNsec(
        pubkey=pubkey,
        nsec=nsec,
        encrypted_nsec=encrypt_nsec(nsec),
        assistant_pubkey=assistant_pubkey,
        nip05_local_part=compute_assistant_nip05_local_part(assistant_pubkey),
    )

    db.add(instance)

    await db.flush()
    await db.refresh(instance)

    return instance, True


async def update_last_time_triggered_graperank_on_db(
    db: AsyncDBSession,
    pubkey: str,
    when: datetime | None = None,
) -> None:
    when = when or utc_now()

    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(last_time_triggered_graperank=when)
    )

    await db.execute(statement)


async def update_last_time_calculated_graperank_on_db(
    db: AsyncDBSession,
    pubkey: str,
    when: datetime | None = None,
) -> None:
    when = when or utc_now()

    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(last_time_calculated_graperank=when)
    )

    await db.execute(statement)


async def update_last_time_published_graperank_on_db(
    db: AsyncDBSession,
    pubkey: str,
    when: datetime | None = None,
) -> None:
    when = when or utc_now()
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(last_time_published_graperank=when)
    )
    await db.execute(statement)


async def set_treasure_map_on_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, on: bool
) -> None:
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(treasure_map_on=on)
    )
    await db.execute(statement)


async def update_assistant_kind0_published_at_on_db(
    db: AsyncDBSession,
    pubkey: str,
    when: datetime | None = None,
) -> None:
    when = when or utc_now()
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(assistant_kind0_published_at=when)
    )
    await db.execute(statement)


async def get_graperank_preset_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> str | None:
    statement = select(BrainstormNsec.graperank_preset).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none()


async def get_score_algorithm_by_pubkey_on_db(db: AsyncDBSession, pubkey: str) -> str:
    """The algorithm [pubkey]'s runs use; the default for an Observer with no row yet."""
    statement = select(BrainstormNsec.score_algorithm).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none() or DEFAULT_SCORE_ALGORITHM


async def set_score_algorithm_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, algorithm: str
) -> None:
    await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
    await db.execute(
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(score_algorithm=algorithm)
    )


async def set_graperank_preset_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, preset: str
) -> None:
    await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(graperank_preset=preset)
    )
    await db.execute(statement)


async def get_graperank_custom_params_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> dict | None:
    statement = select(BrainstormNsec.graperank_custom_params).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none()


async def set_graperank_custom_params_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str, params: dict
) -> None:
    await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(graperank_custom_params=params)
    )
    await db.execute(statement)


async def clear_graperank_custom_params_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> None:
    await db.execute(
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(graperank_custom_params=None)
    )


# 32-byte raw nostr pubkey, packed back-to-back (no separator) for compact storage.
_PUBKEY_BYTES = 32


def _pack_pubkeys(pubkeys: list[str]) -> bytes:
    return bytes.fromhex("".join(pubkeys))


def _unpack_pubkeys(blob: bytes | None) -> list[str]:
    if not blob:
        return []
    digits, size = blob.hex(), 2 * _PUBKEY_BYTES
    return [digits[i : i + size] for i in range(0, len(digits), size)]


def holds_pubkey(blob: bytes | None, pubkey: str) -> bool:
    """Whether a packed `last_published_pubkeys` blob lists `pubkey` — at a
    32-byte boundary, so a match straddling two entries doesn't count."""
    if not blob:
        return False
    needle = bytes.fromhex(pubkey)
    i = blob.find(needle)
    while i != -1:
        if i % _PUBKEY_BYTES == 0:
            return True
        i = blob.find(needle, i + 1)
    return False


async def select_observers_publishing_on_db(
    db: AsyncDBSession, pubkey: str, observer: str | None = None
) -> set[str]:
    """Observers whose `last_published_pubkeys` lists `pubkey`. Postgres finds
    the candidate rows; only those blobs are read, to check the boundary."""
    stmt = select(BrainstormNsec.pubkey, BrainstormNsec.last_published_pubkeys).where(
        text("position(:needle IN last_published_pubkeys) > 0").bindparams(
            needle=bytes.fromhex(pubkey)
        )
    )
    if observer:
        stmt = stmt.where(BrainstormNsec.pubkey == observer)
    rows = (await db.execute(stmt)).all()
    return {obs for obs, blob in rows if holds_pubkey(blob, pubkey)}


async def select_observer_signers_on_db(
    db: AsyncDBSession, observer: str | None = None
) -> list[tuple[str, str | None]]:
    """`(observer, assistant_pubkey)` for every Observer (or one): the key its
    TAs are signed with, as stored — null only until the startup backfill. No
    nsec is read."""
    stmt = select(BrainstormNsec.pubkey, BrainstormNsec.assistant_pubkey)
    if observer:
        stmt = stmt.where(BrainstormNsec.pubkey == observer)
    return [(pk, signer) for pk, signer in (await db.execute(stmt)).all()]


async def select_observer_nsecs_on_db(
    db: AsyncDBSession, observers: list[str]
) -> list[tuple[str, str]]:
    """`(observer, plaintext nsec)` for these Observers; the multi-MB blob is not
    read. A row whose nsec won't decrypt is logged and skipped."""
    if not observers:
        return []
    stmt = select(
        BrainstormNsec.pubkey, BrainstormNsec.nsec, BrainstormNsec.encrypted_nsec
    ).where(BrainstormNsec.pubkey.in_(observers))
    out = []
    for pubkey, nsec, encrypted in (await db.execute(stmt)).all():
        try:
            out.append((pubkey, _plaintext_nsec(nsec, encrypted)))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"nsec for observer {pubkey} won't decrypt: {e}")
    return out


async def get_last_published_pubkeys_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> list[str]:
    statement = select(BrainstormNsec.last_published_pubkeys).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return _unpack_pubkeys(result.scalar_one_or_none())


async def update_last_published_pubkeys_by_pubkey_on_db(
    db: AsyncDBSession,
    pubkey: str,
    published_pubkeys: list[str],
    graperank_request_id: int,
) -> None:
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(
            last_published_pubkeys=_pack_pubkeys(published_pubkeys),
            last_published_graperank_request_id=graperank_request_id,
        )
    )
    await db.execute(statement)


async def get_scheduling_for_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> Scheduling | None:
    """The scheduling policy in effect for a user: their explicit assignment,
    else the default policy. Unset / pre-existing users resolve to the default.
    """
    statement = select(BrainstormNsec.scheduling_id).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    scheduling_id = result.scalar_one_or_none()
    if scheduling_id is not None:
        row = await get_scheduling_on_db(db, scheduling_id)
        if row is not None:
            return row
    return await get_default_scheduling_on_db(db)


async def bulk_set_scheduling_for_pubkeys_on_db(
    db: AsyncDBSession, pubkeys: list[str], scheduling_id: int, *, source: str
) -> int:
    """Assign many users to a policy in one statement; returns rows updated.

    Writes `source` for the same reason the single-user setter does — leaving it
    stale here would let billing overwrite a policy an admin had just bulk-assigned.
    """
    if not pubkeys:
        return 0
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey.in_(pubkeys))
        .values(scheduling_id=scheduling_id, scheduling_source=source)
    )
    result = await db.execute(statement)
    # DML results are CursorResult at runtime; the base Result stub lacks rowcount.
    return cast(CursorResult, result).rowcount


async def is_billing_blocked_on_db(db: AsyncDBSession, pubkey: str) -> bool:
    """Whether this user is barred from paid entitlement, payment notwithstanding."""
    statement = select(BrainstormNsec.billing_blocked).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return bool(result.scalar_one_or_none())


async def get_assigned_scheduling_id_on_db(
    db: AsyncDBSession, pubkey: str
) -> int | None:
    """The explicit assignment only — None means the default policy applies."""
    statement = select(BrainstormNsec.scheduling_id).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none()


async def set_billing_blocked_on_db(
    db: AsyncDBSession, pubkey: str, blocked: bool
) -> bool:
    """Bar (or re-admit) a user from paid entitlement. False if no such user."""
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(billing_blocked=blocked)
    )
    result = await db.execute(statement)
    # DML results are CursorResult at runtime; the base Result stub lacks rowcount.
    return cast(CursorResult, result).rowcount > 0


async def get_scheduling_source_on_db(db: AsyncDBSession, pubkey: str) -> str:
    """Who put this user on their policy: default | billing | admin."""
    statement = select(BrainstormNsec.scheduling_source).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none() or SchedulingSource.DEFAULT.value


async def set_scheduling_for_pubkey_on_db(
    db: AsyncDBSession,
    pubkey: str,
    scheduling_id: int | None,
    *,
    source: str,
) -> None:
    """Assign a user to a scheduling policy (auto-creating the row if absent).

    The single seam anything — admin CRUD, billing — reuses to move a user
    between policies. NULL `scheduling_id` returns them to the default policy.

    `source` is required rather than defaulted: it records who decided, and
    billing declines to overrule 'admin'. A caller that silently inherited a
    default would opt that user out of billing forever.
    """
    await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(scheduling_id=scheduling_id, scheduling_source=source)
    )
    await db.execute(statement)


async def increment_runs_since_full_on_db(db: AsyncDBSession, pubkey: str) -> None:
    """Count one more scheduled delta toward the every-Nth full backstop."""
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(runs_since_full=BrainstormNsec.runs_since_full + 1)
    )
    await db.execute(statement)


async def reset_runs_since_full_on_db(db: AsyncDBSession, pubkey: str) -> None:
    """Clear the backstop counter after a successful full run (sink in sync)."""
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(runs_since_full=0)
    )
    await db.execute(statement)


async def get_last_neo4j_cleanup_at_on_db(
    db: AsyncDBSession, pubkey: str
) -> datetime | None:
    statement = select(BrainstormNsec.last_neo4j_cleanup_at).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return as_naive_utc(result.scalar_one_or_none())


async def mark_neo4j_cleanup_on_db(db: AsyncDBSession, pubkey: str) -> None:
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(last_neo4j_cleanup_at=utc_now())
    )
    await db.execute(statement)


async def brainstorm_nsec_exists_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> bool:
    statement = select(BrainstormNsec.pubkey).where(BrainstormNsec.pubkey == pubkey)
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none() is not None


async def select_existing_pubkeys_on_db(
    db: AsyncDBSession, pubkeys: list[str]
) -> set[str]:
    if not pubkeys:
        return set()
    statement = select(BrainstormNsec.pubkey).where(BrainstormNsec.pubkey.in_(pubkeys))
    result = await execute_db_statement(db, statement, __name__)
    return set(result.scalars().all())


async def get_pov_availability_fields_on_db(
    db: AsyncDBSession, pubkey: str
) -> tuple[bool, bool]:
    """Availability signals for the Open Ranking pov gate, without touching
    nsec columns: `(row_exists, graperank_calculated)`. A missing row returns
    `(False, False)`.
    """
    statement = select(BrainstormNsec.last_time_calculated_graperank).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    row = result.first()
    if row is None:
        return False, False
    return True, row[0] is not None


async def select_assistant_pubkey_by_nip05_local_part_on_db(
    db: AsyncDBSession, local_part: str
) -> str | None:
    """The Assistant pubkey whose NIP-05 local-part is ``local_part``, if any."""
    statement = (
        select(BrainstormNsec.assistant_pubkey)
        .where(BrainstormNsec.nip05_local_part == local_part)
        .limit(1)
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none()


async def backfill_assistant_identities_on_db(db: AsyncDBSession) -> int:
    """Fill ``assistant_pubkey`` / ``nip05_local_part`` on rows that predate them.

    Idempotent; a row whose nsec won't decrypt or parse is logged and left null.
    Returns how many rows were filled.
    """
    statement = select(
        BrainstormNsec.pubkey, BrainstormNsec.nsec, BrainstormNsec.encrypted_nsec
    ).where(BrainstormNsec.assistant_pubkey.is_(None))
    result = await execute_db_statement(db, statement, __name__)

    filled = 0
    for owner, nsec, encrypted_nsec in result.all():
        try:
            assistant_pubkey = _assistant_pubkey(nsec, encrypted_nsec)
        except Exception as e:
            logger.error(f"Skipping brainstorm_nsec row {owner}: unusable nsec: {e}")
            continue
        await execute_db_statement(
            db,
            update(BrainstormNsec)
            .where(BrainstormNsec.pubkey == owner)
            .values(
                assistant_pubkey=assistant_pubkey,
                nip05_local_part=compute_assistant_nip05_local_part(assistant_pubkey),
            ),
            __name__,
        )
        filled += 1
    return filled


async def select_brainstorm_nsec_by_pubkey_on_db(
    db: AsyncDBSession, pubkey: str
) -> BrainstormNsec:
    # Callers here only read nsec/pubkey/timestamps. Defer the heavy columns —
    # last_published_pubkeys (LargeBinary, can be multi-MB) plus the JSONB params
    # and back-link nobody on this path touches.
    statement = (
        select(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .options(
            defer(BrainstormNsec.last_published_pubkeys),
            defer(BrainstormNsec.last_published_graperank_request_id),
            defer(BrainstormNsec.graperank_preset),
            defer(BrainstormNsec.graperank_custom_params),
        )
    )

    existing_data = await execute_db_statement(db, statement, __name__)
    result: BrainstormNsec | None = existing_data.scalars().first()

    handle_no_data(result)
    assert result

    result.nsec = _resolve_plaintext_nsec(result)
    return result


async def select_brainstorm_nsec_history_fields_on_db(
    db: AsyncDBSession, pubkey: str
) -> BrainstormNsec:
    # Skip large columns not needed by the user-history converter — most notably
    # last_published_pubkeys (LargeBinary, can be 100s of KB) and graperank_custom_params (JSONB).
    statement = (
        select(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .options(
            defer(BrainstormNsec.last_published_pubkeys),
            defer(BrainstormNsec.last_published_graperank_request_id),
            defer(BrainstormNsec.graperank_preset),
            defer(BrainstormNsec.graperank_custom_params),
        )
    )

    existing_data = await execute_db_statement(db, statement, __name__)
    result: BrainstormNsec | None = existing_data.scalars().first()

    handle_no_data(result)
    assert result

    result.nsec = _resolve_plaintext_nsec(result)
    return result


async def get_session_version_on_db(db: AsyncDBSession, pubkey: str) -> int:
    statement = select(BrainstormNsec.session_version).where(
        BrainstormNsec.pubkey == pubkey
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none() or 0


async def bump_session_version_on_db(db: AsyncDBSession, pubkey: str) -> int | None:
    """Returns the new version, or None when the user has no row."""
    statement = (
        update(BrainstormNsec)
        .where(BrainstormNsec.pubkey == pubkey)
        .values(session_version=BrainstormNsec.session_version + 1)
        .returning(BrainstormNsec.session_version)
    )
    result = await execute_db_statement(db, statement, __name__)
    return result.scalar_one_or_none()
