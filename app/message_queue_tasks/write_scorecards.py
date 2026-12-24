import asyncio
import time
from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import repeat

from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import db_session
from app.core.loggr import loggr
from app.core.scorecard_database import scorecard_session
from app.db_models import BrainstormRequestStatus
from app.models.runMessages import RunScorecards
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
    written_after_on_db,
)
from app.repos.user_id_repo import ids_for
from app.utils.datetimes import utc_now

logger = loggr.get_logger(__name__)

STORED_EXTRA = "trusted_followers"


async def _write_to_postgres(
    observer: str,
    rows: Iterable[ScoreRow],
    clear_ids: list[int],
    reached: set[int] | None,
    unreached_ids: list[int] | None = None,
    graph_as_of: int | None = None,
) -> int:
    """The run's Scorecard writes as one transaction; returns how many
    out-of-reach scores were cleared. A scored id without a user raises, which
    fails the run with nothing written.

    `unreached_ids`: stored scores for users the run no longer scores. They are
    cleared only when the run's graph (`graph_as_of`, epoch millis) is no older
    than the Observer's last write: a run on an older graph, or one that
    overlapped a newer run, must not delete what that write stored."""
    async with scorecard_session() as db:
        observer_id = await observer_id_on_db(db, observer)
        cleared = 0
        if unreached_ids and graph_as_of is not None:
            if await written_after_on_db(db, observer_id, graph_as_of):
                logger.info(
                    f"holding {len(unreached_ids)} unreached scores of {observer}: "
                    "its graph is older than the last write"
                )
            else:
                cleared = await clear_observer_scores_on_db(
                    db, observer_id, unreached_ids
                )
        await set_observer_scores_on_db(db, observer_id, rows)
        await clear_observer_scores_on_db(db, observer_id, clear_ids)
        await mark_observer_written_on_db(db, observer_id)
        if reached is None:
            return cleared
        return cleared + await clear_unreached_scores_on_db(db, observer_id, reached)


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


def score_rows(columns: dict, held: set[int]) -> tuple[list[ScoreRow], set[int]]:
    """The columns as rows to store, without the accounts `held` back, and the
    ids they are for."""
    # The one extra the Scorecard database stores; 0 for an algorithm without it.
    followers = columns.get(STORED_EXTRA) or repeat(0)
    rows = [
        row
        for row in zip(columns["ids"], columns["influence"], columns["hops"], followers)
        if row[0] not in held
    ]
    return rows, {row[0] for row in rows}


async def process_scorecards_message(message: dict):
    run_id = message["private_id"]
    is_success = message["result"]["success"]
    logger.info(f"scorecard write run={run_id}")
    logger.info(is_success)
    # if not is_success:
    #     return

    logger.info(f"Writing Scorecards... run={run_id}")
    result: RunScorecards = message["result"]
    columns = result.get("columns")
    if columns is None:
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

    observer = result["observer"]
    full = result["fullScores"]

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
    held = set((await ids_for(compromised, create=False)).values())
    # In a thread: ~100ms on a full run, which the event loop need not wait out.
    rows, reached = await asyncio.to_thread(score_rows, columns, held)
    clear_ids = sorted(held | set(result["clearIds"]))
    # A compromised account is cleared above whatever the graph's age.
    unreached_ids = [
        user_id for user_id in result.get("unreachedIds") or () if user_id not in held
    ]
    cleared = await _write_to_postgres(
        observer,
        rows,
        clear_ids,
        reached if clear_unreached else None,
        unreached_ids,
        result.get("graphAsOf"),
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
        f"mode={'full' if full else 'changed'} "
        f"written={len(rows)} "
        f"clear_set={len(clear_ids)} unreached={len(unreached_ids)} "
        f"cleared={cleared}) run={run_id} "
        f"observer={observer}"
    )
