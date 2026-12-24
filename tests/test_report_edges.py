"""The held REPORTS edges: who waits for a load, and what a load may not undo."""

import asyncio

import pytest

from app.repos import graph_members
from app.repos.graph_members import ReportEdges

A, B = 1, 2  # subjects
X, Y, Z = 11, 12, 13  # reporters


class _Clock:
    now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(graph_members, "time", fake)
    return fake


class _Graph:
    """The REPORTS edges, read as they are when a load begins and answered once
    `release` is set."""

    def __init__(self, monkeypatch) -> None:
        self.edges = {(X, A), (Y, A), (X, B)}
        self.loads = 0
        self.release = asyncio.Event()
        self.release.set()
        self.failing = False
        monkeypatch.setattr(graph_members, "_load_report_edges", self.load)

    async def load(self):
        self.loads += 1
        seen = sorted(self.edges)
        await self.release.wait()
        if self.failing:
            raise RuntimeError("Neo4j went away")
        return [subject for _, subject in seen], [reporter for reporter, _ in seen]


def _held(edges: ReportEdges) -> dict:
    return {s: sorted(uids) for s, uids in edges._by_subject.items() if uids}


async def _settle(edges: ReportEdges) -> None:
    await asyncio.wait([edges._loading])


async def _at_once(awaitable):
    """The answer, from a caller that must not wait for the load."""
    return await asyncio.wait_for(awaitable, 0.2)


def test_a_report_written_elsewhere_makes_nobody_wait(monkeypatch, clock):
    async def body():
        graph, edges = _Graph(monkeypatch), ReportEdges()
        await edges.current(3)
        clock.now += 4
        assert _held(edges) == {A: [X, Y], B: [X]}
        graph.release.clear()
        graph.edges.add((Z, B))
        for _ in range(3):
            held = await _at_once(edges.current(4))
        assert sorted(held[B]) == [X]
        await asyncio.sleep(0)
        assert graph.loads == 2  # begun by the first of them
        graph.release.set()
        await _settle(edges)
        assert sorted((await edges.current(4))[B]) == [X, Z]

    asyncio.run(body())


def test_loads_behind_the_reader_keep_their_distance(monkeypatch, clock):
    """Reports that keep coming mean a load every few seconds, not one after the
    other."""

    async def body():
        graph, edges = _Graph(monkeypatch), ReportEdges()
        await edges.current(3)
        for n in range(20):
            clock.now += 0.5
            graph.edges.add((100 + n, B))
            await _at_once(edges.current(len(graph.edges)))
            if not edges._loading.done():
                await _settle(edges)
        assert graph.loads == 1 + 10 // graph_members.REPORTS_REFRESH_GAP_SECONDS

    asyncio.run(body())


def test_past_the_lag_the_reader_waits_for_the_edges_as_they_are(monkeypatch, clock):
    async def body():
        graph, edges = _Graph(monkeypatch), ReportEdges()
        await edges.current(3)
        clock.now += 600  # nobody read; the write may be as old as that
        graph.edges.add((Z, B))
        assert sorted((await edges.current(4))[B]) == [X, Z]
        graph.edges.remove((Z, B))
        # A caller that takes no lag waits however lately the counts matched.
        assert sorted((await edges.current(3, max_lag=0))[B]) == [X]

    asyncio.run(body())


def test_a_load_begun_before_a_write_here_does_not_undo_it(monkeypatch, clock):
    async def body():
        graph, edges = _Graph(monkeypatch), ReportEdges()
        await edges.current(3)
        clock.now += 61
        graph.release.clear()
        await edges.current(3)
        await asyncio.sleep(0)
        assert graph.loads == 2  # running, with both edges below still as they were
        edges.remove(Y, [A])
        edges.add(Z, [B])
        assert _held(edges) == {A: [X], B: [X, Z]}
        graph.release.set()
        await _settle(edges)
        assert _held(edges) == {A: [X], B: [X, Z]}
        assert edges.matching(3) is not None

    asyncio.run(body())


def test_a_reader_waiting_for_the_first_load_does_not_get_a_removed_edge(
    monkeypatch, clock
):
    async def body():
        graph, edges = _Graph(monkeypatch), ReportEdges()
        graph.release.clear()
        waiting = asyncio.create_task(edges.current(3))
        while not graph.loads:
            await asyncio.sleep(0)
        edges.remove(Y, [A])
        graph.release.set()
        assert sorted((await waiting)[A]) == [X]

    asyncio.run(body())


def test_a_reader_keeps_what_it_was_given():
    """It may be in a thread, or between two reads of its own."""
    edges = ReportEdges()
    edges.add(X, [A])
    given = edges._by_subject[A]
    edges.add(Y, [A])
    edges.remove(X, [A])
    assert list(given) == [X]
    assert _held(edges) == {A: [Y]}
    edges.remove(X, [A, B])  # already gone, or never there
    assert (edges._edges, _held(edges)) == (1, {A: [Y]})


def test_a_failed_load_behind_the_reader_is_not_the_readers(monkeypatch, clock):
    async def body():
        graph, edges = _Graph(monkeypatch), ReportEdges()
        await edges.current(3)
        graph.failing = True
        clock.now += 4
        assert await edges.current(4)
        await _settle(edges)
        assert await edges.current(4)
        clock.now += 60
        with pytest.raises(RuntimeError):
            await edges.current(4)

    asyncio.run(body())


def test_small_sections_do_without_the_held_edges(monkeypatch, clock):
    """Exact when the counts match; else read from the graph, never waited for."""

    async def body():
        graph, edges = _Graph(monkeypatch), ReportEdges()
        monkeypatch.setattr(graph_members, "report_edges", edges)
        asked: list = []

        async def direct(pubkey, names):
            asked.append((pubkey, names))
            return {}

        monkeypatch.setattr(graph_members, "_reports_on_members", direct)

        async def among(followers: int, reports: int):
            degrees = graph_members.Degrees(
                {"followed_by": followers, "muting": 0}, reports
            )
            return await graph_members.reporters_among("pk", degrees)

        assert await among(5, 3) == {}
        assert (graph.loads, asked) == (0, [("pk", ["followed_by"])])
        assert await among(graph_members.DIRECT_MAX_MEMBERS + 1, 3)
        assert graph.loads == 1
        assert await among(5, 3) is edges._by_subject
        assert await among(5, 4) == {}
        assert (graph.loads, len(asked)) == (1, 2)

    asyncio.run(body())
