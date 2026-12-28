"""Publish-decision behaviour driven by real GrapeRank algo results.

`plan_publish` is the pure decision the publish consumer makes from one algo
result + the previously-published set: what to sign, and what the relay deletes.
These tests feed it algo results (including the algorithm's own
`changedScorePubkeys` delta) and assert the publish/delete sets — across a
steady-state delta and a full-sync reconciliation.
"""

from app.message_queue_tasks.upload_nostr_events import plan_publish, prepare_ta_inputs
from app.models.runMessages import RunAssertions, ScoreCard

CUTOFF = 0.05


def _result(
    scores: dict[str, float],
    changed: list[str] | None = None,
) -> RunAssertions:
    """A GrapeRank result: {observee: influence} plus the algorithm's own delta."""
    cards = {
        pk: ScoreCard(
            observer="obs",
            observee=pk,
            influence=inf,
            hops=1,
            trusted_followers=0,
            trusted_reporters=0,
            trusted_muters=0,
        )
        for pk, inf in scores.items()
    }
    return RunAssertions(
        scorecards=cards,
        observer="obs",
        success=True,
        publishCutoff=0.05,
        changedScorePubkeys=changed or [],
    )


def test_incremental_delta_run_publishes_only_changed_and_deletes_what_fell_off():
    # Run 1 published {a, b, c}. Run 2: c fell below cutoff, d rose above it.
    run2 = _result(
        {"a": 0.90, "b": 0.80, "c": 0.01, "d": 0.70},
        changed=["c", "d"],
    )

    plan = plan_publish(
        run2,
        previously_published=["a", "b", "c"],
        cutoff=CUTOFF,
    )

    # c fell off and is deleted; a/b unchanged, d is new.
    assert plan.deletes == ["c"]
    assert sorted(plan.currently_published) == ["a", "b", "d"]
    # Incremental publishes only the changed-and-still-above-cutoff Observee (d);
    # c is "changed" too but below cutoff, so it is signed by nobody — only deleted.
    published = [
        inp.observee for inp in prepare_ta_inputs(run2, CUTOFF, full_sync=False)
    ]
    assert published == ["d"]


def test_local_diff_catches_a_drop_the_algo_failed_to_report():
    # "c" was above cutoff last run, is below it now, but the algorithm reports
    # no delta for it (still present in scorecards, changed=[]). An algo-delta-only
    # delete set would miss it; the local `fell_off` diff deletes it anyway.
    run = _result({"a": 0.90, "c": 0.01}, changed=[])

    plan = plan_publish(
        run,
        previously_published=["a", "c"],
        cutoff=CUTOFF,
    )

    # fell_off (previously_published - currently_above_cutoff) catches c despite
    # the empty algo delta.
    assert plan.deletes == ["c"]


def test_full_sync_does_not_drive_deletes():
    # full_sync only decides re-assertion; nothing below the cutoff that was
    # never published gets a tombstone.
    scores = {f"hi{i}": 0.50 for i in range(6000)}
    scores.update({f"lo{i}": 0.01 for i in range(4000)})
    run = _result(scores, changed=[])  # a steady-state run: nothing changed

    plan = plan_publish(run, [], CUTOFF)

    assert plan.deletes == []  # nothing was published, so nothing fell off
    # ...while full-sync still re-signs every above-cutoff TA.
    assert len(prepare_ta_inputs(run, CUTOFF, full_sync=True)) == 6000
    assert prepare_ta_inputs(run, CUTOFF, full_sync=False) == []  # nothing to sign


def test_a_dropped_user_missing_from_the_message_is_still_deleted():
    # The worker sends only cards near the cutoff and up, so a user that fell far
    # below it is simply absent.
    plan = plan_publish(_result({"a": 0.90}), ["a", "gone"], CUTOFF)
    assert plan.deletes == ["gone"]
    assert plan.currently_published == ["a"]
