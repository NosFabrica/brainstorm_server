import asyncio
import os
import time
from collections.abc import AsyncIterator, Coroutine
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from nostr_sdk import Client, Event, Keys, NostrSigner  # type: ignore

from app.core.config import settings
from app.core.database import db_session
from app.core.loggr import loggr
from app.db_models import BrainstormRequestStatus
from app.message_queue_tasks.loop_probe import LoopProbe
from app.message_queue_tasks.publish_process import (
    ChildPublish,
    PublishProcessDied,
    publish_in_child,
)
from app.message_queue_tasks.relay_publisher import (
    RUN_CONNECT_PATIENCE_S,
    PublishConfig,
    PublishStats,
    combined,
    publish_events,
)
from app.message_queue_tasks.ta_signing import (
    DELETION_COORDS_PER_EVENT,
    SignedEvent,
    TaInput,
    build_atag_deletion_builders,
    build_ta_event_builder,
    sign_publish_events,
    sign_ta_json,
    zero_ta_input,
)
from app.models.runMessages import RunAssertions
from app.repos.brainstorm_nsec import (
    get_last_published_pubkeys_by_pubkey_on_db,
    get_or_create_brainstorm_observer_nsec_by_pubkey_on_db,
    reset_runs_since_full_on_db,
    select_brainstorm_nsec_by_pubkey_on_db,
    update_assistant_kind0_published_at_on_db,
    update_last_published_pubkeys_by_pubkey_on_db,
    update_last_time_published_graperank_on_db,
)
from app.repos.brainstorm_request_repo import (
    mark_brainstorm_request_force_full_relay_on_db,
    relay_publish_gap_pending_on_db,
    select_brainstorm_request_by_id_on_db,
    update_brainstorm_request_publish_duration_by_id_on_db,
    update_brainstorm_request_ta_status_by_id_on_db,
)
from app.repos.compromised_pubkey_repo import select_compromised_pubkeys_on_db
from app.services.assistant_profile_service import (
    OwnerNameUnknown,
    publish_assistant_kind0_for_user,
)
from app.services.publish_drift import resolve_full_sync
from app.services.ta_relay_lens import get_ta_publish_sign_in

logger = loggr.get_logger(__name__)


def prepare_ta_inputs(
    assertions: RunAssertions,
    cutoff: float,
    full_sync: bool,
) -> list[TaInput]:
    """The above-cutoff scorecards to assert, as picklable `TaInput`s — sorted by
    influence descending.

    Replicates the two filters of the original sign loop: the full-sync /
    changed-score gate (which scorecards to consider this run), then the
    per-scorecard influence cutoff."""
    scorecards = assertions["scorecards"]
    changed_pubkeys = set(assertions.get("changedScorePubkeys", []))
    # Cutoff before the sort: a full run sorts ~150k, not every scorecard (~360k).
    selected = sorted(
        (
            sc
            for pubkey, sc in scorecards.items()
            if (full_sync or pubkey in changed_pubkeys)
            and round(sc["influence"], 2) >= cutoff
        ),
        key=lambda sc: sc["influence"],
        reverse=True,
    )
    # int(): a pre-cutover worker sends counts/hops as floats; tags must read "3", not "3.0"
    return [
        TaInput(
            sc["observee"],
            round(sc["influence"] * 100),
            int(sc["trusted_followers"]),
            int(sc["trusted_reporters"]),
            int(sc["trusted_muters"]),
            int(sc["hops"]),
        )
        for sc in selected
    ]


class PublishPlan(NamedTuple):
    """What one publish run does with an algo result, decided up front.

    `currently_published` is every above-cutoff Observee (the new published-state
    to persist); `deletes` is the relay delete set."""

    currently_published: list[str]
    deletes: list[str]


def plan_publish(
    assertions: RunAssertions,
    previously_published: list[str],
    cutoff: float,
) -> PublishPlan:
    """Decide the delete set + the new published-state from one algo result, with
    no relay read. Pure, so the whole publish decision is testable against algo
    results without DB/relay/signing.

    The deletes are the local diff `previously - currently published`, which also
    catches drops the algo never reported. They do NOT depend on full-sync: that
    decides what is re-asserted, not what is deleted."""
    scorecards = assertions["scorecards"]
    currently_published = [
        sc["observee"]
        for sc in scorecards.values()
        if round(sc["influence"], 2) >= cutoff
    ]
    fell_off = set(previously_published) - set(currently_published)
    return PublishPlan(currently_published, sorted(fell_off))


def pin_compromised(
    ta_inputs: list[TaInput], plan: PublishPlan, compromised: set[str]
) -> tuple[list[TaInput], PublishPlan]:
    """A compromised account (app/services/compromised_service.py) is asserted at
    rank 0 whenever this run would otherwise assert or delete it: a computed TA
    goes out at rank 0, and so does a delete — clients keep the zero, not an
    absence. The baseline is the plan's own, so once it drops below cutoff (the
    worker holds it at 0) it is zeroed that one run and then left alone: no
    re-signing every run. Marking it zeroed every Observer's existing TA, and
    `zero_newly_compromised` covers a run that was publishing at the time."""
    if not compromised:
        return ta_inputs, plan
    inputs = [
        zero_ta_input(i.observee) if i.observee in compromised else i for i in ta_inputs
    ]
    inputs += [zero_ta_input(pk) for pk in plan.deletes if pk in compromised]
    deletes = [pk for pk in plan.deletes if pk not in compromised]
    return inputs, PublishPlan(plan.currently_published, deletes)


def newly_compromised_asserted(
    ta_inputs: list[TaInput], compromised_before: set[str], compromised_now: set[str]
) -> list[str]:
    """Accounts marked while this run was publishing that it asserted at a real
    rank: its TA may have landed after the marking's rank-0 one."""
    late = compromised_now - compromised_before
    return sorted({i.observee for i in ta_inputs if i.rank > 0 and i.observee in late})


async def zero_newly_compromised(
    ta_inputs: list[TaInput], compromised_before: set[str], keys: Keys
) -> int:
    """Re-read the marked accounts after the run's publish and re-assert any it
    just published at a real rank at rank 0, dated a second later so it replaces
    this run's TA. Raises if the relay doesn't take them all."""
    async with db_session() as db:
        compromised_now = await select_compromised_pubkeys_on_db(db)
    late = newly_compromised_asserted(ta_inputs, compromised_before, compromised_now)
    if not late:
        return 0
    pubkey_hex = keys.public_key().to_hex()
    created_at = int(time.time()) + 1

    async def events() -> AsyncIterator[SignedEvent]:
        for pk in late:
            yield sign_ta_json(zero_ta_input(pk), keys, pubkey_hex, created_at)

    stats = await publish_events(
        settings.nostr_upload_ta_events_relay,
        events(),
        PublishConfig(
            connect_patience_s=RUN_CONNECT_PATIENCE_S, auth=get_ta_publish_sign_in()
        ),
    )
    if stats.aborted or stats.n_unacked:
        raise RuntimeError(
            f"rank-0 TAs for {len(late)} newly compromised accounts: "
            f"{stats.n_acked}/{stats.n_events} acked"
        )
    return len(late)


def published_state_to_persist(
    previously_published: list[str],
    currently_published: list[str],
    relay_write_failed: bool,
) -> list[str]:
    """The `last_published_pubkeys` baseline to persist after a run.

    Clean run → exactly the intended above-cutoff set. But if a relay write
    failed this run, a delete may not have landed, and pruning the baseline past
    it would orphan that pubkey on the relay forever (no future `fell_off` could
    ever see it). So on a dirty run keep prev + current: the un-confirmed delete
    stays in the baseline and is re-issued (idempotently) next run, while newly
    above-cutoff keys are still tracked. A later clean run prunes back to
    `currently_published`, so the baseline self-corrects and can't grow unbounded.

    Coarse on purpose — it keys on "any relay failure", not on which delete
    failed, so it over-retains slightly (a redundant, harmless re-delete). This
    only prevents NEW orphans; orphans already on the relay need the reset sweep."""
    if relay_write_failed:
        return list(set(previously_published) | set(currently_published))
    return currently_published


RELAYS: list[str] = [
    x
    for x in [
        settings.nostr_upload_ta_events_relay,
        # settings.nostr_transfer_to_relay2,
    ]
    if x
]


@contextmanager
def _timed(timings: dict[str, float], name: str):
    """Record wall-clock seconds for a segment into `timings`. Works around an
    `await` inside the block — __exit__ runs after the awaited call resumes."""
    start = time.perf_counter()
    try:
        yield
    finally:
        timings[name] = round(time.perf_counter() - start, 3)


def _log_publish_timing(
    run_id,
    observer: str,
    timings: dict[str, float],
    counts: dict[str, int | float],
    run_start: float,
    error: str | None = None,
) -> None:
    """One structured per-run summary line attributing the publish wall-clock across
    segments. Emitted on both the success and failure paths so slow/failed runs are
    still attributed (completed segments reveal where a failure happened)."""
    total = round(time.perf_counter() - run_start, 3)
    seg_str = " ".join(f"{k}={v}s" for k, v in timings.items())
    cnt_str = " ".join(f"{k}={v}" for k, v in counts.items())
    extra = {
        "run_id": run_id,
        "observer": observer,
        "total_s": total,
        **{f"t_{k}": v for k, v in timings.items()},
        **counts,
    }
    if error is not None:
        extra["error"] = error
        logger.error(
            f"TA publish timing (FAILED) run={run_id} observer={observer} "
            f"total={total}s | {seg_str} | {cnt_str} | error={error}",
            extra=extra,
        )
    else:
        logger.info(
            f"TA publish timing run={run_id} observer={observer} "
            f"total={total}s | {seg_str} | {cnt_str}",
            extra=extra,
        )


async def init_nostr_client(secret_key_nsec: str) -> Client:
    logger.info("Starting Nostr client...")
    keys: Keys = Keys.parse(secret_key=secret_key_nsec)
    signer: NostrSigner = NostrSigner.keys(keys=keys)
    client = Client(signer=signer)
    relay_count: int = 0
    for relay in RELAYS:
        logger.info(f"Adding relay {relay}")
        try:
            await client.add_relay(relay)
            relay_count += 1
        except Exception:
            logger.error(f"Bad relay {relay}")
    if relay_count == 0:
        raise Exception("No good relay available, shutting down!")

    logger.info("Finished adding relays!")
    result = await client.try_connect(timedelta(seconds=10))
    assert not bool(result.failed)
    logger.info("Nostr Client Connected!!!")

    return client


def get_ta_inputs(
    assertions: RunAssertions,
    relay_full_sync: bool | None = None,
) -> list[TaInput]:
    # Resolved per-run mode (settings default OR a per-run force_full override);
    # callers without an override pass None and get the env default.
    if relay_full_sync is None:
        relay_full_sync = settings.relay_full_sync
    changed_pubkeys = set(assertions.get("changedScorePubkeys", []))
    # relay_full_sync=True republishes every above-cutoff TA (reconciliation /
    # drift correction); False publishes only changed scores (steady state).
    logger.info(
        f"relay_full_sync={relay_full_sync}: publishing "
        f"{'all above-cutoff' if relay_full_sync else f'{len(changed_pubkeys)} changed-score'} "
        f"pubkeys out of {len(assertions['scorecards'])} near or above cutoff"
    )
    return prepare_ta_inputs(
        assertions,
        cutoff=settings.cutoff_of_valid_graperank_scores,
        full_sync=relay_full_sync,
    )


# TAs a child process must have to itself to be worth starting.
TAS_PER_PROCESS = 10_000


def _process_count(n_inputs: int) -> int:
    """How many child processes to publish this many TAs with; 0 = none."""
    threshold = settings.ta_publish_process_threshold
    if threshold <= 0 or n_inputs < threshold:
        return 0
    most = min(settings.ta_publish_max_processes, _usable_cpus() - 1)
    return max(1, min(most, n_inputs // TAS_PER_PROCESS))


def _usable_cpus() -> int:
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


async def _publish_here(
    inputs: list[TaInput], deletion_observees: list[str], keys: Keys
) -> ChildPublish:
    sign_timing: dict[str, float] = {}
    stats = await publish_events(
        settings.nostr_upload_ta_events_relay,
        sign_publish_events(inputs, deletion_observees, keys, sign_timing),
        PublishConfig(
            connect_patience_s=RUN_CONNECT_PATIENCE_S, auth=get_ta_publish_sign_in()
        ),
    )
    return ChildPublish(stats, sign_timing.get("sign_cpu", 0.0), None)


async def _publish(
    inputs: list[TaInput],
    deletion_observees: list[str],
    keys: Keys,
    nsec: str,
    timings: dict[str, float],
    counts: dict[str, int | float],
) -> PublishStats:
    """Sign and send the run's TAs, then its deletions. A large run does it in
    child processes, so the requests this one serves don't wait on the signing."""
    n_children = _process_count(len(inputs))
    counts["n_children"] = n_children

    async def in_child(shard: list[TaInput], deletes: list[str]) -> ChildPublish:
        try:
            part = await publish_in_child(
                settings.nostr_upload_ta_events_relay,
                shard,
                deletes,
                nsec,
                # Together about what one opens: more made it no faster.
                connections=max(2, PublishConfig.connections // n_children),
                auth=get_ta_publish_sign_in(),
            )
        except (PublishProcessDied, OSError) as e:
            # Sending it all again is safe: a TA replaces the one before it.
            logger.error(f"TA publish: {e!r}; publishing in the server's process")
            counts["child_died"] = counts.get("child_died", 0) + 1
            return await _publish_here(shard, deletes, keys)
        fed = len(shard) - (-len(deletes) // DELETION_COORDS_PER_EVENT)
        if not part.stats.aborted and part.stats.n_events != fed:
            raise RuntimeError(
                f"publish process sent {part.stats.n_events} of {fed} events"
            )
        return part

    if n_children == 0:
        parts = [await _publish_here(inputs, deletion_observees, keys)]
    elif n_children == 1:
        parts = [await in_child(inputs, deletion_observees)]
    else:
        # Dealt out in turn, so the highest Influence still goes first.
        parts = await _all_or_none(
            [in_child(inputs[i::n_children], []) for i in range(n_children)]
        )
        # After every TA, as in one stream, and only if they all landed: few events,
        # each with one signature.
        landed = not any(p.stats.aborted or p.stats.n_unacked for p in parts)
        if deletion_observees and landed:
            parts.append(await _publish_here([], deletion_observees, keys))

    timings["sign_cpu"] = round(sum(part.sign_cpu for part in parts), 3)
    peaks = [part.rss_peak_mb for part in parts if part.rss_peak_mb is not None]
    if peaks:
        counts["child_rss_peak_mb"] = round(max(peaks))
    return combined([part.stats for part in parts])


async def _all_or_none(
    parts: list[Coroutine[Any, Any, ChildPublish]],
) -> list[ChildPublish]:
    """Run them together. One that raises, or a cancellation, ends the others,
    their processes included, before this returns."""
    tasks = [asyncio.create_task(part) for part in parts]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            # Not twice: a second would cut its wait for the process to end short.
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _publish_counts(stats: PublishStats) -> dict[str, int]:
    return {
        "n_published": stats.n_events,
        "n_acked": stats.n_acked,
        "n_failed": stats.n_failed,
        "n_retried": stats.n_retried,
        "n_reconnects": stats.n_reconnects,
        **{f"n_rejected_{reason}": n for reason, n in stats.rejected.items()},
    }


async def get_zero_score_events_for_pubkeys(
    pubkeys: list[str],
    nostr_client: Client,
) -> list[Event]:
    # Replaceable kind 30382 events with rank=0. Published before the kind 5
    # deletions so that even if the relay rejects kind 5, the score is
    # effectively zeroed out. Built through the shared builder so a zeroed event
    # carries the same tag set as a live one — every count zero, and no `hops`
    # (a dropped Observee has no asserted distance).
    events: list[Event] = []
    for pk in pubkeys:
        builder = build_ta_event_builder(zero_ta_input(pk))
        signed_event = await nostr_client.sign_event_builder(builder)
        events.append(signed_event)
    return events


async def get_deletion_events_for_dropped_pubkeys(
    observees: list[str],
    signing_pubkey: str,
    nostr_client: Client,
) -> list[Event]:
    """Signed kind-5 deletions that remove each dropped Observee's TA by `a`-tag
    coordinate — no relay fetch (the coordinate `30382:<signing_pubkey>:<observee>`
    is reconstructable, so we never look up the existing event ids)."""
    if not observees:
        logger.info("zero dropped Observees. no events will be deleted")
        return []

    logger.info(
        f"building a-tag kind-5 deletions for {len(observees)} dropped Observees"
    )
    builders = build_atag_deletion_builders(observees, signing_pubkey)
    return [await nostr_client.sign_event_builder(b) for b in builders]


# Publishes in flight by Observer: a TA publish that starts meanwhile waits for
# the one running instead of sending a second.
_kind0_tasks: dict[str, asyncio.Task[None]] = {}
# A bulk trigger must not open relay connections for every new Assistant at
# once. The ones past this get their profile just before their first TAs.
MAX_EARLY_KIND0 = 4


async def _publish_kind0_once(observer: str, early: bool) -> None:
    """Best-effort: on failure the flag stays unset, so the next try is due.

    `early` goes out only under the owner's name. The profile is published once, and
    someone new may not have theirs on the search relay yet: the name falls back to
    their pubkey only when the first TAs can't wait any longer."""
    try:
        async with db_session() as db:
            nsec_row = await select_brainstorm_nsec_by_pubkey_on_db(db, observer)
            if nsec_row.assistant_kind0_published_at is not None:
                return
            await publish_assistant_kind0_for_user(
                db, user_pubkey=observer, needs_owner_name=early
            )
            await update_assistant_kind0_published_at_on_db(db, pubkey=observer)
            await db.commit()
    except OwnerNameUnknown:
        logger.info(f"assistant kind-0 for {observer} waits for the owner's name")
    except Exception as e:
        logger.warning(f"assistant kind-0 publish failed for observer {observer}: {e}")


def _forget_kind0_task(observer: str, done: asyncio.Task[None]) -> None:
    if _kind0_tasks.get(observer) is done:
        del _kind0_tasks[observer]


def _kind0_task(observer: str, early: bool) -> asyncio.Task[None]:
    task = _kind0_tasks.get(observer)
    if task is None or task.done():
        task = asyncio.create_task(_publish_kind0_once(observer, early))
        _kind0_tasks[observer] = task
        task.add_done_callback(lambda done: _forget_kind0_task(observer, done))
    return task


def start_assistant_kind0(observer: str) -> None:
    """Called when a run is queued: an Assistant without a profile gets it while
    the scores are calculated, so its first publish needn't wait for it. Unless the
    owner's name isn't known yet: then it is published before the first TAs."""
    if len(_kind0_tasks) < MAX_EARLY_KIND0:
        _kind0_task(observer, early=True)


async def ensure_assistant_kind0_published(
    observer: str,
    assistant_kind0_published_at: datetime | None,
    timings: dict[str, float],
) -> None:
    """An Assistant that has never published its kind-0 gets it now, BEFORE its
    first TA batch — scores must never be authored by a profile-less key. Only
    the in-app flow calls POST /user/assistantProfile; NIP-07 users reach this
    consumer with no profile unless `start_assistant_kind0` has published it.
    Best-effort: on failure the next run retries, and the TA publish itself is
    never blocked.
    """
    if assistant_kind0_published_at is not None:
        return
    with _timed(timings, "kind0_profile"):
        if (running := _kind0_tasks.get(observer)) is not None:
            await running
        # Sent now if that one didn't: the flag, read again, says whether it did.
        await _kind0_task(observer, early=False)


async def process_nostr_upload_message(message: dict) -> bool:
    """Publish a run's TAs; whether every one of them landed."""
    # is_success = message["result"]["success"]

    # if not is_success:
    #     return

    assertions: RunAssertions = message["result"]
    scorecards = assertions.get("scorecards")
    run_id = message["private_id"]
    # The Observer's own card is always sent, so none means nothing was calculated;
    # publishing that would delete every TA.
    if not scorecards:
        # A failed calc closes this stage in its own consumer.
        if assertions.get("success"):
            logger.warning(
                f"TA publish: run={run_id} has no scorecards, nothing to publish"
            )
            async with db_session() as db:
                await update_brainstorm_request_ta_status_by_id_on_db(
                    db,
                    brainstorm_request_id=run_id,
                    status=BrainstormRequestStatus.SUCCESS,
                )
                await db.commit()
        return bool(assertions.get("success"))
    observer = assertions["observer"]
    timings: dict[str, float] = {}
    counts: dict[str, int | float] = {"n_scorecards": len(scorecards)}
    run_start = time.perf_counter()

    # TODO: generate a new nsec for the observer of the observer
    with _timed(timings, "nsec_lookup"):
        async with db_session() as db:
            # Sub-timers to localise the (highly variable, 2-6s) nsec_lookup cost.
            # Each still carries the _timed blind spot, but together they isolate
            # which await dominates: the SELECT, the status UPDATE, or the commit.
            with _timed(timings, "nsec_select"):
                (
                    nsec_db_obj,
                    _was_created_now,
                ) = await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(
                    db, pubkey=observer
                )
            assert nsec_db_obj.pubkey == observer
            # Captured while the session is live — read again below to decide
            # whether this Assistant still needs its kind-0 profile published.
            assistant_kind0_published_at = nsec_db_obj.assistant_kind0_published_at
            # This run's force-full override (drift repair), read in the
            # existing session. settings default OR the per-run override.
            request_row = await select_brainstorm_request_by_id_on_db(db, run_id)
            relay_full_sync = resolve_full_sync(
                settings.relay_full_sync, request_row.force_full_relay
            )
            if not relay_full_sync and await relay_publish_gap_pending_on_db(
                db, observer, run_id
            ):
                logger.warning(
                    f"TA publish: an earlier run failed to publish; forcing a full "
                    f"relay sync (run={run_id} observer={observer})"
                )
                relay_full_sync = True
                await mark_brainstorm_request_force_full_relay_on_db(db, run_id)
            with _timed(timings, "nsec_ta_update"):
                await update_brainstorm_request_ta_status_by_id_on_db(
                    db,
                    brainstorm_request_id=run_id,
                    status=BrainstormRequestStatus.ONGOING,
                )
            with _timed(timings, "nsec_commit"):
                await db.commit()

    try:
        # The worker leaves out cards below its cutoff; against a lower one here
        # they would read as dropped and be deleted.
        cutoff = settings.cutoff_of_valid_graperank_scores
        if assertions["publishCutoff"] > cutoff:
            raise ValueError(
                f"the worker's publish cutoff {assertions['publishCutoff']} "
                f"is above CUTOFF_OF_VALID_GRAPERANK_SCORES={cutoff}"
            )
        keys = Keys.parse(secret_key=nsec_db_obj.nsec)

        await ensure_assistant_kind0_published(
            observer, assistant_kind0_published_at, timings
        )

        with _timed(timings, "prepare"):
            # In a thread, like the plan below: 0.6s of pure Python on a full
            # run, which the event loop would otherwise wait out.
            ta_inputs = await asyncio.to_thread(
                get_ta_inputs, assertions, relay_full_sync
            )

        with _timed(timings, "last_published"):
            async with db_session() as db:
                previously_published_pubkeys = (
                    await get_last_published_pubkeys_by_pubkey_on_db(
                        db, pubkey=observer
                    )
                )
                compromised = await select_compromised_pubkeys_on_db(db)

        with _timed(timings, "compute_deletes"):
            # Fetch-free local-diff delete set; catches drops the algo never
            # reported. Independent of full-sync: that re-asserts, it does not delete.
            plan = await asyncio.to_thread(
                plan_publish,
                assertions,
                previously_published=previously_published_pubkeys,
                cutoff=settings.cutoff_of_valid_graperank_scores,
            )
            ta_inputs, plan = await asyncio.to_thread(
                pin_compromised, ta_inputs, plan, compromised
            )
            currently_published_pubkeys = plan.currently_published
        counts["n_signed"] = len(ta_inputs)
        counts["n_compromised_zeroed"] = sum(
            1 for i in ta_inputs if i.observee in compromised
        )
        counts["n_above_cutoff"] = len(currently_published_pubkeys)
        counts["n_relay_deletes"] = len(plan.deletes)
        counts["n_deletion_events"] = -(-len(plan.deletes) // DELETION_COORDS_PER_EVENT)

        # Signed and sent as one stream; the run fails unless the relay OKs every
        # event, so last_published_pubkeys never records an unconfirmed TA.
        with _timed(timings, "publish"):
            async with LoopProbe() as probe:
                publish_stats = await _publish(
                    ta_inputs, plan.deletes, keys, nsec_db_obj.nsec, timings, counts
                )
        timings["acked"] = publish_stats.t_acked
        counts.update(_publish_counts(publish_stats))
        counts.update(probe.summary())
        if publish_stats.aborted or publish_stats.n_unacked:
            raise RuntimeError(
                f"relay publish incomplete: {publish_stats.n_acked}/"
                f"{publish_stats.n_events} events acked (aborted="
                f"{publish_stats.aborted}, samples={publish_stats.failure_samples})"
            )

        with _timed(timings, "late_compromised"):
            counts["n_compromised_late"] = await zero_newly_compromised(
                ta_inputs, compromised, keys
            )

        with _timed(timings, "final_db"):
            async with db_session() as db:
                await update_brainstorm_request_ta_status_by_id_on_db(
                    db,
                    brainstorm_request_id=run_id,
                    status=BrainstormRequestStatus.SUCCESS,
                )

                # The relay can't be dirty here (unacked → raised above), so the
                # baseline is exactly this run's above-cutoff set.
                await update_last_published_pubkeys_by_pubkey_on_db(
                    db,
                    pubkey=observer,
                    published_pubkeys=currently_published_pubkeys,
                    graperank_request_id=run_id,
                )

                # Freshness clock for the scheduler — advanced only on success.
                await update_last_time_published_graperank_on_db(db, pubkey=observer)

                # Measured publish duration for the scheduler's throughput metrics.
                await update_brainstorm_request_publish_duration_by_id_on_db(
                    db, run_id, round(time.perf_counter() - run_start, 3)
                )

                # A successful full run brings the observer in sync → clear the
                # every-Nth backstop counter (incl. an admin resync).
                if relay_full_sync:
                    await reset_runs_since_full_on_db(db, pubkey=observer)

                await db.commit()

        _log_publish_timing(run_id, observer, timings, counts, run_start)
        return True
    except Exception as e:
        logger.error(f"Error on request {run_id} , {e}")
        _log_publish_timing(run_id, observer, timings, counts, run_start, error=str(e))
        async with db_session() as db:
            await update_brainstorm_request_ta_status_by_id_on_db(
                db,
                brainstorm_request_id=run_id,
                status=BrainstormRequestStatus.FAILURE,
            )

            await db.commit()
        return False
