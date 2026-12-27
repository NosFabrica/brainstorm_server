"""Load auto-scheduler candidates from Postgres.

One user per brainstorm_nsec row, annotated with tier priority/cadence (from the
scheduling policy, or the default), the freshness clock, and its failures if it had
one since `failures_since` (an older one holds nobody back). Excludes the
platform observer and anyone with a run in flight. The pure ranking/eligibility
decisions live in app/services/scheduler.py.
"""

from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import execute_db_statement
from app.db_models import (
    BlockedPubkey,
    BrainstormNsec,
    BrainstormRequest,
    BrainstormRequestStatus,
    CompromisedPubkey,
    Scheduling,
)
from app.repos.brainstorm_request_repo import (
    counts_toward_limits_condition,
    failed_run_condition,
    in_pipeline_condition,
)
from app.services.scheduler import SchedulerCandidate
from app.utils.datetimes import as_naive_utc


async def load_scheduler_candidates_on_db(
    db: AsyncDBSession,
    platform_pubkey: str,
    default_priority: int,
    default_interval_seconds: int,
    default_enabled: bool,
    failures_since: datetime,
    publish_failures_cleared_before: datetime | None = None,
) -> list[SchedulerCandidate]:
    # A publish that failed counts too. By `status` alone, still success then, it
    # would never back off, and its user, still the most overdue, would be run
    # again before anyone else.
    counted_failure = and_(failed_run_condition(), counts_toward_limits_condition())
    if publish_failures_cleared_before is not None:
        # The relay came back then: a publish that failed before it holds nobody
        # back. A failed calculation still does.
        counted_failure = and_(
            counted_failure,
            or_(
                BrainstormRequest.status == BrainstormRequestStatus.FAILURE.value,
                BrainstormRequest.updated_at > publish_failures_cleared_before,
            ),
        )
    published = and_(
        BrainstormRequest.status == BrainstormRequestStatus.SUCCESS.value,
        BrainstormRequest.status_ta_publication
        == BrainstormRequestStatus.SUCCESS.value,
    )
    # Only these users' runs are read, not everybody's since the beginning.
    failed_lately = select(BrainstormRequest.pubkey).where(
        failed_run_condition(), BrainstormRequest.updated_at >= failures_since
    )
    in_flight = select(BrainstormRequest.pubkey).where(
        in_pipeline_condition(), BrainstormRequest.pubkey.is_not(None)
    )
    runs = (
        select(
            BrainstormRequest.pubkey,
            func.max(BrainstormRequest.updated_at)
            .filter(counted_failure)
            .label("last_failed_at"),
            func.max(BrainstormRequest.updated_at)
            .filter(published)
            .label("last_success_at"),
            func.array_agg(BrainstormRequest.updated_at)
            .filter(counted_failure)
            .label("failed_at"),
        )
        .where(BrainstormRequest.pubkey.in_(failed_lately))
        .group_by(BrainstormRequest.pubkey)
        .subquery()
    )
    failures = func.unnest(runs.c.failed_at).table_valued("at").render_derived()
    consecutive_failures = (
        select(func.count())
        .select_from(failures)
        .where(
            or_(
                runs.c.last_success_at.is_(None),
                failures.c.at > runs.c.last_success_at,
            )
        )
        .correlate(runs)
        .scalar_subquery()
    )
    statement = (
        select(
            BrainstormNsec.pubkey,
            func.coalesce(Scheduling.priority, default_priority).label("priority"),
            func.coalesce(
                Scheduling.schedule_interval_seconds, default_interval_seconds
            ).label("interval_seconds"),
            func.coalesce(Scheduling.enabled, default_enabled).label("enabled"),
            BrainstormNsec.last_time_published_graperank.label("last_published"),
            runs.c.last_failed_at,
            consecutive_failures.label("consecutive_failures"),
        )
        .outerjoin(Scheduling, Scheduling.id == BrainstormNsec.scheduling_id)
        .outerjoin(runs, runs.c.pubkey == BrainstormNsec.pubkey)
        .where(
            BrainstormNsec.pubkey != platform_pubkey,
            BrainstormNsec.pubkey.not_in(in_flight),
            # A compromised key's own perspective is whoever holds it now.
            ~select(CompromisedPubkey.pubkey)
            .where(CompromisedPubkey.pubkey == BrainstormNsec.pubkey)
            .exists(),
            ~select(BlockedPubkey.pubkey)
            .where(BlockedPubkey.pubkey == BrainstormNsec.pubkey)
            .exists(),
        )
    )
    result = await execute_db_statement(db, statement, __name__)
    return [
        SchedulerCandidate(
            pubkey=row.pubkey,
            priority=int(row.priority),
            interval_seconds=int(row.interval_seconds),
            enabled=bool(row.enabled),
            last_published=as_naive_utc(row.last_published),
            last_failed_at=as_naive_utc(row.last_failed_at),
            consecutive_failures=int(row.consecutive_failures or 0),
        )
        for row in result.all()
    ]
