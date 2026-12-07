"""Dismissing a subscription's deliveries that named a subscriber: which rows it
settles and which it leaves, against real Postgres. Rows are scoped to fresh
subscription ids and removed afterwards."""

import asyncio
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.database import db_session, engine
from app.db_models import FlashWebhookEvent
from app.repos.flash_webhook_event_repo import (
    select_exhausted_events_on_db,
    select_unmapped_plan_events_on_db,
    select_unresolved_signups_on_db,
)
from app.services.billing_service import (
    dismiss_unmapped_deliveries,
    dismiss_unresolved_subscription,
)

pytestmark = pytest.mark.integration

ADMIN = "c" * 64
SUBSCRIBER = "a" * 64


def _event(sub: str, *, ref: str | None, error: str | None, attempts: int = 0):
    return FlashWebhookEvent(
        event="subscription.renewed",
        delivery_timestamp=1,
        subscription_id=sub,
        payload={"data": {"externalRef": ref}},
        process_error=error,
        attempts=attempts,
        dedupe_key=uuid.uuid4().hex,
    )


def _run(body):
    async def wrapped():
        await engine.dispose()
        ours, other = f"it-{uuid.uuid4().hex}", f"it-{uuid.uuid4().hex}"
        try:
            return await body(ours, other)
        finally:
            async with db_session() as db:
                await db.execute(
                    delete(FlashWebhookEvent).where(
                        FlashWebhookEvent.subscription_id.in_([ours, other])
                    )
                )
                await db.commit()
            await engine.dispose()

    return asyncio.run(wrapped())


async def _seed(ours: str, other: str) -> dict[str, int]:
    rows = {
        "failed": _event(ours, ref=SUBSCRIBER, error="unknown_plan"),
        "exhausted": _event(ours, ref=SUBSCRIBER, error="unknown_user", attempts=99),
        "untried": _event(ours, ref=SUBSCRIBER, error=None),
        "nobody": _event(ours, ref=None, error="no_reference"),
        "other": _event(other, ref=SUBSCRIBER, error="unknown_plan"),
    }
    async with db_session() as db:
        db.add_all(rows.values())
        await db.flush()
        ids = {name: row.id for name, row in rows.items()}
        await db.commit()
    return ids


async def _rows(ids: dict[str, int]) -> dict[str, FlashWebhookEvent]:
    async with db_session() as db:
        found = (
            await db.execute(
                select(FlashWebhookEvent).where(FlashWebhookEvent.id.in_(ids.values()))
            )
        ).scalars()
        by_id = {row.id: row for row in found}
    return {name: by_id[i] for name, i in ids.items()}


def test_dismiss_settles_only_the_named_failed_deliveries_of_that_subscription():
    async def body(ours, other):
        ids = await _seed(ours, other)

        async with db_session() as db:
            outcome = await dismiss_unmapped_deliveries(
                db, subscription_id=ours, acting_pubkey=ADMIN
            )

        assert outcome.events_settled == 2
        assert outcome.applied is False
        rows = await _rows(ids)
        for name in ("failed", "exhausted"):
            assert rows[name].processed_at is not None
            assert rows[name].resolution == "dismissed"
            assert rows[name].resolved_by == ADMIN
            assert rows[name].process_error is None
        for name in ("untried", "nobody", "other"):
            assert rows[name].processed_at is None
            assert rows[name].resolution is None

    _run(body)


def test_dismissed_deliveries_leave_every_fault_section():
    async def body(ours, other):
        ids = await _seed(ours, other)
        async with db_session() as db:
            await dismiss_unmapped_deliveries(
                db, subscription_id=ours, acting_pubkey=ADMIN
            )

        async with db_session() as db:
            unmapped = await select_unmapped_plan_events_on_db(db, limit=10_000)
            exhausted = await select_exhausted_events_on_db(
                db, max_attempts=5, limit=10_000
            )
            signups = await select_unresolved_signups_on_db(db, limit=10_000)

        unmapped_ids = {row.id for row in unmapped}
        assert ids["failed"] not in unmapped_ids
        assert ids["exhausted"] not in unmapped_ids
        assert ids["other"] in unmapped_ids
        assert ids["exhausted"] not in {row.id for row in exhausted}
        # The signup that named nobody is the other door's to settle.
        assert ids["nobody"] in {row.id for row in signups}

    _run(body)


def test_a_second_dismiss_finds_nothing_and_the_other_door_still_refuses_named():
    async def body(ours, other):
        await _seed(ours, other)
        async with db_session() as db:
            await dismiss_unmapped_deliveries(
                db, subscription_id=ours, acting_pubkey=ADMIN
            )

        async with db_session() as db:
            with pytest.raises(HTTPException) as again:
                await dismiss_unmapped_deliveries(
                    db, subscription_id=ours, acting_pubkey=ADMIN
                )
        assert again.value.status_code == 404

        # `other` has only a named delivery: not the signup dismiss's to take.
        async with db_session() as db:
            with pytest.raises(HTTPException) as refused:
                await dismiss_unresolved_subscription(
                    db, subscription_id=other, acting_pubkey=ADMIN
                )
        assert refused.value.status_code == 404

    _run(body)

