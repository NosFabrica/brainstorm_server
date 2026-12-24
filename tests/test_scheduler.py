"""Behavioral tests for the auto-scheduler decision core.

The scheduler's I/O (Postgres candidate query, Neo4j follow-check, Redis lock,
enqueue) is thin; the decisions that matter — who is overdue, in what order,
and how many to admit — live in pure functions tested here.
"""

import asyncio
from datetime import datetime, timedelta

from app.services.scheduler import (
    SchedulerCandidate,
    admission_budget,
    is_overdue,
    rank_overdue_candidates,
    request_in_pipeline,
    retry_backoff,
)
from app.services.leader_lock import (
    SCHEDULER_LOCK_KEY,
    acquire_or_renew_leader,
    release_leader,
)


class _FakeRedis:
    """Minimal async Redis honoring SET NX/XX semantics (TTL ignored)."""

    def __init__(self):
        self.store = {}

    async def set(self, key, val, nx=False, xx=False, px=None):
        exists = key in self.store
        if nx and exists:
            return None
        if xx and not exists:
            return None
        self.store[key] = val
        return True

    async def get(self, key):
        return self.store.get(key)

    async def eval(self, _script, _numkeys, key, value):
        """`leader_lock._RELEASE`, the only script used here."""
        if self.store.get(key) == value:
            del self.store[key]

NOW = datetime(2026, 1, 1, 12, 0, 0)
DAY = 86400


def _cand(pubkey="a", priority=0, interval=DAY, last_published=None,
          last_failed_at=None, enabled=True, consecutive_failures=1):
    return SchedulerCandidate(
        consecutive_failures=consecutive_failures,
        pubkey=pubkey,
        priority=priority,
        interval_seconds=interval,
        last_published=last_published,
        last_failed_at=last_failed_at,
        enabled=enabled,
    )


def test_never_published_user_is_overdue():
    assert is_overdue(_cand(last_published=None), NOW) is True


def test_overdue_only_past_the_tier_cadence():
    fresh = _cand(interval=DAY, last_published=NOW - timedelta(hours=23))
    stale = _cand(interval=DAY, last_published=NOW - timedelta(hours=25))
    assert is_overdue(fresh, NOW) is False
    assert is_overdue(stale, NOW) is True


def test_rank_orders_highest_priority_first():
    low = _cand(pubkey="low", priority=0, last_published=None)
    high = _cand(pubkey="high", priority=2, last_published=None)
    ranked = rank_overdue_candidates([low, high], NOW)
    assert [c.pubkey for c in ranked] == ["high", "low"]


def test_rank_most_overdue_first_within_a_tier():
    recent = _cand(pubkey="recent", priority=0, last_published=NOW - timedelta(days=2))
    ancient = _cand(pubkey="ancient", priority=0, last_published=NOW - timedelta(days=9))
    never = _cand(pubkey="never", priority=0, last_published=None)
    ranked = rank_overdue_candidates([recent, ancient, never], NOW)
    assert [c.pubkey for c in ranked] == ["never", "ancient", "recent"]


def test_disabled_policy_candidate_is_excluded():
    on = _cand(pubkey="on", last_published=None)
    off = _cand(pubkey="off", last_published=None, enabled=False)
    ranked = rank_overdue_candidates([on, off], NOW)
    assert [c.pubkey for c in ranked] == ["on"]


def test_recently_failed_user_excluded_until_backoff_elapses():
    just_failed = _cand(pubkey="just", last_published=None,
                        last_failed_at=NOW - timedelta(minutes=10))
    failed_long_ago = _cand(pubkey="old", last_published=None,
                            last_failed_at=NOW - timedelta(minutes=40))
    ranked = rank_overdue_candidates([just_failed, failed_long_ago], NOW,
                                     retry_backoff_seconds=1800)
    assert [c.pubkey for c in ranked] == ["old"]


def test_retry_backoff_doubles_per_consecutive_failure_up_to_cap():
    assert [retry_backoff(n, base=3600, cap=8 * 3600) for n in (0, 1, 2, 3, 4, 5, 100)] == [
        3600, 3600, 7200, 14400, 28800, 28800, 28800,
    ]


def test_repeatedly_failing_user_waits_longer_before_retry():
    failed_at = NOW - timedelta(hours=3)
    once = _cand(pubkey="once", last_failed_at=failed_at, consecutive_failures=1)
    thrice = _cand(pubkey="thrice", last_failed_at=failed_at, consecutive_failures=3)
    ranked = rank_overdue_candidates([once, thrice], NOW, retry_backoff_seconds=3600)
    assert [c.pubkey for c in ranked] == ["once"]


def test_admission_budget_is_target_minus_inflight():
    assert admission_budget(target=1, inflight=0, interactive_in_flight=False) == 1
    assert admission_budget(target=3, inflight=1, interactive_in_flight=False) == 2
    assert admission_budget(target=1, inflight=1, interactive_in_flight=False) == 0
    assert admission_budget(target=1, inflight=5, interactive_in_flight=False) == 0


def test_admission_yields_entirely_while_interactive_in_flight():
    assert admission_budget(target=5, inflight=0, interactive_in_flight=True) == 0


def test_request_in_pipeline_excludes_terminal_runs():
    # Still working -> in pipeline.
    assert request_in_pipeline("waiting", "waiting") is True
    assert request_in_pipeline("ongoing", "waiting") is True
    assert request_in_pipeline("success", "waiting") is True   # publish pending
    assert request_in_pipeline("success", "ongoing") is True   # publishing
    # Terminal -> not in pipeline.
    assert request_in_pipeline("success", "success") is False
    assert request_in_pipeline("failure", "waiting") is False  # dead calc must not block
    assert request_in_pipeline("success", "failure") is False  # publish failed = done


def test_only_one_instance_holds_the_leader_lock():
    redis = _FakeRedis()

    async def _run():
        a = await acquire_or_renew_leader(redis, "instance-A", ttl_ms=120000, key=SCHEDULER_LOCK_KEY)
        b = await acquire_or_renew_leader(redis, "instance-B", ttl_ms=120000, key=SCHEDULER_LOCK_KEY)
        renew = await acquire_or_renew_leader(redis, "instance-A", ttl_ms=120000, key=SCHEDULER_LOCK_KEY)
        return a, b, renew

    a, b, renew = asyncio.run(_run())
    assert a is True       # first acquires
    assert b is False      # second is locked out
    assert renew is True   # holder renews


def test_two_jobs_on_different_keys_do_not_lock_each_other_out():
    """The key is required rather than defaulted precisely so a job cannot
    silently inherit another's — one of the two would simply never run."""
    from app.services.leader_lock import BILLING_LOCK_KEY

    redis = _FakeRedis()

    async def _run():
        scheduler = await acquire_or_renew_leader(
            redis, "instance-A", ttl_ms=120000, key=SCHEDULER_LOCK_KEY
        )
        billing = await acquire_or_renew_leader(
            redis, "instance-A", ttl_ms=120000, key=BILLING_LOCK_KEY
        )
        return scheduler, billing

    assert asyncio.run(_run()) == (True, True)


def test_has_grapevine_is_whether_the_user_follows_someone(monkeypatch):
    """The scheduler's no-follows rule, which the Treasure Map's check shares."""
    from contextlib import asynccontextmanager

    from app.cronjobs import scheduler as loop

    follows = {"a": 2, "b": 0}

    @asynccontextmanager
    async def session():
        yield None

    async def count(_session, pubkey):
        return follows[pubkey]

    monkeypatch.setattr(loop.neo4j_driver, "session", session)
    monkeypatch.setattr(loop, "count_user_follows", count)
    assert asyncio.run(loop.has_grapevine("a")) is True
    assert asyncio.run(loop.has_grapevine("b")) is False


def _admitted_by_a_cycle(
    monkeypatch, candidates, following, target=5, alone_until=None
):
    """The pubkeys one `_run_cycle` admits, in order, and the batches it asked
    the graph about."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.cronjobs import scheduler as loop

    batches = []

    @asynccontextmanager
    async def session():
        yield None

    async def ask(_session, pubkeys):
        batches.append(pubkeys)
        return following & set(pubkeys)

    default = SimpleNamespace(priority=0, schedule_interval_seconds=DAY, enabled=True)
    monkeypatch.setattr(loop.settings, "scheduler_inflight_target", target)
    monkeypatch.setattr(
        loop, "count_scheduled_publishing_inflight_on_db", AsyncMock(return_value=0)
    )
    monkeypatch.setattr(
        loop, "any_interactive_in_pipeline_on_db", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(
        loop, "get_default_scheduling_on_db", AsyncMock(return_value=default)
    )
    monkeypatch.setattr(
        loop,
        "load_scheduler_candidates_on_db",
        AsyncMock(return_value=candidates),
    )
    monkeypatch.setattr(loop.neo4j_driver, "session", session)
    monkeypatch.setattr(loop, "pubkeys_following_someone", ask)
    monkeypatch.setattr(loop, "_admitted_counts", {})
    if alone_until is None:
        alone_until = {}
    monkeypatch.setattr(loop, "_alone_until", alone_until)
    enqueue = AsyncMock()
    monkeypatch.setattr(loop, "create_brainstorm_request", enqueue)

    asyncio.run(loop._run_cycle(None))

    return [c.kwargs["pubkey"] for c in enqueue.call_args_list], batches


def test_a_cycle_admits_only_users_who_follow_someone(monkeypatch):
    """`_run_cycle` skips a candidate with no grapevine, by the rule the
    Treasure Map reads Scores' upkeep with."""
    candidates = [_cand(pubkey="alone"), _cand(pubkey="follows")]
    admitted, _ = _admitted_by_a_cycle(monkeypatch, candidates, {"follows"})
    assert admitted == ["follows"]


def test_a_cycle_asks_about_many_candidates_at_once(monkeypatch):
    """Users with no follows stay overdue for good, and rank first."""
    from app.cronjobs import scheduler as loop

    n = loop.FOLLOWS_CHECK_BATCH + 1
    candidates = [_cand(pubkey=f"alone-{i}") for i in range(n)]
    candidates += [_cand(pubkey=p, last_published=NOW - timedelta(days=9)) for p in "ab"]
    candidates.append(_cand(pubkey="high", priority=3))

    admitted, batches = _admitted_by_a_cycle(
        monkeypatch, candidates, {"a", "b", "high"}, target=2
    )

    assert admitted == ["high", "a"]  # highest lane first, then the next eligible
    assert [len(b) for b in batches] == [1, loop.FOLLOWS_CHECK_BATCH, 3]


def test_who_follows_no_one_is_not_asked_about_every_cycle(monkeypatch):
    from app.cronjobs import scheduler as loop

    people = ["alone", "a"]
    alone: dict[str, float] = {}

    def cycle(following):
        return _admitted_by_a_cycle(
            monkeypatch,
            [_cand(pubkey=p) for p in people],
            following,
            alone_until=alone,
        )

    assert cycle({"a"}) == (["a"], [["alone", "a"]])
    # Only the ones it doesn't know: a follow list can be emptied.
    assert cycle({"a"}) == (["a"], [["a"]])

    # Later they follow someone, and are asked about again.
    now = loop.time.monotonic()
    monkeypatch.setattr(loop.time, "monotonic", lambda: now + loop.ALONE_SECONDS + 1)
    assert cycle({"alone", "a"}) == (["alone", "a"], [["alone", "a"]])
    assert alone == {}


def _cycles(monkeypatch, body):
    """Run the scheduler loop with its cycle recorded, and `body` beside it."""
    from contextlib import asynccontextmanager

    from app.cronjobs import scheduler as loop

    redis, cycles = _FakeRedis(), []

    @asynccontextmanager
    async def session():
        yield None

    async def cycle(_db):
        cycles.append(1)

    monkeypatch.setattr(loop.settings, "scheduler_enabled", True)
    monkeypatch.setattr(loop, "db_session", session)
    monkeypatch.setattr(loop, "redis_client", redis)
    monkeypatch.setattr(loop, "_run_cycle", cycle)
    monkeypatch.setattr(loop, "run_ended", asyncio.Event())
    monkeypatch.setattr(loop, "WAKE_DELAY_SECONDS", 0.02)

    async def run():
        task = asyncio.create_task(loop.scheduler_cronjob())
        await asyncio.sleep(0.05)
        await body(loop, redis, cycles)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    return redis


def test_a_run_ending_wakes_the_scheduler_once(monkeypatch):
    async def body(loop, _redis, cycles):
        assert len(cycles) == 1
        for _ in range(3):  # its summary, its publish, another run's
            loop.run_ended.set()
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.1)
        assert len(cycles) == 2

    _cycles(monkeypatch, body)


def test_a_stopped_scheduler_gives_up_the_lock(monkeypatch):
    async def body(_loop, redis, _cycles):
        assert SCHEDULER_LOCK_KEY in redis.store

    assert _cycles(monkeypatch, body).store == {}


def test_a_lock_another_instance_took_is_not_released():
    redis = _FakeRedis()
    redis.store[SCHEDULER_LOCK_KEY] = "instance-B"
    asyncio.run(release_leader(redis, "instance-A", key=SCHEDULER_LOCK_KEY))
    assert redis.store == {SCHEDULER_LOCK_KEY: "instance-B"}


def test_only_a_run_that_succeeded_wakes_the_scheduler(monkeypatch):
    """A failure waits for the minute's cycle: with a relay or a worker down,
    each failed run would otherwise start the next one at once."""
    from app.message_queue_tasks import message_queue_consumer as consumer

    woken = []
    monkeypatch.setattr(consumer, "wake_scheduler", lambda: woken.append(1))

    async def failed(_message):
        return False

    async def breaks(_message):
        raise RuntimeError("boom")

    async def works(_message):
        return True

    asyncio.run(consumer.wakes_scheduler(failed)({}))
    try:
        asyncio.run(consumer.wakes_scheduler(breaks)({}))
    except RuntimeError:
        pass
    assert woken == []
    asyncio.run(consumer.wakes_scheduler(works)({}))
    assert len(woken) == 1


def test_a_dropped_result_does_not_wake_the_scheduler(monkeypatch):
    from unittest.mock import AsyncMock

    from app.message_queue_tasks import message_queue_consumer as consumer

    woken = []
    monkeypatch.setattr(consumer, "wake_scheduler", lambda: woken.append(1))
    monkeypatch.setattr(consumer, "_superseded_by", AsyncMock(return_value="left"))
    handler, fail = AsyncMock(return_value=True), AsyncMock()

    step = consumer.wakes_scheduler(consumer.unless_superseded(handler, fail))
    asyncio.run(step({"private_id": 7}))

    fail.assert_awaited_once()
    assert woken == []
