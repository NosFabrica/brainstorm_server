"""Only manual runs that count hold back the next manual trigger, and a
NO_ELIGIBLE_USERS failure counts toward nothing: block, quota, scheduler backoff.
A run that calculated but failed to publish backs the scheduler off like a
failed calculation. Real Postgres; rows scoped to a fresh observer."""

import asyncio
from datetime import timedelta

import pytest
from nostr_sdk import Keys
from sqlalchemy import delete

from app.core.database import db_session, engine
from app.db_models import (
    BrainstormNsec,
    BrainstormRequest,
    BrainstormRequestStatus,
    TriggerSource,
)
from app.repos.brainstorm_request_repo import (
    count_successful_manual_runs_in_window_on_db,
    select_latest_blocking_manual_request_at_on_db,
)
from app.repos.scheduler_repo import load_scheduler_candidates_on_db
from app.utils.datetimes import utc_now

pytestmark = pytest.mark.integration

S = BrainstormRequestStatus.SUCCESS.value
F = BrainstormRequestStatus.FAILURE.value
MANUAL = TriggerSource.MANUAL.value
SCHEDULED = TriggerSource.SCHEDULED.value
NO_ELIGIBLE = {"code": "NO_ELIGIBLE_USERS", "message": "not connected"}
OTHER_ERROR = {"code": "UNKNOWN", "message": "boom"}


def _run(body):
    async def wrapped():
        await engine.dispose()
        observer = Keys.generate().public_key().to_hex()
        try:
            return await body(observer)
        finally:
            async with db_session() as db:
                await db.execute(
                    delete(BrainstormRequest).where(
                        BrainstormRequest.pubkey == observer
                    )
                )
                await db.execute(
                    delete(BrainstormNsec).where(BrainstormNsec.pubkey == observer)
                )
                await db.commit()
            await engine.dispose()

    return asyncio.run(wrapped())


def _req(observer, trigger, status, minutes_ago, error=None, ta=None):
    at = utc_now() - timedelta(minutes=minutes_ago)
    return BrainstormRequest(
        algorithm="graperank",
        parameters=observer,
        pubkey=observer,
        trigger_source=trigger,
        status=status,
        status_ta_publication=ta or (S if status == S else F),
        status_internal_brainstorm_publication=S if status == S else F,
        error=error,
        created_at=at,
        updated_at=at,
    )


def _latest_blocking(*rows):
    async def body(observer):
        async with db_session() as db:
            db.add_all([r(observer) for r in rows])
            await db.commit()
        async with db_session() as db:
            return await select_latest_blocking_manual_request_at_on_db(db, observer)

    return _run(body)


def test_scheduled_run_5_min_ago_does_not_block():
    assert _latest_blocking(lambda o: _req(o, SCHEDULED, S, 5)) is None


def test_manual_no_eligible_failure_5_min_ago_does_not_block():
    assert _latest_blocking(lambda o: _req(o, MANUAL, F, 5, NO_ELIGIBLE)) is None


def test_manual_success_5_min_ago_blocks():
    at = _latest_blocking(lambda o: _req(o, MANUAL, S, 5))
    assert at is not None and at > utc_now() - timedelta(minutes=6)


def test_manual_other_failure_blocks():
    assert _latest_blocking(lambda o: _req(o, MANUAL, F, 5, OTHER_ERROR)) is not None


def test_no_eligible_failure_does_not_count_toward_quota():
    async def body(observer):
        async with db_session() as db:
            db.add_all(
                [
                    _req(observer, MANUAL, F, 5, NO_ELIGIBLE),
                    _req(observer, MANUAL, S, 10),
                ]
            )
            await db.commit()
        async with db_session() as db:
            return await count_successful_manual_runs_in_window_on_db(
                db, observer, utc_now() - timedelta(days=1)
            )

    count, _ = _run(body)
    assert count == 1


def _candidate(*rows):
    async def body(observer):
        async with db_session() as db:
            db.add(BrainstormNsec(pubkey=observer, nsec="x"))
            db.add_all([r(observer) for r in rows])
            await db.commit()
        async with db_session() as db:
            candidates = await load_scheduler_candidates_on_db(
                db,
                platform_pubkey="0" * 64,
                default_priority=1,
                default_interval_seconds=86400,
                default_enabled=True,
                failures_since=utc_now() - timedelta(days=7),
            )
        return next(c for c in candidates if c.pubkey == observer)

    return _run(body)


def test_only_no_eligible_failures_are_not_backoff():
    c = _candidate(
        lambda o: _req(o, SCHEDULED, F, 5, NO_ELIGIBLE),
        lambda o: _req(o, MANUAL, F, 3, NO_ELIGIBLE),
    )
    assert c.last_failed_at is None
    assert c.consecutive_failures == 0


def test_a_failed_publish_backs_off_like_a_failed_calculation():
    """The calculation succeeded, the relay took nothing: run again at once, the
    user would stay the most overdue and hold everyone else back."""

    def unpublished(minutes_ago):
        def row(o):
            run = _req(o, SCHEDULED, S, minutes_ago)
            run.status_ta_publication = F
            return run

        return row

    c = _candidate(lambda o: _req(o, SCHEDULED, S, 60), unpublished(20), unpublished(5))
    assert c.last_failed_at is not None
    assert c.last_failed_at > utc_now() - timedelta(minutes=6)
    assert c.consecutive_failures == 2


def test_other_failures_still_back_off_past_no_eligible_ones():
    c = _candidate(
        lambda o: _req(o, SCHEDULED, F, 20, OTHER_ERROR),
        lambda o: _req(o, SCHEDULED, F, 5, NO_ELIGIBLE),
    )
    assert c.last_failed_at is not None
    assert c.last_failed_at < utc_now() - timedelta(minutes=19)
    assert c.consecutive_failures == 1


def test_a_publish_failure_does_not_reset_the_count():
    c = _candidate(
        lambda o: _req(o, SCHEDULED, F, 30, OTHER_ERROR),
        lambda o: _req(o, SCHEDULED, S, 10, ta=F),
    )
    assert c.consecutive_failures == 2


def test_a_published_run_resets_the_count():
    c = _candidate(
        lambda o: _req(o, SCHEDULED, F, 30, OTHER_ERROR),
        lambda o: _req(o, SCHEDULED, S, 20, ta=F),
        lambda o: _req(o, SCHEDULED, S, 10),
    )
    assert c.consecutive_failures == 0
