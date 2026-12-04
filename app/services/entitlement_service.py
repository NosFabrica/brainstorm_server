"""A user's Policy assignment as billing and operators change it: the Policy
they are on, who put them there (`scheduling_source`) and whether billing may
grant (`billing_blocked`). The one statement of "billing never overrules an
admin". Every write is made under the user's row lock; nothing here commits.
"""

import enum
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import SchedulingSource
from app.repos.brainstorm_nsec import (
    brainstorm_nsec_exists_by_pubkey_on_db,
    bulk_set_scheduling_for_pubkeys_on_db,
    get_scheduling_source_on_db,
    is_billing_blocked_on_db,
    select_existing_pubkeys_on_db,
    set_billing_blocked_on_db,
    set_scheduling_for_pubkey_on_db,
)
from app.repos.user_subscription_repo import (
    clear_granted_scheduling_on_db,
    lock_user_for_update_on_db,
    lock_users_for_update_on_db,
)


class EntitlementDecision(enum.Enum):
    """What a status says to do with the user's policy."""

    GRANT = "grant"
    HOLD = "hold"
    REVOKE = "revoke"


class EntitlementReason(enum.Enum):
    GRANTED = "granted"
    REVOKED = "revoked"
    HELD = "held"
    BLOCKED = "blocked"
    ADMIN_OVERRIDE = "admin_override"
    NO_REFERENCE = "no_reference"
    UNKNOWN_USER = "unknown_user"
    UNKNOWN_PLAN = "unknown_plan"
    UNKNOWN_SUBSCRIPTION = "unknown_subscription"
    REFERENCE_MISMATCH = "reference_mismatch"
    BUSY = "busy"
    # Decided by an admin, never returned by `apply_entitlement`: a signup that
    # named nobody, attached by hand to the person who made it, or written off
    # as not a customer.
    ATTRIBUTED = "attributed"
    DISMISSED = "dismissed"


@dataclass(frozen=True)
class Resolution:
    """Everything decided, before anything is written.

    Pulling the truth table out of the write path is the point: which of
    (decision, blocked, admin_held) produces which effect is one readable
    function rather than a sequence of interleaved conditionals.
    """

    write_policy: bool
    scheduling_id: int | None
    source: str | None
    granted_scheduling_id: int | None
    reason: EntitlementReason


def resolve_entitlement(
    decision: EntitlementDecision,
    *,
    blocked: bool,
    admin_held: bool,
    plan_scheduling_id: int,
    existing_granted: int | None,
) -> Resolution:
    """The whole truth table, in one place. Pure."""
    if decision is EntitlementDecision.GRANT:
        if blocked:
            return Resolution(
                write_policy=False,
                scheduling_id=None,
                source=None,
                granted_scheduling_id=existing_granted,
                reason=EntitlementReason.BLOCKED,
            )
        # Billing never erases an admin grant: the user gets what they are
        # paying for, and the comp's protection from a later lapse survives it.
        # Overwriting the source here would let the next `expired` revoke them.
        source = (
            SchedulingSource.ADMIN.value
            if admin_held
            else SchedulingSource.BILLING.value
        )
        return Resolution(
            write_policy=True,
            scheduling_id=plan_scheduling_id,
            source=source,
            granted_scheduling_id=plan_scheduling_id,
            reason=EntitlementReason.GRANTED,
        )

    if decision is EntitlementDecision.REVOKE:
        if admin_held:
            return Resolution(
                write_policy=False,
                scheduling_id=None,
                source=None,
                granted_scheduling_id=existing_granted,
                reason=EntitlementReason.ADMIN_OVERRIDE,
            )
        # Back to the default policy and out of billing's hands — the same state
        # as a user who never subscribed.
        return Resolution(
            write_policy=True,
            scheduling_id=None,
            source=SchedulingSource.DEFAULT.value,
            granted_scheduling_id=None,
            reason=EntitlementReason.REVOKED,
        )

    # HOLD carries the previous grant forward: the policy is untouched, so the
    # record of what they hold must be too.
    return Resolution(
        write_policy=False,
        scheduling_id=None,
        source=None,
        granted_scheduling_id=existing_granted,
        reason=EntitlementReason.HELD,
    )


def is_admin_held(source: str) -> bool:
    return source == SchedulingSource.ADMIN.value


class UserLock(enum.Enum):
    HELD = "held"
    BUSY = "busy"
    MISSING = "missing"


async def lock_user(
    db: AsyncDBSession, pubkey: str, *, yield_if_busy: bool = False
) -> UserLock:
    """Take the user's row lock until the transaction ends. Waits for it unless
    `yield_if_busy`, which answers BUSY instead."""
    if await lock_user_for_update_on_db(db, pubkey, skip_locked=yield_if_busy):
        return UserLock.HELD
    if yield_if_busy and await brainstorm_nsec_exists_by_pubkey_on_db(db, pubkey):
        return UserLock.BUSY
    return UserLock.MISSING


def _busy() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="This user is being updated right now. Nothing was changed; try again.",
    )


async def _lock_for_operator(db: AsyncDBSession, pubkey: str) -> None:
    # Refused rather than queued: the holder may be mid-read of Flash, about to
    # write a source it decided before this change existed.
    if await lock_user(db, pubkey, yield_if_busy=True) is UserLock.BUSY:
        raise _busy()


async def apply_decision(
    db: AsyncDBSession,
    pubkey: str,
    decision: EntitlementDecision,
    *,
    plan_scheduling_id: int,
    existing_granted: int | None,
) -> Resolution:
    """Apply what a subscription's status means to the user's Policy. The
    caller holds the lock, and records `granted_scheduling_id` from the result
    on the subscription in the same transaction."""
    resolution = resolve_entitlement(
        decision,
        blocked=await is_billing_blocked_on_db(db, pubkey),
        admin_held=is_admin_held(await get_scheduling_source_on_db(db, pubkey)),
        plan_scheduling_id=plan_scheduling_id,
        existing_granted=existing_granted,
    )
    if resolution.write_policy and resolution.source is not None:
        await set_scheduling_for_pubkey_on_db(
            db, pubkey, resolution.scheduling_id, source=resolution.source
        )
    return resolution


async def _return_to_default(db: AsyncDBSession, pubkey: str) -> None:
    await set_scheduling_for_pubkey_on_db(
        db, pubkey, None, source=SchedulingSource.DEFAULT.value
    )
    await clear_granted_scheduling_on_db(db, pubkey)


async def revoke_billing_grant(db: AsyncDBSession, pubkey: str) -> bool:
    """Back to the default Policy, grant forgotten. False, and nothing written,
    when an admin put them where they are. The caller holds the lock."""
    if is_admin_held(await get_scheduling_source_on_db(db, pubkey)):
        return False
    await _return_to_default(db, pubkey)
    return True


async def set_blocked(db: AsyncDBSession, pubkey: str, blocked: bool) -> bool:
    """Bar the user from paid entitlement, or lift the bar. True if a Policy
    billing had granted was taken back; unblocking grants nothing itself.
    409 while someone else holds the user."""
    await _lock_for_operator(db, pubkey)
    await set_billing_blocked_on_db(db, pubkey, blocked)
    if not blocked:
        return False
    # A user on the default Policy loses nothing by being blocked.
    if await get_scheduling_source_on_db(db, pubkey) != SchedulingSource.BILLING.value:
        return False
    await _return_to_default(db, pubkey)
    return True


async def admin_assign(db: AsyncDBSession, pubkey: str, scheduling_id: int) -> None:
    """Put the user on a Policy by hand; billing will not move them off it.
    409 while someone else holds the user."""
    await _lock_for_operator(db, pubkey)
    await set_scheduling_for_pubkey_on_db(
        db, pubkey, scheduling_id, source=SchedulingSource.ADMIN.value
    )


async def admin_release(db: AsyncDBSession, pubkey: str) -> None:
    """Drop the admin's assignment: default Policy, and billing may act again.
    409 while someone else holds the user."""
    await _lock_for_operator(db, pubkey)
    await set_scheduling_for_pubkey_on_db(
        db, pubkey, None, source=SchedulingSource.DEFAULT.value
    )


@dataclass(frozen=True)
class BulkAssignment:
    assigned: int
    skipped: list[str]


async def admin_assign_many(
    db: AsyncDBSession, pubkeys: list[str], scheduling_id: int
) -> BulkAssignment:
    """Put every user we can lock on a Policy by hand. Users someone else holds
    are left as they were and named in `skipped`; unknown pubkeys are ignored."""
    held = await lock_users_for_update_on_db(db, pubkeys)
    assigned = await bulk_set_scheduling_for_pubkeys_on_db(
        db, sorted(held), scheduling_id, source=SchedulingSource.ADMIN.value
    )
    existing = await select_existing_pubkeys_on_db(db, pubkeys)
    return BulkAssignment(assigned=assigned, skipped=sorted(existing - held))
