"""The Scheduler's candidate query against the rule it states, worked out here
in Python over the same randomised runs. Real Postgres; everything happens in
one transaction that is rolled back."""

import asyncio
import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql

from app.core.database import async_session_factory, engine
from app.db_models import (
    BlockedPubkey,
    BrainstormNsec,
    BrainstormRequest,
    CompromisedPubkey,
    Scheduling,
)
from app.repos.brainstorm_request_repo import (
    failed_run_condition,
    in_pipeline_condition,
)
from app.repos.scheduler_repo import load_scheduler_candidates_on_db
from app.services.scheduler import SchedulerCandidate, request_in_pipeline

pytestmark = pytest.mark.integration

START = datetime(2026, 1, 1)
STATUSES = ["success", "failure", "failure", "waiting", "ongoing"]
# None, no code, a code that counts, and the one that doesn't.
ERRORS = [None, {"message": "m"}, {"code": "UNKNOWN"}, {"code": "NO_ELIGIBLE_USERS"}]
PLATFORM = "platform"


def _run(pubkey: str | None, rng: random.Random, statuses: list[str]):
    status = rng.choice(statuses)
    # Whole hours, so two runs of a user often share an updated_at.
    at = START + timedelta(hours=rng.randrange(12))
    return BrainstormRequest(
        algorithm="graperank",
        parameters=pubkey or "",
        pubkey=pubkey,
        status=status,
        status_ta_publication=rng.choice(["success", "failure", "success", "waiting"]),
        error=rng.choice(ERRORS) if status == "failure" else None,
        created_at=at,
        updated_at=at,
    )


def _expected(nsec, runs, policy, failures_since) -> SchedulerCandidate | None:
    if any(request_in_pipeline(r.status, r.status_ta_publication) for r in runs):
        return None
    # A run whose publish failed is a failed run: its calculation succeeded, but
    # the user's Scores are as old as before.
    successes = [
        r.updated_at
        for r in runs
        if r.status == "success" and r.status_ta_publication == "success"
    ]
    failures = [
        r.updated_at
        for r in runs
        if (r.status == "success" and r.status_ta_publication == "failure")
        or (
            r.status == "failure" and (r.error or {}).get("code") != "NO_ELIGIBLE_USERS"
        )
    ]
    # Whose last failure is older than any backoff is reported as having none.
    if not any(
        r.updated_at >= failures_since
        for r in runs
        if "failure" in (r.status, r.status_ta_publication)
    ):
        failures = []
    since = max(successes, default=None)
    return SchedulerCandidate(
        pubkey=nsec.pubkey,
        priority=policy.priority if policy else 1,
        interval_seconds=policy.schedule_interval_seconds if policy else 86400,
        enabled=policy.enabled if policy else True,
        last_published=nsec.last_time_published_graperank,
        last_failed_at=max(failures, default=None),
        consecutive_failures=sum(since is None or at > since for at in failures),
    )


@pytest.mark.parametrize("aware_columns", [False, True])
@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("since_hour", [0, 8])
def test_the_query_agrees_with_the_rule(seed, aware_columns, since_hour):
    rng = random.Random(seed)
    failures_since = START + timedelta(hours=since_hour)

    async def body():
        await engine.dispose()
        async with async_session_factory() as db:
            try:
                await db.execute(text("SET LOCAL TIME ZONE 'UTC'"))
                if aware_columns:  # as in production
                    for column in ("created_at", "updated_at"):
                        await db.execute(
                            text(
                                "ALTER TABLE brainstorm_request "
                                f"ALTER {column} TYPE timestamptz"
                            )
                        )
                policy = Scheduling(
                    name=f"parity-{seed}",
                    schedule_interval_seconds=3600,
                    priority=7,
                    enabled=False,
                )
                db.add(policy)
                await db.flush()

                expected = {}
                pubkeys = [f"parity-{i}" for i in range(150)] + [PLATFORM]
                for i, pubkey in enumerate(pubkeys):
                    nsec = BrainstormNsec(
                        pubkey=pubkey,
                        nsec="x",
                        scheduling_id=policy.id if i % 4 == 0 else None,
                        last_time_published_graperank=rng.choice([None, START]),
                    )
                    # Most users finished, or nearly all would be in the pipeline.
                    statuses = STATUSES if i % 5 == 0 else ["success", "failure"]
                    if i % 7 == 0:
                        statuses = ["failure"]  # never succeeded
                    runs = [_run(pubkey, rng, statuses) for _ in range(i % 6)]
                    if i % 5:
                        for run in runs:
                            if run.status_ta_publication == "waiting":
                                run.status_ta_publication = "success"
                    db.add(nsec)
                    db.add_all(runs)
                    compromised = i % 11 == 10
                    if compromised:
                        db.add(
                            CompromisedPubkey(
                                pubkey=pubkey,
                                proof_event={},
                                proof_event_id="x",
                                added_by="x",
                            )
                        )
                    blocked = i % 13 == 12
                    if blocked:
                        db.add(BlockedPubkey(pubkey=pubkey))
                    candidate = _expected(
                        nsec, runs, policy if i % 4 == 0 else None, failures_since
                    )
                    if candidate and not (compromised or blocked or pubkey == PLATFORM):
                        expected[pubkey] = candidate
                # Runs of nobody in particular belong to no candidate.
                db.add_all([_run(None, rng, STATUSES) for _ in range(5)])
                await db.flush()

                found = await load_scheduler_candidates_on_db(
                    db,
                    platform_pubkey=PLATFORM,
                    default_priority=1,
                    default_interval_seconds=86400,
                    default_enabled=True,
                    failures_since=failures_since,
                )
                return expected, [c for c in found if c.pubkey in set(pubkeys)]
            finally:
                await db.rollback()
                await engine.dispose()

    expected, found = asyncio.run(body())
    assert len(found) == len({c.pubkey for c in found})
    assert {c.pubkey: c for c in found} == expected
    # The data reaches the cases that matter.
    assert any(c.consecutive_failures > 1 for c in found)
    assert any(c.last_failed_at and c.consecutive_failures == 0 for c in found)
    assert 0 < len(expected) < 150


@pytest.mark.parametrize(
    "condition, index",
    [
        (in_pipeline_condition, "ix_brainstorm_request_in_pipeline"),
        (failed_run_condition, "ix_brainstorm_request_failed"),
    ],
)
def test_a_partial_index_covers_the_condition(condition, index):
    """Their SQL is written twice. Were they to differ, the query would still be
    right, but read the whole table every cycle."""
    statement = select(BrainstormRequest.pubkey).where(condition())
    sql = statement.compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    )

    async def body():
        await engine.dispose()
        async with async_session_factory() as db:
            try:
                await db.execute(text("SET LOCAL enable_seqscan = off"))
                plan = await db.execute(text(f"EXPLAIN {sql}"))
                return "\n".join(plan.scalars())
            finally:
                await db.rollback()
                await engine.dispose()

    assert index in asyncio.run(body())
