"""The AI gateway's quota (ADR ai-gateway/0001 D4, D5): who may spend SoundAI
tokens, and the ledger of what each call cost.

A reader's allowance is their Policy's `ai_token_limit` per rolling
`ai_token_window_seconds` (null: uncapped; 0: no AI). `used` is what their calls
inside the window count for: a settled call its charge, a call in flight its
reservation. A call is admitted while `used` is under the limit, or, past it,
within `ai_quota_grace_seconds` of the same caller's last call for that reader
admitted under it, so a print is never stopped between its calls. A signed-in
reader's own calls (caller `reader`) have no grace: past the limit they are
refused (ADR ai-gateway/0002 D9).

`admit` and `settle` open and commit their own sessions, the services guide's
declared exception: the reservation must be durable before SoundAI is paid, and
the settlement happens after the response has been sent.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException
from fastapi_pagination import Page, Params
from fastapi_pagination.api import set_page
from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import READER_CALLER, settings
from app.core.database import db_session
from app.core.loggr import loggr
from app.db_models import AiAdmission, AiUsageStatus
from app.repos.ai_usage_repo import (
    build_usage_page_stmt,
    counted_rows_since_on_db,
    has_under_limit_admission_since_on_db,
    insert_reservation_on_db,
    lock_reader_for_admission_on_db,
    settle_usage_on_db,
    used_without_running_on_db,
)
from app.repos.brainstorm_nsec import get_scheduling_for_pubkey_on_db
from app.schemas.schemas import AdminAiUsageView, AiUsageCallItem, AiUsageSummary
from app.services.ai_metering import Charge, estimate_tokens
from app.utils.datetimes import utc_now

logger = loggr.get_logger(__name__)


class QuotaRefused(Exception):
    """The reader is over their limit, outside any grace."""

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: int,
        resets_at: datetime | None,
        now: datetime,
    ) -> None:
        super().__init__("over the AI token limit")
        self.limit = limit
        self.window_seconds = window_seconds
        self.resets_at = resets_at
        self.now = now

    @property
    def retry_after(self) -> int | None:
        """Whole seconds until the reset, at least 1; None when it never
        resets (a limit of 0)."""
        if self.limit <= 0 or self.resets_at is None:
            return None
        return max(1, math.ceil((self.resets_at - self.now).total_seconds()))

    @property
    def detail(self) -> str:
        days = self.window_seconds / 86400
        window = f"{days:g} day" + ("" if days == 1 else "s")
        if self.limit <= 0:
            return f"AI isn't included in your plan ({self.limit} tokens per {window})."
        reached = f"AI token limit reached: {self.limit} tokens per {window}."
        if self.resets_at is None:
            return reached
        # Stored naive UTC: said as an instant, to the second, rounded up so it
        # never names a moment before the reset.
        at = self.resets_at
        if at.microsecond:
            at = at.replace(microsecond=0) + timedelta(seconds=1)
        return f"{reached} Resets at {at.isoformat()}Z."


class CallRunning(Exception):
    """The reader is over their limit only by what a call still running holds
    in reserve: it settles for less, so it is worth asking again shortly."""


# No call runs longer than this (the gateway's slot reclaim): a row in flight
# for longer lost its process, and will never settle.
LONGEST_CALL_SECONDS = 35 * 60


class AiUsageUnavailable(Exception):
    """The ledger couldn't be read or written: the call is not made."""


class NoPolicy(Exception):
    """Neither an assignment nor a default Policy resolves for the reader."""


@dataclass(frozen=True)
class Admitted:
    usage_id: int
    admission: AiAdmission


def admission_decision(
    *, limit: int | None, used: int, under_limit_within_grace: bool
) -> AiAdmission | None:
    """Pure: how a call is admitted, or None for a refusal."""
    if limit is None:
        return AiAdmission.UNCAPPED
    if limit <= 0:
        # No AI on this Policy: no grace either, even for a print admitted
        # under a limit since lowered to 0.
        return None
    if used < limit:
        return AiAdmission.UNDER_LIMIT
    if under_limit_within_grace:
        return AiAdmission.GRACE
    return None


def reset_at(
    rows: list[tuple[datetime, int]],
    *,
    limit: int | None,
    window_seconds: int,
) -> datetime | None:
    """Pure: when the rows still in the window (oldest first) will have let
    enough go for `used` to be under `limit`; None when it already is, when
    uncapped, or when it never will be (a limit of 0)."""
    if limit is None or limit <= 0:
        return None
    remaining = sum(amount for _, amount in rows)
    if remaining < limit:
        return None
    for started_at, amount in rows:
        remaining -= amount
        if remaining < limit:
            return started_at + timedelta(seconds=window_seconds)
    return None  # unreachable: an empty window holds nothing


def reservation_for(body_bytes: int, max_tokens: int) -> int:
    """What a call in flight counts for: its most output and its prompt's
    estimate."""
    return max_tokens + estimate_tokens(body_bytes)


# What the stores raise when they can't be used: asyncpg's OSErrors, SQLAlchemy's
# errors, a pool or statement timeout. The reader route reads its sign-in the same way.
STORE_ERRORS = (SQLAlchemyError, OSError, asyncio.TimeoutError)


async def admit(
    *,
    pubkey: str,
    caller: str,
    model: str,
    reserved_tokens: int,
) -> Admitted:
    """Decide and reserve, committed before returning. Raises QuotaRefused,
    CallRunning or AiUsageUnavailable; nothing is reserved then."""
    try:
        async with db_session() as db:
            await lock_reader_for_admission_on_db(db, pubkey)
            policy = await get_scheduling_for_pubkey_on_db(db, pubkey)
            if policy is None:
                # No assignment and no default Policy: nothing says what the
                # reader may spend, and metering never fails open.
                raise NoPolicy
            limit = policy.ai_token_limit
            window = policy.ai_token_window_seconds
            now = utc_now()
            if limit is not None and limit <= 0:
                # No AI on this Policy: nothing to read, and no reset.
                raise QuotaRefused(
                    limit=limit, window_seconds=window, resets_at=None, now=now
                )
            # One read of the window: `used` and the reset come from the same
            # rows, so a settlement committed meanwhile can't make them disagree.
            rows: list[tuple[datetime, int]] = []
            if limit is not None:
                rows = await counted_rows_since_on_db(
                    db, pubkey, now - timedelta(seconds=window)
                )
            used = sum(amount for _, amount in rows)
            in_grace = False
            if limit is not None and used >= limit and caller != READER_CALLER:
                # Grace is for a service's batch (a print), opened by that
                # caller's own calls: a reader chatting opens none, and gets none.
                in_grace = await has_under_limit_admission_since_on_db(
                    db,
                    pubkey,
                    caller,
                    now - timedelta(seconds=settings.ai_quota_grace_seconds),
                )
            admission = admission_decision(
                limit=limit, used=used, under_limit_within_grace=in_grace
            )
            if admission is None:
                assert limit is not None  # refusals need a limit
                if (
                    await used_without_running_on_db(
                        db,
                        pubkey,
                        now - timedelta(seconds=window),
                        now - timedelta(seconds=LONGEST_CALL_SECONDS),
                    )
                    < limit
                ):
                    raise CallRunning
                raise QuotaRefused(
                    limit=limit,
                    window_seconds=window,
                    resets_at=reset_at(rows, limit=limit, window_seconds=window),
                    now=now,
                )
            usage_id = await insert_reservation_on_db(
                db,
                pubkey=pubkey,
                caller=caller,
                model=model,
                admission=admission,
                reserved_tokens=reserved_tokens,
                started_at=now,
            )
            await db.commit()
            return Admitted(usage_id=usage_id, admission=admission)
    except (QuotaRefused, CallRunning):
        raise
    except NoPolicy as e:
        logger.error("ai quota: no Policy resolves (is there a default Policy?)")
        raise AiUsageUnavailable from e
    except STORE_ERRORS as e:
        logger.error(f"ai quota: the ledger couldn't be used: {type(e).__name__}")
        raise AiUsageUnavailable from e
    except HTTPException as e:
        # get_scheduling_for_pubkey_on_db reports a database error as a 500.
        if e.status_code >= 500:
            logger.error("ai quota: the Policy couldn't be read")
            raise AiUsageUnavailable from e
        raise


async def settle(
    usage_id: int,
    *,
    status: AiUsageStatus,
    upstream_status: int | None,
    charge: Charge,
) -> None:
    """Record what the call cost. Never raises: a settlement that fails leaves
    the row in flight, counted at its reservation, and is logged."""
    try:
        async with db_session() as db:
            await settle_usage_on_db(
                db,
                usage_id,
                status=status,
                upstream_status=upstream_status,
                prompt_tokens=charge.prompt_tokens,
                completion_tokens=charge.completion_tokens,
                charged_tokens=charge.charged_tokens,
                estimated=charge.estimated,
                ended_at=utc_now(),
            )
    except Exception as e:  # noqa: BLE001 - logged; the answer has been sent
        logger.error(
            f"ai quota: call {usage_id} couldn't be settled: {type(e).__name__}"
        )


async def usage_summary(db: AsyncDBSession, pubkey: str) -> AiUsageSummary:
    """What a reader has used in their window, and their limit. Raises
    AiUsageUnavailable when the Policy or the ledger can't be read."""
    try:
        policy = await get_scheduling_for_pubkey_on_db(db, pubkey)
        if policy is None:
            raise NoPolicy
        limit = policy.ai_token_limit
        window = policy.ai_token_window_seconds
        window_start = utc_now() - timedelta(seconds=window)
        rows = await counted_rows_since_on_db(db, pubkey, window_start)
    except (NoPolicy, *STORE_ERRORS) as e:
        raise AiUsageUnavailable from e
    except HTTPException as e:
        if e.status_code >= 500:
            raise AiUsageUnavailable from e
        raise
    return AiUsageSummary(
        used_tokens=sum(amount for _, amount in rows),
        limit_tokens=limit,
        window_seconds=window,
        resets_at=reset_at(rows, limit=limit, window_seconds=window),
        policy=policy.name,
    )


async def admin_usage_view(
    db: AsyncDBSession, pubkey: str, params: Params
) -> AdminAiUsageView:
    """A reader's summary and their calls, newest first, for the admin."""
    summary = await usage_summary(db, pubkey)
    try:
        with set_page(Page[AiUsageCallItem]):
            calls = await apaginate(
                db,
                build_usage_page_stmt(pubkey),
                params=params,
                transformer=lambda rows: [
                    AiUsageCallItem.model_validate(r) for r in rows
                ],
            )
    except STORE_ERRORS as e:
        raise AiUsageUnavailable from e
    # dict(), not model_dump(): the dump runs the Instant serializer, and the
    # string it makes would come back as an aware datetime.
    return AdminAiUsageView(pubkey=pubkey, calls=calls, **dict(summary))
