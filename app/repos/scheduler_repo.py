"""Load auto-scheduler candidates from Postgres.

One user per brainstorm_nsec row, annotated with tier priority/cadence (from the
scheduling policy, or the default) and the freshness clock. Excludes the
platform observer and anyone with a run in flight. The pure ranking/eligibility
decisions live in app/services/scheduler.py.
"""

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import execute_db_statement
from app.db_models import (
    BrainstormNsec,
    BrainstormRequest,
    BrainstormRequestStatus,
    CompromisedPubkey,
    Scheduling,
)
from app.repos.brainstorm_request_repo import (
    counts_toward_limits_condition,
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
) -> list[SchedulerCandidate]:
    # Every run once, grouped by user: asking per user re-reads that user's runs
    # four times over.
    # A run whose publish failed keeps `status` success: counted by that alone it
    # would never back off, and its user, still the most overdue, would be run
    # again before anyone else.
    calculated = BrainstormRequest.status == BrainstormRequestStatus.SUCCESS.value
    counted_failure = or_(
        and_(
            BrainstormRequest.status == BrainstormRequestStatus.FAILURE.value,
            counts_toward_limits_condition(),
        ),
        and_(
            calculated,
            BrainstormRequest.status_ta_publication
            == BrainstormRequestStatus.FAILURE.value,
        ),
    )
    published = and_(
        calculated,
        BrainstormRequest.status_ta_publication
        == BrainstormRequestStatus.SUCCESS.value,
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
            func.bool_or(in_pipeline_condition()).label("in_flight"),
        )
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
            func.coalesce(runs.c.in_flight, False).is_(False),
            # A compromised key's own perspective is whoever holds it now.
            ~select(CompromisedPubkey.pubkey)
            .where(CompromisedPubkey.pubkey == BrainstormNsec.pubkey)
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
