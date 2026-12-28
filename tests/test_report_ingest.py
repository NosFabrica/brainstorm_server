"""kind-1984 report ingestion: only user-level reports affect the graph.

Per NIP-56 a report against a note/media carries an `e` tag; a report against a
user is `p`-only. Only `e`-free reports produce REPORTS edges.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from app.message_queue_tasks import process_strfry_event as mod
from app.message_queue_tasks.process_strfry_event import (
    extract_report_targets,
    process_event_kind_1984,
)


def _event(tags: list, pubkey: str = "c" * 64) -> dict:
    return {"pubkey": pubkey, "tags": tags, "content": ""}


def _mock_session() -> MagicMock:
    session = MagicMock()
    result = MagicMock()
    result.single = AsyncMock(return_value={"mismatched": []})
    session.run = AsyncMock(return_value=result)

    async def execute_write(work, *args, **kwargs):  # the session doubles as the transaction
        return await work(session, *args, **kwargs)

    session.execute_write = AsyncMock(side_effect=execute_write)
    return session


def test_note_report_yields_no_targets():
    # e+p = reporting a specific note; must not count against the author.
    ev = _event([["e", "n" * 64, "spam"], ["p", "a" * 64]])
    assert extract_report_targets(ev) == []


def test_user_report_yields_the_reported_pubkey():
    # p-only = reporting the user themselves.
    ev = _event([["p", "a" * 64, "nudity"]])
    assert extract_report_targets(ev) == ["a" * 64]


def test_multi_target_user_report_yields_all_pubkeys():
    ev = _event([["p", "a" * 64], ["p", "b" * 64]])
    assert extract_report_targets(ev) == ["a" * 64, "b" * 64]


def test_note_only_report_yields_no_targets():
    # e with no p (malformed/note-only) still targets content, not a user.
    ev = _event([["e", "n" * 64, "illegal"]])
    assert extract_report_targets(ev) == []


def test_media_report_yields_no_targets():
    # NIP-56 media report: x (blob hash) + its required e tag -> content, not user.
    ev = _event([["x", "h" * 64, "malware"], ["e", "n" * 64], ["p", "a" * 64]])
    assert extract_report_targets(ev) == []


# --- handler level: note reports do not touch Neo4j -----------------------------


def test_note_report_handler_writes_nothing():
    session = _mock_session()

    ev = _event([["e", "n" * 64, "spam"], ["p", "a" * 64]])
    asyncio.run(process_event_kind_1984(session, ev))

    session.run.assert_not_called()


def test_user_report_handler_writes_the_edge(user_ids):
    session = _mock_session()

    ev = _event([["p", "a" * 64, "nudity"]])
    asyncio.run(process_event_kind_1984(session, ev))

    session.run.assert_awaited_once()
    assert "REPORTS" in session.run.await_args.args[0]
    assert session.run.await_args.kwargs["targets"] == [
        {"pubkey": "a" * 64, "user_id": user_ids["a" * 64]}
    ]


def test_a_report_joins_the_held_edges_and_drops_the_held_answers(user_ids, monkeypatch):
    held = mod.graph_members.ReportEdges()
    forgotten: list = []
    monkeypatch.setattr(mod.graph_members, "report_edges", held)
    monkeypatch.setattr(mod, "forget_subjects", lambda pks: forgotten.extend(pks))

    ev = _event([["p", "a" * 64, "nudity"]])
    for _ in range(2):  # delivered twice, it is one edge
        asyncio.run(process_event_kind_1984(_mock_session(), ev))

    assert {k: list(v) for k, v in held._by_subject.items()} == {
        user_ids["a" * 64]: [user_ids["c" * 64]]
    }
    assert set(forgotten) == {"a" * 64, "c" * 64}
