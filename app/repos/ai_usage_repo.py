"""The AI gateway's ledger, `ai_usage` (ADR ai-gateway/0001 D5): one row per
call, reserved before SoundAI is called and settled once it ends. Nothing here
commits; `ai_quota` opens and commits the sessions.

These use `db.execute` directly, not `execute_db_statement`: that turns a
database error into a 500, and the gateway answers an unreadable ledger with a
503 of its own.
"""

from datetime import datetime

from sqlalchemy import Select, case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import AiAdmission, AiUsage, AiUsageStatus

# Namespaced, so an admission never waits on the support desk's lock on the
# same pubkey (`support_repo` locks `hashtext(pubkey)`).
_LOCK_PREFIX = "ai_usage:"

# What a row counts for: its reservation while in flight, else its charge.
_COUNTED = case(
    (AiUsage.status == AiUsageStatus.IN_FLIGHT.value, AiUsage.reserved_tokens),
    else_=func.coalesce(AiUsage.charged_tokens, 0),
)


async def lock_reader_for_admission_on_db(db: AsyncDBSession, pubkey: str) -> None:
    """Serialize admissions for one reader until the transaction ends."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(_LOCK_PREFIX + pubkey)))
    )


async def counted_rows_since_on_db(
    db: AsyncDBSession, pubkey: str, window_start: datetime
) -> list[tuple[datetime, int]]:
    """(started_at, what it counts for), oldest first: when the window will
    have let enough go for the reader to be under their limit again."""
    statement = (
        select(AiUsage.started_at, _COUNTED)
        .where(AiUsage.pubkey == pubkey, AiUsage.started_at >= window_start)
        .order_by(AiUsage.started_at, AiUsage.id)
    )
    return [(row[0], int(row[1])) for row in (await db.execute(statement)).all()]


async def used_without_running_on_db(
    db: AsyncDBSession, pubkey: str, window_start: datetime, running_since: datetime
) -> int:
    """What the reader's calls count for, less those still running: in flight
    and started since `running_since` (an older one is taken as lost, and
    counts)."""
    running = (AiUsage.status == AiUsageStatus.IN_FLIGHT.value) & (
        AiUsage.started_at >= running_since
    )
    statement = select(func.coalesce(func.sum(_COUNTED), 0)).where(
        AiUsage.pubkey == pubkey, AiUsage.started_at >= window_start, ~running
    )
    return int((await db.execute(statement)).scalar_one())


async def has_under_limit_admission_since_on_db(
    db: AsyncDBSession, pubkey: str, caller: str, since: datetime
) -> bool:
    """Whether `caller` had a call for `pubkey` admitted under the limit since
    `since`: grace is per caller (ADR ai-gateway/0002 D9)."""
    statement = select(
        select(AiUsage.id)
        .where(
            AiUsage.pubkey == pubkey,
            AiUsage.caller == caller,
            AiUsage.admission == AiAdmission.UNDER_LIMIT.value,
            AiUsage.started_at >= since,
        )
        .exists()
    )
    return bool((await db.execute(statement)).scalar_one())


async def insert_reservation_on_db(
    db: AsyncDBSession,
    *,
    pubkey: str,
    caller: str,
    model: str,
    admission: AiAdmission,
    reserved_tokens: int,
    started_at: datetime,
) -> int:
    row = AiUsage(
        pubkey=pubkey,
        caller=caller,
        model=model,
        admission=admission.value,
        status=AiUsageStatus.IN_FLIGHT.value,
        reserved_tokens=reserved_tokens,
        estimated=False,
        started_at=started_at,
    )
    db.add(row)
    await db.flush()
    return int(row.id)


async def settle_usage_on_db(
    db: AsyncDBSession,
    usage_id: int,
    *,
    status: AiUsageStatus,
    upstream_status: int | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    charged_tokens: int,
    estimated: bool,
    ended_at: datetime,
) -> bool:
    """Settle an in-flight row; a row already settled is left as it is.
    Returns whether one was settled."""
    statement = (
        update(AiUsage)
        .where(
            AiUsage.id == usage_id,
            AiUsage.status == AiUsageStatus.IN_FLIGHT.value,
        )
        .values(
            status=status.value,
            upstream_status=upstream_status,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            charged_tokens=charged_tokens,
            estimated=estimated,
            ended_at=ended_at,
        )
    )
    result = await db.execute(statement)
    return bool(result.rowcount)  # type: ignore[attr-defined]


def build_usage_page_stmt(pubkey: str) -> Select:
    """A reader's calls, newest first. Paginate this."""
    return (
        select(AiUsage)
        .where(AiUsage.pubkey == pubkey)
        .order_by(AiUsage.started_at.desc(), AiUsage.id.desc())
    )
