"""Backfill of the user-only report graph, recomputed from relay events.

The pure core: given the relay's kind-1984 (reports) and kind-5 (deletions with a
`k=1984` tag) events, compute the desired `reported_by` state (target -> reporters).
I/O (strfry scan, Neo4j) lives in the thin CLI and is verified per-env, not here.
"""
from __future__ import annotations

from app.services.report_graph_service import build_desired_reported_by


def _report(reporter: str, targets: list[str], eid: str = "id0") -> dict:
    return {
        "id": eid,
        "pubkey": reporter,
        "kind": 1984,
        "tags": [["p", t] for t in targets],
        "content": "",
    }


def _deletion(author: str, report_ids: list[str], k: str | None = "1984") -> dict:
    tags = [["e", rid] for rid in report_ids]
    if k is not None:
        tags.append(["k", k])
    return {"id": "del", "pubkey": author, "kind": 5, "tags": tags, "content": ""}


def test_user_report_contributes_target_to_reporter():
    ev = _report(reporter="r" * 64, targets=["a" * 64])
    assert build_desired_reported_by([ev]) == {"a" * 64: {"r" * 64}}


def test_note_report_contributes_nothing():
    ev = _report(reporter="r" * 64, targets=["a" * 64])
    ev["tags"].insert(0, ["e", "n" * 64])  # now targets a note, not the user
    assert build_desired_reported_by([ev]) == {}


def test_same_author_k1984_deletion_excludes_the_report():
    r = _report(reporter="r" * 64, targets=["a" * 64], eid="rep1")
    d = _deletion(author="r" * 64, report_ids=["rep1"])  # same author, k=1984
    assert build_desired_reported_by([r], [d]) == {}


def test_cross_author_deletion_does_not_exclude_the_report():
    # NIP-09 author-match: a deletion signed by someone else can't drop the report.
    r = _report(reporter="r" * 64, targets=["a" * 64], eid="rep1")
    forged = _deletion(author="x" * 64, report_ids=["rep1"])
    assert build_desired_reported_by([r], [forged]) == {"a" * 64: {"r" * 64}}


def test_kind5_without_k_tag_still_retracts_the_report():
    # `k` is only a SHOULD and 81% of real kind-5 omit it (measured 2026-07-17),
    # while strfry purges on e-tag + author without reading `k` at all. Requiring
    # it here would keep reports the relay has already deleted. We don't need it:
    # unlike the live path, the backfill HAS the reports, so an e-tag matching a
    # report id (+ the author-match below) already proves what was deleted.
    r = _report(reporter="r" * 64, targets=["a" * 64], eid="rep1")
    d = _deletion(author="r" * 64, report_ids=["rep1"], k=None)
    assert build_desired_reported_by([r], [d]) == {}


def test_deletion_of_a_note_and_a_report_still_retracts_the_report():
    # A kind-5 may sweep several kinds at once and tag only one of them. We
    # don't care what else it deletes — the report id it references is ours.
    r = _report(reporter="r" * 64, targets=["a" * 64], eid="rep1")
    d = _deletion(author="r" * 64, report_ids=["note9", "rep1"], k="1")
    assert build_desired_reported_by([r], [d]) == {}


def test_deletion_referencing_only_unrelated_events_changes_nothing():
    # The id match is what validates: an `e` that isn't one of our report ids
    # must not touch any report, whatever `k` claims. This is also what bounds
    # the deleters map to |reports| when the relay is full of note deletions.
    r = _report(reporter="r" * 64, targets=["a" * 64], eid="rep1")
    d = _deletion(author="r" * 64, report_ids=["some-note"], k="1984")
    assert build_desired_reported_by([r], [d]) == {"a" * 64: {"r" * 64}}


def test_deleting_one_of_two_reports_keeps_the_surviving_edge():
    # Same reporter->target via two events; deleting one leaves the member.
    r1 = _report(reporter="r" * 64, targets=["a" * 64], eid="rep1")
    r2 = _report(reporter="r" * 64, targets=["a" * 64], eid="rep2")
    d = _deletion(author="r" * 64, report_ids=["rep1"])
    assert build_desired_reported_by([r1, r2], [d]) == {"a" * 64: {"r" * 64}}
