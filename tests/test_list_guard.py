"""A list replaces its author's edges only if newer than the one recorded (graph-streamer's rule)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.message_queue_tasks import process_strfry_event as mod

AUTHOR = "a" * 64
T1, T2 = "b" * 64, "c" * 64
ID_LOW, ID_HIGH = "1" * 64, "9" * 64


class _Graph(MagicMock):
    """Session and transaction in one; `heads` are what successive head reads return."""

    def __init__(self, *heads, **kw):
        super().__init__(**kw)
        self.heads = list(heads) or [(None, None)]
        self.writes: list = []
        self.reads: list = []

        async def run(cypher, **params):
            result = MagicMock()
            if "OPTIONAL MATCH" in cypher:
                self.reads.append(cypher)
                head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
                result.single = AsyncMock(return_value={"id": head[0], "at": head[1]})
            else:
                self.writes.append((cypher, params))
                result.single = AsyncMock(return_value={"mismatched": []})
            return result

        async def execute_write(work, *a, **k):
            return await work(self, *a, **k)

        self.run = AsyncMock(side_effect=run)
        self.execute_write = AsyncMock(side_effect=execute_write)


@pytest.fixture
def ids(monkeypatch):
    calls: list = []

    async def ids_for(pubkeys, create=True):
        calls.append(list(pubkeys))
        return {pk: 100 + i for i, pk in enumerate(pubkeys)}

    monkeypatch.setattr(mod, "ids_for", ids_for)
    return calls


def _kind3(created_at: int, event_id: str = ID_LOW, *follows: str) -> dict:
    return {
        "id": event_id,
        "created_at": created_at,
        "pubkey": AUTHOR,
        "kind": 3,
        "tags": [["p", f] for f in (follows or (T1,))],
    }


@pytest.mark.parametrize(
    "event, head, newer",
    [
        ((ID_LOW, 10), (None, None), True),
        ((ID_LOW, 11), (ID_LOW, 10), True),
        ((ID_LOW, 9), (ID_HIGH, 10), False),
        ((ID_LOW, 10), (ID_HIGH, 10), True),  # same second: the lower id wins
        ((ID_HIGH, 10), (ID_LOW, 10), False),
        ((ID_LOW, 10), (ID_LOW, 10), False),  # the same event
    ],
)
def test_newer_is_nip01_with_the_lower_id_on_a_tie(event, head, newer):
    assert mod.is_newer(*event, *head) is newer


def test_a_newer_list_replaces_the_edges_and_records_its_event(ids):
    graph = _Graph((ID_HIGH, 10))
    assert asyncio.run(mod.process_event_kind_3(graph, _kind3(11, ID_LOW, T1, T2)))

    merge, drop, record = graph.writes
    assert [r["pubkey"] for r in merge[1]["targets"]] == [T1, T2]
    assert "DELETE r" in drop[0] and drop[1]["targets"] == [T1, T2]
    assert "follows_event" in record[0] and "follows_at" in record[0]
    assert record[1]["event_id"] == ID_LOW and record[1]["created_at"] == 11


@pytest.mark.parametrize("created_at, event_id", [(9, ID_LOW), (10, ID_HIGH)])
def test_an_older_or_the_same_list_writes_nothing_and_asks_no_ids(ids, created_at, event_id):
    graph = _Graph((ID_HIGH, 10))
    assert not asyncio.run(mod.process_event_kind_3(graph, _kind3(created_at, event_id)))
    assert graph.writes == [] and ids == []


def test_a_list_overtaken_before_its_transaction_writes_nothing(ids):
    graph = _Graph((None, None), (ID_LOW, 50))
    assert not asyncio.run(mod.process_event_kind_3(graph, _kind3(11)))
    assert graph.writes == []


def test_a_list_applied_once_is_skipped_when_the_same_event_arrives_again(ids):
    graph = _Graph((None, None), (None, None), (None, None), (ID_HIGH, 11))
    assert asyncio.run(mod.process_event_kind_3(graph, _kind3(11, ID_HIGH)))
    writes = len(graph.writes)
    assert not asyncio.run(mod.process_event_kind_3(graph, _kind3(11, ID_HIGH)))
    assert len(graph.writes) == writes


def test_an_empty_newer_list_removes_the_edges_and_records_its_event(ids):
    event = {**_kind3(11), "tags": []}
    graph = _Graph((ID_HIGH, 10))
    assert asyncio.run(mod.process_event_kind_3(graph, event))

    drop, record = graph.writes
    assert "DELETE r" in drop[0] and drop[1]["targets"] == []
    assert record[1]["event_id"] == ID_LOW
    assert ids == []  # no node is created for a list that names nobody


@pytest.mark.parametrize(
    "handler, kind, prop",
    [
        (mod.process_event_kind_10000, 10000, "mutes"),
        (mod.process_event_kind_10040, 10040, "designations"),
    ],
)
def test_mutes_and_designations_follow_the_same_rule(ids, handler, kind, prop):
    tags = [["p", T1]] if kind == 10000 else [["30382:rank", T1]]
    event = {"id": ID_LOW, "created_at": 9, "pubkey": AUTHOR, "kind": kind, "tags": tags}

    stale = _Graph((ID_HIGH, 10))
    assert not asyncio.run(handler(stale, event))
    assert stale.writes == []

    fresh = _Graph((ID_HIGH, 8))
    assert asyncio.run(handler(fresh, event))
    assert f"{prop}_event" in fresh.writes[-1][0]


def test_the_check_in_the_transaction_locks_the_author_and_the_first_does_not(ids):
    graph = _Graph((ID_HIGH, 10))
    assert asyncio.run(mod.process_event_kind_3(graph, _kind3(11)))

    first, in_tx = graph.reads
    assert "_lock" not in first
    assert "SET pub._lock" in in_tx


def test_a_newer_list_landing_while_this_one_creates_the_author_rolls_it_back(ids):
    graph = _Graph((None, None), (None, None), (ID_HIGH, 50))
    assert not asyncio.run(mod.process_event_kind_3(graph, _kind3(11)))

    assert not any("follows_event" in cypher for cypher, _ in graph.writes)
    assert "SET pub._lock" in graph.reads[-1]


def test_only_an_applied_list_forgets_its_authors_held_sections(ids, monkeypatch):
    told: list = []
    monkeypatch.setattr(mod.graph_members, "forget_author", told.append)
    monkeypatch.setattr(mod, "forget_subjects", told.extend)
    graph = _Graph((ID_HIGH, 10))
    asyncio.run(mod.process_event_kind_3(graph, _kind3(9)))
    assert told == []
    asyncio.run(mod.process_event_kind_3(graph, _kind3(11)))
    assert told == [AUTHOR, AUTHOR]


def test_a_list_another_process_wrote_first_is_forgotten_here_too(ids, monkeypatch):
    told: list = []
    monkeypatch.setattr(mod.graph_members, "forget_author", told.append)
    monkeypatch.setattr(mod, "forget_subjects", told.extend)
    graph = _Graph((ID_LOW, 11))
    assert not asyncio.run(mod.process_event_kind_3(graph, _kind3(11, ID_LOW)))
    assert told == [AUTHOR, AUTHOR] and graph.writes == []
