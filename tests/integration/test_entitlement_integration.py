"""The user's row lock and the admin-hold rule, on real Postgres: an admin's
write is refused while billing holds the user, and billing never overrules it.
Rows scoped to a fresh user and policy."""

import asyncio

import pytest
from fastapi import HTTPException
from nostr_sdk import Keys
from sqlalchemy import delete, select

from app.core.database import db_session, engine
from app.db_models import BrainstormNsec, Scheduling, SchedulingSource
from app.repos.brainstorm_nsec import (
    get_or_create_brainstorm_observer_nsec_by_pubkey_on_db,
)
from app.services import entitlement_service
from app.services.entitlement_service import (
    EntitlementDecision,
    EntitlementReason,
    UserLock,
)

pytestmark = pytest.mark.integration

ADMIN = SchedulingSource.ADMIN.value
BILLING = SchedulingSource.BILLING.value
DEFAULT = SchedulingSource.DEFAULT.value


def _run(body):
    async def wrapped():
        await engine.dispose()
        pubkey = Keys.generate().public_key().to_hex()
        async with db_session() as db:
            await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey)
            comp = Scheduling(name=f"comp {pubkey[:8]}", schedule_interval_seconds=60)
            paid = Scheduling(name=f"paid {pubkey[:8]}", schedule_interval_seconds=60)
            db.add_all([comp, paid])
            await db.flush()
            ids = (comp.id, paid.id)
        try:
            return await body(pubkey, *ids)
        finally:
            async with db_session() as db:
                await db.execute(
                    delete(BrainstormNsec).where(BrainstormNsec.pubkey == pubkey)
                )
                await db.execute(delete(Scheduling).where(Scheduling.id.in_(ids)))
            await engine.dispose()

    return asyncio.run(wrapped())


async def _state(pubkey):
    async with db_session() as db:
        row = (
            await db.execute(
                select(
                    BrainstormNsec.scheduling_id,
                    BrainstormNsec.scheduling_source,
                    BrainstormNsec.billing_blocked,
                ).where(BrainstormNsec.pubkey == pubkey)
            )
        ).one()
    return tuple(row)


async def _grant(pubkey, paid):
    async with db_session() as db:
        assert await entitlement_service.lock_user(db, pubkey) is UserLock.HELD
        return await entitlement_service.apply_decision(
            db,
            pubkey,
            EntitlementDecision.GRANT,
            plan_scheduling_id=paid,
            existing_granted=None,
        )


def test_an_operator_write_is_refused_while_billing_holds_the_user():
    async def body(pubkey, comp, _paid):
        async with db_session() as billing:
            assert await entitlement_service.lock_user(billing, pubkey) is UserLock.HELD
            async with db_session() as admin:
                for write in (
                    entitlement_service.admin_assign(admin, pubkey, comp),
                    entitlement_service.admin_release(admin, pubkey),
                    entitlement_service.set_blocked(admin, pubkey, True),
                ):
                    with pytest.raises(HTTPException) as refused:
                        await write
                    assert refused.value.status_code == 409
        async with db_session() as admin:
            await entitlement_service.admin_assign(admin, pubkey, comp)
        return await _state(pubkey)

    assert _run(body)[1] == ADMIN


def test_background_work_yields_to_whoever_holds_the_user():
    async def body(pubkey, _comp, _paid):
        async with db_session() as webhook:
            assert await entitlement_service.lock_user(webhook, pubkey) is UserLock.HELD
            async with db_session() as sweep:
                return await entitlement_service.lock_user(
                    sweep, pubkey, yield_if_busy=True
                )

    assert _run(body) is UserLock.BUSY


def test_nobody_to_lock_is_told_apart_from_somebody_holding_them():
    async def body(_pubkey, _comp, _paid):
        stranger = Keys.generate().public_key().to_hex()
        async with db_session() as db:
            return await entitlement_service.lock_user(db, stranger, yield_if_busy=True)

    assert _run(body) is UserLock.MISSING


def test_a_bulk_assign_skips_the_user_someone_else_holds():
    async def body(pubkey, comp, _paid):
        other = Keys.generate().public_key().to_hex()
        stranger = Keys.generate().public_key().to_hex()
        async with db_session() as db:
            await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, other)
        try:
            async with db_session() as billing:
                await entitlement_service.lock_user(billing, pubkey)
                async with db_session() as admin:
                    outcome = await entitlement_service.admin_assign_many(
                        admin, [pubkey, other, stranger], comp
                    )
            return outcome, pubkey, await _state(pubkey), await _state(other), comp
        finally:
            async with db_session() as db:
                await db.execute(
                    delete(BrainstormNsec).where(BrainstormNsec.pubkey == other)
                )

    outcome, pubkey, held_state, other_state, comp = _run(body)

    assert (outcome.assigned, outcome.skipped) == (1, [pubkey])
    assert held_state[:2] == (None, DEFAULT)
    assert other_state[:2] == (comp, ADMIN)


def test_a_payment_after_a_comp_keeps_the_admin_as_the_source():
    async def body(pubkey, comp, paid):
        async with db_session() as db:
            await entitlement_service.admin_assign(db, pubkey, comp)
        resolution = await _grant(pubkey, paid)
        async with db_session() as db:
            assert await entitlement_service.lock_user(db, pubkey) is UserLock.HELD
            revoked = await entitlement_service.revoke_billing_grant(db, pubkey)
        return resolution.reason, revoked, await _state(pubkey), paid

    reason, revoked, state, paid = _run(body)

    assert reason is EntitlementReason.GRANTED
    assert revoked is False
    assert state == (paid, ADMIN, False)


def test_a_lapse_returns_a_billing_grant_to_the_default_policy():
    async def body(pubkey, _comp, paid):
        await _grant(pubkey, paid)
        granted = await _state(pubkey)
        async with db_session() as db:
            assert await entitlement_service.lock_user(db, pubkey) is UserLock.HELD
            revoked = await entitlement_service.revoke_billing_grant(db, pubkey)
        return granted, revoked, await _state(pubkey), paid

    granted, revoked, state, paid = _run(body)

    assert granted == (paid, BILLING, False)
    assert revoked is True
    assert state == (None, DEFAULT, False)


def test_blocking_takes_back_a_billing_grant_and_stops_the_next_one():
    async def body(pubkey, _comp, paid):
        await _grant(pubkey, paid)
        async with db_session() as db:
            revoked = await entitlement_service.set_blocked(db, pubkey, True)
        regrant = await _grant(pubkey, paid)
        return revoked, regrant.reason, await _state(pubkey)

    revoked, reason, state = _run(body)

    assert revoked is True
    assert reason is EntitlementReason.BLOCKED
    assert state == (None, DEFAULT, True)


def test_blocking_someone_on_the_default_policy_takes_nothing_back():
    async def body(pubkey, _comp, _paid):
        async with db_session() as db:
            return await entitlement_service.set_blocked(db, pubkey, True)

    assert _run(body) is False


def test_blocking_leaves_an_admin_assignment_alone():
    async def body(pubkey, comp, _paid):
        async with db_session() as db:
            await entitlement_service.admin_assign(db, pubkey, comp)
        async with db_session() as db:
            revoked = await entitlement_service.set_blocked(db, pubkey, True)
        return revoked, await _state(pubkey), comp

    revoked, state, comp = _run(body)

    assert revoked is False
    assert state == (comp, ADMIN, True)
