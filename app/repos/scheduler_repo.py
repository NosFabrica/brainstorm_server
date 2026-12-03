"""Load auto-scheduler candidates from Postgres.

One user per brainstorm_nsec row, annotated with tier priority/cadence (from the
scheduling policy, or the default) and the freshness clock. Excludes the
platform observer and anyone with a run in flight. The pure ranking/eligibility
decisions live in app/services/scheduler.py.
"""

from sqlalchemy import func, or_, select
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
    last_failed_at = (
        select(func.max(BrainstormRequest.updated_at))
        .where(
            BrainstormRequest.pubkey == BrainstormNsec.pubkey,
            BrainstormRequest.status == BrainstormRequestStatus.FAILURE.value,
            counts_toward_limits_condition(),
        )
        .correlate(BrainstormNsec)
        .scalar_subquery()
    )
    last_success_at = (
        select(func.max(BrainstormRequest.updated_at))
        .where(
            BrainstormRequest.pubkey == BrainstormNsec.pubkey,
            BrainstormRequest.status == BrainstormRequestStatus.SUCCESS.value,
        )
        .correlate(BrainstormNsec)
        .scalar_subquery()
    )
    consecutive_failures = (
        select(func.count())
        .select_from(BrainstormRequest)
        .where(
            BrainstormRequest.pubkey == BrainstormNsec.pubkey,
            BrainstormRequest.status == BrainstormRequestStatus.FAILURE.value,
            counts_toward_limits_condition(),
            or_(
                last_success_at.is_(None),
                BrainstormRequest.updated_at > last_success_at,
            ),
        )
        .correlate(BrainstormNsec)
        .scalar_subquery()
    )
    in_flight = (
        select(BrainstormRequest.private_id)
        .where(
            BrainstormRequest.pubkey == BrainstormNsec.pubkey,
            in_pipeline_condition(),
        )
        .correlate(BrainstormNsec)
        .exists()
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
            last_failed_at.label("last_failed_at"),
            consecutive_failures.label("consecutive_failures"),
        )
        .outerjoin(Scheduling, Scheduling.id == BrainstormNsec.scheduling_id)
        .where(
            BrainstormNsec.pubkey != platform_pubkey,
            ~in_flight,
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
