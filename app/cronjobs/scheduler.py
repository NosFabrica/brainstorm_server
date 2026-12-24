"""Auto-scheduler loop. Disabled unless settings.scheduler_enabled.

A cycle runs every minute, and soon after a run
succeeds. Each cycle, under a Redis leader-lock so exactly one instance schedules, admits
the most-overdue eligible users (highest tier first) up to the publish-stage
in-flight target, skipping any with no follows or a run in flight. While the
last publishes all failed, admission is paused but for one probe run at a time.
"""

import asyncio
import socket
import time
import uuid
from datetime import timedelta
from itertools import islice

from app.core.config import settings
from app.core.database import db_session
from app.core.loggr import loggr
from app.core.redis_db import redis_client
from app.db_models import TriggerSource
from app.neo4j_db.driver import driver as neo4j_driver
from app.repos.brainstorm_request_repo import (
    any_interactive_in_pipeline_on_db,
    count_scheduled_publishing_inflight_on_db,
    select_publish_outcomes_since_on_db,
)
from app.repos.scheduler_repo import load_scheduler_candidates_on_db
from app.repos.scheduling_repo import get_default_scheduling_on_db
from app.repos.user_repo import count_user_follows, pubkeys_following_someone
from app.services.brainstorm_request_service import create_brainstorm_request
from app.services.leader_lock import (
    SCHEDULER_LOCK_KEY,
    acquire_or_renew_leader,
    release_leader,
)
from app.services.scheduler import (
    MAX_RETRY_BACKOFF_SECONDS,
    PUBLISH_PAUSE_FAILURES,
    SchedulerCandidate,
    admission_budget,
    budget_while_publishing_fails,
    choose_admission_lane,
    last_publish_recovery,
    rank_overdue_candidates,
    seconds_until_probe,
)
from app.services.scheduler_wake import run_ended
from app.utils.datetimes import utc_now

logger = loggr.get_logger(__name__)

SCHEDULER_INTERVAL_SECONDS = 60
# After a run succeeds, before the cycle it causes: runs that end together, and the
# two messages that end one, cause a single cycle.
WAKE_DELAY_SECONDS = 5
# A Manual/Admin run that hasn't moved for this long no longer holds admission.
INTERACTIVE_PROGRESS_WITHIN = timedelta(minutes=30)
# Nor does a scheduled one that hasn't moved for this long take a slot.
# Generous, though a mistake is cheap: taking a slow run for lost admits one run
# beyond the target, it doesn't end or repeat the slow one.
SCHEDULED_PROGRESS_WITHIN = timedelta(hours=2)
FOLLOWS_CHECK_BATCH = 200
# How long someone who follows no one isn't asked about again. They stay overdue
# and rank first, so every cycle would ask about all of them.
ALONE_SECONDS = 600
LEADER_LOCK_TTL_MS = 120_000
_INSTANCE_ID = f"{socket.gethostname()}:{uuid.uuid4()}"

# Cumulative admitted count per priority lane, for weighted fairness. Leader-only
# in-memory state; resets on restart/leader change (best-effort by design).
_admitted_counts: dict[int, int] = {}
_alone_until: dict[str, float] = {}


async def has_grapevine(pubkey: str) -> bool:
    """Would the scheduler run this user? Only one who follows someone: with no
    follows there is no grapevine to score. The Treasure Map reads Scores as
    kept up to date by this same rule."""
    async with neo4j_driver.session() as session:
        return await count_user_follows(session, pubkey) > 0


def _known_alone() -> dict[str, bool]:
    now = time.monotonic()
    for pubkey in [p for p, until in _alone_until.items() if until <= now]:
        del _alone_until[pubkey]
    return dict.fromkeys(_alone_until, False)


async def _next_with_grapevine(
    lane: list[SchedulerCandidate], follows: dict[str, bool]
) -> SchedulerCandidate | None:
    """Take the lane's first candidate `has_grapevine` would pass, asking the
    graph about a batch at a time. The others are dropped: they are picked up
    once they follow someone."""
    while lane:
        if lane[0].pubkey not in follows:
            unknown = (c.pubkey for c in lane if c.pubkey not in follows)
            batch = list(islice(unknown, FOLLOWS_CHECK_BATCH))
            async with neo4j_driver.session() as session:
                following = await pubkeys_following_someone(session, batch)
            follows.update((pubkey, pubkey in following) for pubkey in batch)
            until = time.monotonic() + ALONE_SECONDS
            _alone_until.update((p, until) for p in batch if p not in following)
        candidate = lane.pop(0)
        if follows[candidate.pubkey]:
            return candidate
    return None


async def _run_cycle(db) -> None:
    inflight = await count_scheduled_publishing_inflight_on_db(
        db, SCHEDULED_PROGRESS_WITHIN
    )
    interactive = await any_interactive_in_pipeline_on_db(
        db, INTERACTIVE_PROGRESS_WITHIN
    )
    budget = admission_budget(settings.scheduler_inflight_target, inflight, interactive)
    if budget <= 0:
        logger.info(
            f"Scheduler: admission paused (inflight={inflight}, interactive={interactive})."
        )
        return

    now = utc_now()
    # No failure older than the longest backoff still holds anyone back.
    failures_since = now - timedelta(seconds=MAX_RETRY_BACKOFF_SECONDS)
    outcomes = await select_publish_outcomes_since_on_db(db, failures_since)
    budget = budget_while_publishing_fails(budget, inflight, outcomes, now)
    if budget <= 0:
        probe = (
            "probe in flight"
            if inflight
            else f"probe in {seconds_until_probe(outcomes, now):.0f}s"
        )
        logger.warning(
            f"Scheduler: publishing paused (last {PUBLISH_PAUSE_FAILURES} publishes "
            f"failed), {probe}."
        )
        return

    default = await get_default_scheduling_on_db(db)
    if default is None:
        logger.warning("No default scheduling policy; skipping cycle.")
        return

    candidates = await load_scheduler_candidates_on_db(
        db,
        platform_pubkey=settings.periodic_graperank_pubkey,
        default_priority=default.priority,
        default_interval_seconds=default.schedule_interval_seconds,
        default_enabled=default.enabled,
        failures_since=failures_since,
        publish_failures_cleared_before=last_publish_recovery(outcomes),
    )
    ranked = rank_overdue_candidates(candidates, now)

    # Bucket into priority lanes (most-overdue first within each, from `ranked`).
    lanes: dict[int, list[SchedulerCandidate]] = {}
    for candidate in ranked:
        lanes.setdefault(candidate.priority, []).append(candidate)

    follows = _known_alone()
    enqueued = 0
    while enqueued < budget and any(lanes.values()):
        active = [p for p, queue in lanes.items() if queue]
        if settings.scheduler_fairness_enabled:
            lane = choose_admission_lane(active, _admitted_counts)
        else:
            lane = max(active)  # strict highest-priority-first
        admitted = await _next_with_grapevine(lanes[lane], follows)
        if admitted is None:
            continue
        await create_brainstorm_request(
            db=db,
            parameters=admitted.pubkey,
            pubkey=admitted.pubkey,
            nsec_exists=True,
            trigger_source=TriggerSource.SCHEDULED.value,
        )
        _admitted_counts[lane] = _admitted_counts.get(lane, 0) + 1
        enqueued += 1

    if ranked:
        logger.info(f"Scheduler: {len(ranked)} overdue, enqueued {enqueued}/{budget}.")


async def _wait_for_next_cycle() -> None:
    try:
        await asyncio.wait_for(run_ended.wait(), SCHEDULER_INTERVAL_SECONDS)
        await asyncio.sleep(WAKE_DELAY_SECONDS)
    except TimeoutError:
        pass
    # Before the cycle reads the database: a run that ends during it wakes the next.
    run_ended.clear()


async def scheduler_cronjob() -> None:
    if not settings.scheduler_enabled:
        logger.info("Scheduler disabled; not starting.")
        return
    logger.info(f"Scheduler starting (instance {_INSTANCE_ID}).")
    try:
        while True:
            try:
                async with db_session() as db:
                    if await acquire_or_renew_leader(
                        redis_client,
                        _INSTANCE_ID,
                        LEADER_LOCK_TTL_MS,
                        key=SCHEDULER_LOCK_KEY,
                    ):
                        await _run_cycle(db)
            except Exception as exc:
                logger.error(f"Scheduler cycle error: {exc}")
            await _wait_for_next_cycle()
    finally:
        # Cancelled at shutdown: the replacing server can schedule at once.
        try:
            await release_leader(redis_client, _INSTANCE_ID, key=SCHEDULER_LOCK_KEY)
        except Exception as exc:
            logger.warning(f"Scheduler lock not released, it will expire: {exc}")
