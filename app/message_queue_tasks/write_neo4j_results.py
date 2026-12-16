import time
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import db_session
from app.core.loggr import loggr
from app.core.scorecard_database import scorecard_session
from app.db_models import BrainstormRequestStatus
from app.models.grapeRankResult import GrapeRankResult, ScoreCard
from app.repos.brainstorm_nsec import (
    get_last_neo4j_cleanup_at_on_db,
    mark_neo4j_cleanup_on_db,
)
from app.repos.brainstorm_request_repo import (
    select_brainstorm_request_by_id_on_db,
    update_brainstorm_request_internal_publication_status_by_id_on_db,
)
from app.repos.compromised_pubkey_repo import select_compromised_pubkeys_on_db
from app.repos.scorecard_repo import (
    ScoreRow,
    clear_observer_scores_on_db,
    clear_unreached_scores_on_db,
    mark_observer_written_on_db,
    observer_id_on_db,
    set_observer_scores_on_db,
)
from app.utils.datetimes import utc_now

logger = loggr.get_logger(__name__)


async def _write_to_postgres(
    observer: str,
    cards: list[ScoreCard],
    clear_set: list[str],
    reached: set[str] | None,
) -> int:
    """The run's Scorecard writes as one transaction; returns how many
    out-of-reach scores were cleared. A scored pubkey without a user id raises,
    which fails the run with nothing written."""
    rows: Iterable[ScoreRow] = (
        (
            card["observee"],
            float(card.get("influence", 0)),
            int(card.get("hops", 0)),
            int(card.get("trusted_followers", 0)),
        )
        for card in cards
    )
    async with scorecard_session() as db:
        observer_id = await observer_id_on_db(db, observer)
        await set_observer_scores_on_db(db, observer_id, rows)
        await clear_observer_scores_on_db(db, observer_id, clear_set)
        await mark_observer_written_on_db(db, observer_id)
        if reached is None:
            return 0
        return await clear_unreached_scores_on_db(db, observer_id, reached)


def cleanup_due(last: datetime | None, interval_days: int, now: datetime) -> bool:
    """Out-of-reach scores are cleared by time, not run count: cadences range from
    hours to months."""
    if interval_days <= 0:
        return False
    return last is None or now - last >= timedelta(days=interval_days)


async def full_scores_wanted(db: AsyncDBSession, observer: str, forced: bool) -> bool:
    """Whether the worker should send every score above its persist floor, not only
    the changed ones. Decided when the run is queued, because it shapes the result."""
    return (
        settings.neo4j_full_write
        or forced
        or cleanup_due(
            await get_last_neo4j_cleanup_at_on_db(db, observer),
            settings.neo4j_cleanup_interval_days,
            utc_now(),
        )
    )


async def process_neo4j_write_message(message: dict):
    run_id = message["private_id"]
    is_success = message["result"]["success"]
    logger.info(f"neo4j write run={run_id}")
    logger.info(is_success)
    # if not is_success:
    #     return

    logger.info(f"Writing Scorecards... run={run_id}")
    grape_rank_result: GrapeRankResult = message["result"]
    scorecards = grape_rank_result.get("scorecards")
    if scorecards is None:
        # A failed calc closes this stage in its own consumer.
        if is_success:
            async with db_session() as db:
                await update_brainstorm_request_internal_publication_status_by_id_on_db(
                    db,
                    brainstorm_request_id=run_id,
                    status=BrainstormRequestStatus.SUCCESS,
                )
                await db.commit()
        return

    observer = grape_rank_result["observer"]
    full = grape_rank_result["fullScores"]
    clear_set = set(grape_rank_result["neo4jClearPubkeys"])

    async with db_session() as db:
        request_row = await select_brainstorm_request_by_id_on_db(db, run_id)
        forced = bool(request_row.force_full_neo4j)
        # Only a full result names every score the Observer should still have.
        clear_unreached = full and (
            forced
            or cleanup_due(
                await get_last_neo4j_cleanup_at_on_db(db, observer),
                settings.neo4j_cleanup_interval_days,
                utc_now(),
            )
        )
        compromised = await select_compromised_pubkeys_on_db(db)
        await update_brainstorm_request_internal_publication_status_by_id_on_db(
            db,
            brainstorm_request_id=message["private_id"],
            status=BrainstormRequestStatus.ONGOING,
        )

        await db.commit()

    start_time = time.time()

    # A compromised account keeps no score (app/services/compromised_service.py):
    # never written, and cleared every run, as a run can have put one back.
    cards: list[ScoreCard] = [
        c for pubkey, c in scorecards.items() if pubkey not in compromised
    ]
    clear_set |= compromised

    cleared = await _write_to_postgres(
        observer,
        cards,
        sorted(clear_set),
        {c["observee"] for c in cards} if clear_unreached else None,
    )

    async with db_session() as db:
        await update_brainstorm_request_internal_publication_status_by_id_on_db(
            db,
            brainstorm_request_id=message["private_id"],
            status=BrainstormRequestStatus.SUCCESS,
        )
        if clear_unreached:
            await mark_neo4j_cleanup_on_db(db, observer)

        await db.commit()

    final_time = time.time() - start_time
    logger.info(
        f"Took {final_time:.2f} seconds to process score writes "
        f"(store=postgres "
        f"mode={'full' if full else 'changed'} written={len(cards)} "
        f"clear_set={len(clear_set)} cleared={cleared}) run={run_id} "
        f"observer={observer}"
    )
