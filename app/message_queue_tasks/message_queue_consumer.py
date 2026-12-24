import asyncio
import json

from app.core.database import db_session
from app.core.loggr import loggr
from app.core.redis_db import get_redis_client
from app.core.tier_thresholds import TIER_NAMES
from app.db_models import BrainstormRequestStatus
from app.message_queue_tasks.ingest_gate import may_ingest
from app.message_queue_tasks.process_strfry_event import process_strfry_event
from app.message_queue_tasks.result_queue import consume_result_queue, is_stopping
from app.message_queue_tasks.set_brainstorm_request_as_ongoing import (
    process_job_started_message,
)
from app.message_queue_tasks.upload_nostr_events import process_nostr_upload_message
from app.message_queue_tasks.write_scorecards import process_scorecards_message
from app.models.runMessages import RunSummary
from app.neo4j_db.driver import driver as neo4j_driver
from app.neo4j_db.schema import ensure_schema
from app.repos.brainstorm_nsec import (
    get_score_algorithm_by_pubkey_on_db,
    update_last_time_calculated_graperank_on_db,
)
from app.repos.brainstorm_request_repo import (
    update_brainstorm_request_internal_publication_status_by_id_on_db,
    update_brainstorm_request_result_by_id_on_db,
    update_brainstorm_request_ta_status_by_id_on_db,
)
from app.schemas.error_codes import ErrorCode
from app.schemas.schemas import GrapeRankError
from app.services.scheduler_wake import wake_scheduler
from app.services.score_tuning import effective_algorithm

logger = loggr.get_logger(__name__)

SUMMARY_QUEUE_NAME = "run:summary"
ASSERTIONS_QUEUE_NAME = "run:assertions"
SCORECARDS_QUEUE_NAME = "run:scorecards"
STRFRY_EVENTS_QUEUE_NAME = "strfry:events"
JOB_STARTED_QUEUE_NAME = "job_started_queue"


async def process_message(message: dict) -> bool:
    """Record a calculation's result; whether it succeeded."""
    summary: RunSummary = message["result"]
    error = summary.get("error")
    success = bool(summary.get("success"))
    status = (
        BrainstormRequestStatus.SUCCESS if success else BrainstormRequestStatus.FAILURE
    )
    # Counted by the worker, on this run's own verified line and without the
    # compromised accounts. Only a failure result may lack it.
    count_values = summary.get("countValues")
    if count_values is None:
        if success:
            raise ValueError("a successful result carries no countValues")
        count_values = {name: {} for name in TIER_NAMES}
    observer = summary.get("observer")

    async with db_session() as db:
        await update_brainstorm_request_result_by_id_on_db(
            db,
            brainstorm_request_id=message["private_id"],
            status=status,
            count_values=json.dumps(count_values),
            error=(
                GrapeRankError.model_validate(error).model_dump(exclude={"severity"})
                if error
                else None
            ),
            algorithm_revision=summary.get("revision"),
        )
        if status == BrainstormRequestStatus.FAILURE:
            # Calc failed -> the publish + scorecard-write stages never run; mark
            # them terminal so the row isn't forever "in pipeline".
            await update_brainstorm_request_ta_status_by_id_on_db(
                db,
                brainstorm_request_id=message["private_id"],
                status=BrainstormRequestStatus.FAILURE,
            )
            await update_brainstorm_request_internal_publication_status_by_id_on_db(
                db,
                brainstorm_request_id=message["private_id"],
                status=BrainstormRequestStatus.FAILURE,
            )
        if observer:
            await update_last_time_calculated_graperank_on_db(db, observer)
        await db.commit()
    return success


def wakes_scheduler(step):
    """[step] answers whether it succeeded; if so it may be the last its run was
    waiting for (the summary and the publish arrive in either order), so the next
    run can be admitted now. After a failure it waits for the Scheduler's minute:
    while a relay or the worker is down, every run would fail and start another."""

    async def handle(message: dict) -> None:
        if await step(message):
            wake_scheduler()

    return handle


async def _consume_results(queue: str, handler, on_lost) -> None:
    logger.info(f"Connected to Redis. Waiting for messages on '{queue}'...")

    while not is_stopping():
        redis_client = None

        try:
            redis_client = get_redis_client()
            await consume_result_queue(redis_client, queue, handler, on_lost)

        except Exception as e:
            logger.error(f"{queue}: {e}")
            await asyncio.sleep(2)  # backoff

        finally:
            if redis_client:
                try:
                    await redis_client.close()
                except Exception:
                    pass


async def _superseded_by(message: dict) -> str | None:
    """Why a result must be dropped: it was scored by an algorithm the Observer
    is no longer on. None for one that stands, and for one that names no
    algorithm or Observer (a failure, an older worker)."""
    result = message.get("result") or {}
    scored_by, observer = result.get("algorithm"), result.get("observer")
    if not scored_by or not observer:
        return None
    async with db_session() as db:
        current = await effective_algorithm(
            db, observer, await get_score_algorithm_by_pubkey_on_db(db, observer)
        )
    if current == scored_by:
        return None
    return f"scored by {scored_by}, but the Observer is on {current} now"


def unless_superseded(handler, fail_stage):
    """[handler] for a result under the Observer's current algorithm; a result
    from the one it left ends its stage failed, unstored and unpublished."""

    async def handle(message: dict) -> bool:
        reason = await _superseded_by(message)
        if reason is None:
            return await handler(message)
        logger.warning(f"run={message['private_id']} dropped: {reason}")
        await fail_stage(message, reason, ErrorCode.SUPERSEDED_ALGORITHM)
        return False

    return handle


async def _fail_result_stage(
    message: dict, reason: str, code: ErrorCode = ErrorCode.RESULT_PAYLOAD_LOST
) -> None:
    async with db_session() as db:
        await update_brainstorm_request_result_by_id_on_db(
            db,
            brainstorm_request_id=message["private_id"],
            status=BrainstormRequestStatus.FAILURE,
            count_values=json.dumps({name: {} for name in TIER_NAMES}),
            error=GrapeRankError(code=code, message=reason).model_dump(
                exclude={"severity"}
            ),
        )
        await db.commit()


async def _fail_ta_stage(
    message: dict, reason: str, code: ErrorCode | None = None
) -> None:
    async with db_session() as db:
        await update_brainstorm_request_ta_status_by_id_on_db(
            db,
            brainstorm_request_id=message["private_id"],
            status=BrainstormRequestStatus.FAILURE,
        )
        await db.commit()


async def _fail_scorecards_stage(
    message: dict, reason: str, code: ErrorCode | None = None
) -> None:
    async with db_session() as db:
        await update_brainstorm_request_internal_publication_status_by_id_on_db(
            db,
            brainstorm_request_id=message["private_id"],
            status=BrainstormRequestStatus.FAILURE,
        )
        await db.commit()


# Every result queue's handler, behind the superseded check.
GUARDED = {
    "RESULT": unless_superseded(process_message, _fail_result_stage),
    "TA": unless_superseded(process_nostr_upload_message, _fail_ta_stage),
    "SCORECARDS": unless_superseded(process_scorecards_message, _fail_scorecards_stage),
}


async def consume_messages():
    await _consume_results(
        SUMMARY_QUEUE_NAME,
        wakes_scheduler(GUARDED["RESULT"]),
        _fail_result_stage,
    )


async def wait_until_graph_db_is_populated():
    while True:
        try:
            redis_client = get_redis_client()
            events_left = await redis_client.llen(STRFRY_EVENTS_QUEUE_NAME)
            if events_left < 500:
                return
            logger.info(f"Number of events left to process to neo4j: {events_left}")
            await asyncio.sleep(10)
        except Exception as e:
            print("error", e)


async def ingest_next_event(redis_client, timeout: int = 30) -> bool:
    """Take one event off the queue and ingest it. False when ingest is held
    (`ingest:hold`): the event stays at the head."""
    if not await may_ingest(redis_client):
        return False
    msg = await redis_client.blpop(STRFRY_EVENTS_QUEUE_NAME, timeout=timeout)
    if not msg:
        return True
    _, message_bytes = msg
    # The hold may have been set while this waited on the queue.
    if not await may_ingest(redis_client):
        await redis_client.lpush(STRFRY_EVENTS_QUEUE_NAME, message_bytes)
        return False
    try:
        async with neo4j_driver.session() as neo4j_session:
            await process_strfry_event(neo4j_session, json.loads(message_bytes))
    except Exception as e:
        logger.error(e)
    return True


async def consume_strfry_plugin_messages():
    held = False
    logger.info(
        f"Connected to Redis. Waiting for messages on '{STRFRY_EVENTS_QUEUE_NAME}'..."
    )

    while True:
        redis_client = None

        async with neo4j_driver.session() as neo4j_session:
            await ensure_schema(neo4j_session)
        try:
            redis_client = get_redis_client()
            while True:
                if await ingest_next_event(redis_client):
                    held = False
                    continue
                if not held:
                    logger.warning("Ingest held: ingest:hold is set.")
                    held = True
                await asyncio.sleep(1)

        except Exception as e:
            logger.error(f"exception {e}")
            await asyncio.sleep(2)  # backoff

        finally:
            if redis_client:
                try:
                    await redis_client.close()
                except Exception:
                    pass


async def consume_nostr_upload_messages():
    await _consume_results(
        ASSERTIONS_QUEUE_NAME,
        wakes_scheduler(GUARDED["TA"]),
        _fail_ta_stage,
    )


async def consume_scorecards_messages():
    await _consume_results(
        SCORECARDS_QUEUE_NAME,
        GUARDED["SCORECARDS"],
        _fail_scorecards_stage,
    )


async def consume_job_started_messages():
    logger.info(
        f"Connected to Redis. Waiting for messages on '{JOB_STARTED_QUEUE_NAME}'..."
    )

    while True:
        redis_client = None

        try:
            redis_client = get_redis_client()

            while True:
                msg = await redis_client.blpop(JOB_STARTED_QUEUE_NAME, timeout=30)
                if msg:
                    try:
                        _, message_bytes = msg
                        message = json.loads(message_bytes)
                        # asyncio.create_task(process_message(message))
                        await process_job_started_message(message)
                    except Exception as e:
                        logger.error(e)

        except Exception:
            await asyncio.sleep(2)  # backoff

        finally:
            if redis_client:
                try:
                    await redis_client.close()
                except Exception:
                    pass
