"""A user's paid tier, and the only code that changes it.

Four facts make it up: the scheduling policy the user is on, who put them
there (`scheduling_source`), whether billing is barred from granting
(`billing_blocked`), and what billing last granted (`granted_scheduling_id` on
the subscription record). Callers name what they want done; the rule that
billing never overrules an admin lives here and nowhere else.

Every change is made under the user's row lock (`hold`), so two writers
cannot each act on what the other is about to overwrite. Billing's writers take
it themselves, before they read what they decide from; an operator's take it
here, and are refused rather than queued while someone else holds it.

Nothing here commits. The caller's transaction decides what lands together —
the grant path commits the policy with the subscription record, the sweep
commits per subscriber — and its end is what releases the lock.
"""

import enum
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import SchedulingSource
from app.repos.brainstorm_nsec import (
    get_or_create_brainstorm_observer_nsec_by_pubkey_on_db,
    get_scheduling_source_on_db,
    is_billing_blocked_on_db,
    set_billing_blocked_on_db,
    set_scheduling_for_pubkey_on_db,
)
from app.repos.user_subscription_repo import (
    clear_granted_scheduling_on_db,
    lock_user_for_update_on_db,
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


class EntitlementBusy(Exception):
    """Billing is reconciling this user right now; an admin's write would race it."""


def is_admin_held(source: str) -> bool:
    return source == SchedulingSource.ADMIN.value


async def hold(db: AsyncDBSession, pubkey: str, *, yield_if_busy: bool = False) -> bool:
    """Take the user's row lock until the transaction ends. False if we don't
    hold it: with `yield_if_busy` someone else does, otherwise no such user."""
    return await lock_user_for_update_on_db(db, pubkey, skip_locked=yield_if_busy)


async def settle(
    db: AsyncDBSession,
    pubkey: str,
    decision: EntitlementDecision,
    *,
    plan_scheduling_id: int,
    existing_granted: int | None,
) -> Resolution:
    """Apply what a subscription's status means to the user's policy. The
    caller holds the lock, taken before it read the subscription.

    Returns what was decided; `granted_scheduling_id` on it is what the caller
    records on the subscription, in the same transaction.
    """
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


async def revoke_billing_grant(db: AsyncDBSession, pubkey: str) -> bool:
    """Return the user to the default policy and forget the grant. False, and
    nothing written, when an admin put them where they are. The caller holds
    the lock, taken before it read what it judged lapsed."""
    if is_admin_held(await get_scheduling_source_on_db(db, pubkey)):
        return False
    await set_scheduling_for_pubkey_on_db(
        db, pubkey, None, source=SchedulingSource.DEFAULT.value
    )
    await clear_granted_scheduling_on_db(db, pubkey)
    return True


async def set_blocked(db: AsyncDBSession, pubkey: str, blocked: bool) -> bool:
    """Bar the user from paid entitlement, or lift the bar. True if a policy
    billing had granted was taken back.

    Blocking takes the grant back too — the flag alone only stops future ones.
    Unblocking grants nothing: the next read of Flash does. For a user who
    exists; raises `EntitlementBusy` while billing is reconciling them.
    """
    if not await hold(db, pubkey, yield_if_busy=True):
        raise EntitlementBusy(pubkey)
    await set_billing_blocked_on_db(db, pubkey, blocked)
    if not blocked:
        return False
    source = await get_scheduling_source_on_db(db, pubkey)
    # Only a billing grant is reported as taken back: a user on the default
    # policy loses nothing by being blocked.
    return source == SchedulingSource.BILLING.value and await revoke_billing_grant(
        db, pubkey
    )


async def _hold_for_admin(db: AsyncDBSession, pubkey: str) -> None:
    # Refused rather than queued: the holder is mid-read of Flash and about to
    # write a source decided before this assignment existed.
    await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
    if not await hold(db, pubkey, yield_if_busy=True):
        raise EntitlementBusy(pubkey)


async def admin_assign(db: AsyncDBSession, pubkey: str, scheduling_id: int) -> None:
    """Put the user on a policy by hand. Billing will not move them off it.
    Raises `EntitlementBusy` while billing is reconciling them."""
    await _hold_for_admin(db, pubkey)
    await set_scheduling_for_pubkey_on_db(
        db, pubkey, scheduling_id, source=SchedulingSource.ADMIN.value
    )


async def admin_release(db: AsyncDBSession, pubkey: str) -> None:
    """Drop the admin's assignment: default policy, and billing may act again.
    Raises `EntitlementBusy` while billing is reconciling them."""
    await _hold_for_admin(db, pubkey)
    await set_scheduling_for_pubkey_on_db(
        db, pubkey, None, source=SchedulingSource.DEFAULT.value
    )
