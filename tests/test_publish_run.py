"""One TA publish run, end to end with the DB and relay faked.

The relay is the only sink: a clean run prunes the baseline to the current
above-cutoff set, an unacked publish fails the run without touching the
baseline, and a forced full relay run resets the every-Nth backstop.
"""

import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nostr_sdk import Keys

from app.db_models import BrainstormRequestStatus
from app.message_queue_tasks import upload_nostr_events as upload
from app.message_queue_tasks.publish_process import (
    ChildPublish,
    PublishProcessDied,
)
from app.message_queue_tasks.relay_publisher import PublishStats, combined
from app.message_queue_tasks.ta_signing import TaInput
from app.services import ta_relay_access

OBSERVER = "a" * 64


def _message(changed: list[str]) -> dict:
    def card(observee: str, influence: float) -> dict:
        return {
            "observer": OBSERVER,
            "observee": observee,
            "influence": influence,
            "hops": 1,
            "trusted_followers": 0,
            "trusted_reporters": 0,
            "trusted_muters": 0,
        }

    return {
        "private_id": 7,
        "result": {
            "observer": OBSERVER,
            "success": True,
            "publishCutoff": 0.02,
            "scorecards": {"hi": card("hi", 0.9), "lo": card("lo", 0.01)},
            "duration_seconds": 1.0,
            "changedScorePubkeys": changed,
        },
    }


class _Relay:
    """Stands in for `publish_events`: drains the signed stream, OKs all or none."""

    def __init__(self, fail: bool = False):
        self.sent: list = []
        self.calls: list[list] = []
        self.fail = fail

    async def publish(self, url, events, _config=None) -> PublishStats:
        batch = [e async for e in events]
        self.calls.append(batch)
        self.sent += batch
        n = len(batch)
        return PublishStats(n_events=n, n_acked=0 if self.fail else n)


@pytest.fixture
def run(monkeypatch):
    keys = Keys.generate()
    relay = _Relay()
    repo = SimpleNamespace(
        persist=AsyncMock(),
        reset=AsyncMock(),
        ta_status=AsyncMock(),
    )
    request_row = SimpleNamespace(force_full_relay=False)

    @asynccontextmanager
    async def _fake_db_session():
        yield AsyncMock()

    nsec_row = SimpleNamespace(
        pubkey=OBSERVER,
        nsec=keys.secret_key().to_hex(),
        assistant_kind0_published_at=datetime(2026, 1, 1),
    )
    monkeypatch.setattr(upload, "db_session", _fake_db_session)
    monkeypatch.setattr(ta_relay_access, "publish_events", relay.publish)
    monkeypatch.setattr(
        upload,
        "get_or_create_brainstorm_observer_nsec_by_pubkey_on_db",
        AsyncMock(return_value=(nsec_row, False)),
    )
    monkeypatch.setattr(
        upload,
        "select_brainstorm_request_by_id_on_db",
        AsyncMock(side_effect=lambda db, rid: request_row),
    )
    monkeypatch.setattr(
        upload, "update_brainstorm_request_ta_status_by_id_on_db", repo.ta_status
    )
    monkeypatch.setattr(
        upload,
        "get_last_published_pubkeys_by_pubkey_on_db",
        AsyncMock(return_value=["hi", "gone"]),
    )
    monkeypatch.setattr(
        upload, "update_last_published_pubkeys_by_pubkey_on_db", repo.persist
    )
    monkeypatch.setattr(
        upload, "update_last_time_published_graperank_on_db", AsyncMock()
    )
    monkeypatch.setattr(
        upload, "update_brainstorm_request_publish_duration_by_id_on_db", AsyncMock()
    )
    monkeypatch.setattr(upload, "reset_runs_since_full_on_db", repo.reset)
    monkeypatch.setattr(
        upload, "relay_publish_gap_pending_on_db", AsyncMock(return_value=False)
    )
    compromised: set[str] = set()
    monkeypatch.setattr(
        upload,
        "select_compromised_pubkeys_on_db",
        AsyncMock(side_effect=lambda db: compromised),
    )

    def _go(changed: list[str], force_full_relay: bool = False) -> bool:
        request_row.force_full_relay = force_full_relay
        return asyncio.run(upload.process_nostr_upload_message(_message(changed)))

    return SimpleNamespace(go=_go, relay=relay, repo=repo, compromised=compromised)


def _final_status(repo) -> BrainstormRequestStatus:
    return repo.ta_status.await_args.kwargs["status"]


def _persisted(repo) -> list[str]:
    return sorted(repo.persist.await_args.kwargs["published_pubkeys"])


def test_clean_run_succeeds_and_prunes_the_baseline(run):
    published = run.go(changed=["hi"])

    assert published is True
    assert _final_status(run.repo) == BrainstormRequestStatus.SUCCESS
    # One TA for "hi", one kind-5 for "gone".
    assert len(run.relay.sent) == 2
    assert _persisted(run.repo) == ["hi"]
    run.repo.reset.assert_not_awaited()


def test_unacked_publish_fails_the_run_and_keeps_the_baseline(run):
    run.relay.fail = True

    published = run.go(changed=["hi"])

    assert published is False
    assert _final_status(run.repo) == BrainstormRequestStatus.FAILURE
    run.repo.persist.assert_not_awaited()


def test_full_relay_run_resets_the_backstop(run):
    run.go(changed=[], force_full_relay=True)

    assert len(run.relay.sent) == 2  # "hi" re-asserted though unchanged
    run.repo.reset.assert_awaited_once()


def _empty(success: bool) -> dict:
    return {
        "private_id": 7,
        "result": {"scorecards": {}, "duration_seconds": 1.0, "success": success},
    }


def test_a_calc_with_no_scorecards_closes_the_publish_stage(run):
    # Left Waiting, the run held scheduler admission for everyone until the 7h reap.
    asyncio.run(upload.process_nostr_upload_message(_empty(success=True)))

    assert (
        run.repo.ta_status.await_args.kwargs["status"]
        == BrainstormRequestStatus.SUCCESS
    )
    assert run.relay.sent == []


def test_a_failed_calc_leaves_the_publish_stage_to_its_own_consumer(run):
    asyncio.run(upload.process_nostr_upload_message(_empty(success=False)))

    run.repo.ta_status.assert_not_awaited()


def _ranks(sent) -> dict[str, str]:
    """`d` -> `rank` of each TA sent; kind-5 deletions are left out."""
    import json

    out = {}
    for event in sent:
        e = json.loads(event.json)
        if e["kind"] == 30382:
            tags = {t[0]: t[1] for t in e["tags"]}
            out[tags["d"]] = tags["rank"]
    return out


def _deleted(sent) -> list[str]:
    import json

    return [
        t[1].rsplit(":", 1)[1]
        for event in sent
        for t in json.loads(event.json)["tags"]
        if json.loads(event.json)["kind"] == 5 and t[0] == "a"
    ]


def test_a_compromised_account_is_published_at_rank_zero(run):
    """Its computed 90 never leaves; rank 0 does, and it stays in the baseline."""
    run.compromised.add("hi")

    run.go(changed=["hi"])

    assert _ranks(run.relay.sent) == {"hi": "0"}
    assert _persisted(run.repo) == ["hi"]


def test_a_compromised_account_is_not_re_signed_on_a_run_that_did_not_change_it(run):
    """Its zero went out when it was marked (or when its score last changed); a
    delta run that would send nothing for it sends nothing."""
    run.compromised.add("hi")

    run.go(changed=[])

    assert _ranks(run.relay.sent) == {}
    assert _persisted(run.repo) == ["hi"]


def test_a_compromised_account_below_cutoff_is_zeroed_once_not_deleted(run):
    """ "gone" was published and is no longer scored: normally a kind-5; compromised,
    a rank-0 TA instead. It leaves the baseline, so the next run sends nothing."""
    run.compromised.add("gone")

    run.go(changed=["hi"])

    assert _ranks(run.relay.sent) == {"hi": "90", "gone": "0"}
    assert _deleted(run.relay.sent) == []
    assert _persisted(run.repo) == ["hi"]


def test_an_account_marked_mid_run_is_zeroed_after_the_publish(run, monkeypatch):
    """The run read the marked set before "hi" was marked and published its 90;
    the re-read after the publish sends rank 0, dated after that 90."""
    monkeypatch.setattr(
        upload,
        "select_compromised_pubkeys_on_db",
        AsyncMock(side_effect=[set(), {"hi"}]),
    )

    run.go(changed=["hi"])

    first, late = run.relay.calls
    assert _ranks(first) == {"hi": "90"}
    assert _ranks(late) == {"hi": "0"}
    created = lambda batch: max(
        json.loads(e.json)["created_at"] for e in batch
    )  # noqa: E731
    assert created(late) > created(first)
    assert _final_status(run.repo) == BrainstormRequestStatus.SUCCESS


def test_a_compromised_account_the_observer_never_published_gets_nothing(run):
    run.compromised.add("lo")  # below cutoff, never published

    run.go(changed=["hi", "lo"])

    assert _ranks(run.relay.sent) == {"hi": "90"}
    assert _persisted(run.repo) == ["hi"]


def test_a_worker_cutoff_above_the_servers_fails_the_run(run):
    message = _message(changed=["hi"])
    message["result"]["publishCutoff"] = 0.5
    asyncio.run(upload.process_nostr_upload_message(message))

    # Cards between the two cutoffs are missing: they would read as dropped.
    assert _final_status(run.repo) == BrainstormRequestStatus.FAILURE
    assert run.relay.sent == []


@pytest.fixture
def child(run, monkeypatch):
    """The run's publish goes to a child process, faked at its call."""
    monkeypatch.setattr(upload.settings, "ta_publish_process_threshold", 1)
    publish = AsyncMock()
    monkeypatch.setattr(ta_relay_access, "publish_in_child", publish)
    return publish


def _child_result(n_events: int, n_acked: int) -> ChildPublish:
    return ChildPublish(PublishStats(n_events=n_events, n_acked=n_acked), 0.1, 50.0)


def test_a_large_run_is_published_by_the_child(run, child):
    child.return_value = _child_result(2, 2)

    run.go(changed=["hi"])

    assert run.relay.calls == []
    _, inputs, deletes, _ = child.await_args.args
    assert [i.observee for i in inputs] == ["hi"] and deletes == ["gone"]
    assert _final_status(run.repo) == BrainstormRequestStatus.SUCCESS
    assert _persisted(run.repo) == ["hi"]


@pytest.mark.parametrize("threshold", [0, 2])
def test_a_small_run_or_the_child_switched_off_stays_in_process(
    run, child, monkeypatch, threshold
):
    monkeypatch.setattr(upload.settings, "ta_publish_process_threshold", threshold)

    run.go(changed=["hi"])

    child.assert_not_awaited()
    assert len(run.relay.sent) == 2


@pytest.mark.parametrize("error", [PublishProcessDied("exit -9"), OSError("no memory")])
def test_a_child_that_dies_or_cannot_start_is_done_over_in_process(run, child, error):
    child.side_effect = error

    run.go(changed=["hi"])

    assert len(run.relay.sent) == 2
    assert _final_status(run.repo) == BrainstormRequestStatus.SUCCESS
    assert _persisted(run.repo) == ["hi"]


@pytest.mark.parametrize(
    "outcome", [_child_result(2, 1), RuntimeError("publish process: boom")]
)
def test_a_child_that_reports_a_failure_fails_the_run(run, child, outcome):
    child.side_effect = [outcome]

    run.go(changed=["hi"])

    assert run.relay.calls == []
    assert _final_status(run.repo) == BrainstormRequestStatus.FAILURE
    run.repo.persist.assert_not_awaited()


def test_a_run_cancelled_mid_publish_records_nothing(run, child):
    child.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        run.go(changed=["hi"])

    assert _final_status(run.repo) == BrainstormRequestStatus.ONGOING
    run.repo.persist.assert_not_awaited()


@pytest.mark.parametrize(
    "n_inputs, setting, cpus, expected",
    [
        (1_999, 2, 8, 0),  # below the threshold: no child
        (2_000, 2, 8, 1),
        (19_999, 2, 8, 1),  # the second would have too little to do
        (20_000, 2, 8, 2),
        (150_000, 2, 8, 2),
        (150_000, 9, 4, 3),  # one CPU is the server's
        (150_000, 2, 1, 1),
        (150_000, 0, 8, 1),
    ],
)
def test_how_many_children_a_run_gets(monkeypatch, n_inputs, setting, cpus, expected):
    monkeypatch.setattr(upload.settings, "ta_publish_process_threshold", 2_000)
    monkeypatch.setattr(upload.settings, "ta_publish_max_processes", setting)
    monkeypatch.setattr(upload, "_usable_cpus", lambda: cpus)
    assert upload._process_count(n_inputs) == expected


SHARDS = 3


@pytest.fixture
def split(monkeypatch):
    """`go(child)` publishes 7 TAs and a deletion over 3 children, each faked by
    `child(shard)`; the server's own publishes go to `relay`."""
    relay = _Relay()
    monkeypatch.setattr(ta_relay_access, "publish_events", relay.publish)
    monkeypatch.setattr(upload, "_process_count", lambda n: SHARDS)
    inputs = [TaInput(f"o{i}", 90 - i, 0, 0, 0, 1) for i in range(7)]
    keys = Keys.generate()
    counts: dict = {}

    async def go(child) -> PublishStats:
        async def fake(url, shard, deletes, nsec, connections, auth=None):
            assert deletes == []
            return await child(shard)

        monkeypatch.setattr(ta_relay_access, "publish_in_child", fake)
        return await upload._publish(inputs, ["gone"], keys, "nsec", {}, counts)

    return SimpleNamespace(
        go=lambda child: asyncio.run(go(child)),
        relay=relay,
        inputs=inputs,
        counts=counts,
    )


def test_children_share_the_tas_and_the_deletions_follow_once(split):
    shards = []

    async def child(shard):
        await asyncio.sleep(0.01)
        assert split.relay.calls == []  # no deletion while a TA is on its way
        shards.append(shard)
        return _child_result(len(shard), len(shard))

    stats = split.go(child)

    assert sorted(i for shard in shards for i in shard) == sorted(split.inputs)
    assert len(split.relay.calls) == 1 and _deleted(split.relay.sent) == ["gone"]
    assert stats.n_events == stats.n_acked == 8 and not stats.aborted


def test_only_a_dead_childs_share_is_done_over(split):
    dead = []

    async def child(shard):
        if not dead:
            dead.extend(shard)
            raise PublishProcessDied("exit -9")
        return _child_result(len(shard), len(shard))

    stats = split.go(child)

    again, deletions = split.relay.calls
    assert sorted(_ranks(again)) == sorted(i.observee for i in dead)
    assert _deleted(deletions) == ["gone"]
    assert stats.n_events == stats.n_acked == 8
    assert split.counts["child_died"] == 1


@pytest.mark.parametrize("short", ["unacked", "aborted"])
def test_a_share_that_did_not_land_leaves_the_whole_publish_incomplete(split, short):
    async def child(shard):
        if split.inputs[0] not in shard:
            return _child_result(len(shard), len(shard))
        if short == "unacked":
            return _child_result(len(shard), len(shard) - 1)
        stats = PublishStats(n_events=1, n_acked=1, aborted=True)
        return ChildPublish(stats, 0.1, 50.0)

    stats = split.go(child)

    assert stats.aborted or stats.n_unacked
    assert split.relay.calls == []


def test_a_child_that_sent_less_than_it_was_given_fails_the_run(split):
    async def child(shard):
        return _child_result(len(shard) - 1, len(shard) - 1)

    with pytest.raises(RuntimeError, match="of 3 events"):
        split.go(child)
    assert split.relay.calls == []


def test_one_child_failing_ends_the_others(split):
    ended = []

    async def child(shard):
        if split.inputs[0] in shard:
            await asyncio.sleep(0.01)
            raise RuntimeError("publish process: boom")
        try:
            await asyncio.sleep(3600)
        finally:
            ended.append(shard)

    with pytest.raises(RuntimeError, match="boom"):
        split.go(child)
    assert len(ended) == SHARDS - 1
    assert split.relay.calls == []


def test_the_parts_stats_add_up():
    a = PublishStats(5, 4, 1, 2, 1, False, Counter({"invalid": 3}), ["x"] * 3, 2.0, 9.0)
    b = PublishStats(3, 3, 0, 1, 0, True, Counter({"invalid": 1}), ["y"] * 3, 1.0, 4.0)
    idle = PublishStats()

    total = combined([a, b, idle])

    assert (total.n_events, total.n_acked, total.n_failed) == (8, 7, 1)
    assert (total.n_retried, total.n_reconnects, total.aborted) == (3, 1, True)
    assert total.rejected == {"invalid": 4}
    assert total.failure_samples == ["x", "x", "x", "y", "y"]
    assert total.t_acked == 8.0
    assert len(a.failure_samples) == 3
