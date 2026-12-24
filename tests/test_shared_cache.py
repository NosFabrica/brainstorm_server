"""One load per key for callers that ask together, and what is kept of it."""

import asyncio
from collections import OrderedDict

import pytest

from app.core import shared_cache
from app.core.shared_cache import SharedCache
from app.neo4j_db.query_timeout import neo4j_query_timeout, timed


class _Clock:
    now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(shared_cache, "time", fake)
    return fake


class _Source:
    """A slow read that counts its runs and answers with the count."""

    def __init__(self) -> None:
        self.runs = 0
        self.release = asyncio.Event()
        self.release.set()

    async def __call__(self) -> int:
        self.runs += 1
        run = self.runs
        await self.release.wait()
        return run


def _cache(**kwargs) -> SharedCache:
    return SharedCache(**{"max_age": 60, "max_weight": 100, **kwargs})


def test_callers_that_ask_together_share_one_load():
    async def body():
        cache, source = _cache(), _Source()
        assert (
            await asyncio.gather(*(cache.get(("a",), source) for _ in range(5)))
            == [1] * 5
        )
        assert await cache.get(("a",), source) == 1
        assert await cache.get(("b",), source) == 2

    asyncio.run(body())


def test_a_caller_that_gives_up_does_not_fail_the_others():
    async def body():
        cache, source = _cache(), _Source()
        source.release.clear()
        first = asyncio.create_task(cache.get(("a",), source))
        second = asyncio.create_task(cache.get(("a",), source))
        await asyncio.sleep(0)
        first.cancel()
        source.release.set()
        assert await second == 1
        assert first.cancelled() and source.runs == 1

    asyncio.run(body())


def test_an_old_entry_is_loaded_again(clock):
    async def body():
        cache, source = _cache(), _Source()
        await cache.get(("a",), source)
        clock.now += 59
        assert await cache.get(("a",), source) == 1
        clock.now += 1
        assert await cache.get(("a",), source) == 2

    asyncio.run(body())


def test_past_refresh_after_the_held_value_is_served_and_replaced(clock):
    async def body():
        cache, source = _cache(refresh_after=30), _Source()
        await cache.get(("a",), source)
        clock.now += 30
        source.release.clear()
        # Served without waiting for the refresh, which many callers share.
        assert [await cache.get(("a",), source) for _ in range(3)] == [1, 1, 1]
        source.release.set()
        await asyncio.sleep(0.01)
        assert source.runs == 2
        assert await cache.get(("a",), source) == 2

    asyncio.run(body())


def test_a_failed_refresh_keeps_the_held_value_and_a_failed_load_raises(clock):
    async def body():
        cache = _cache(refresh_after=30)

        async def broken():
            raise RuntimeError("no graph")

        await cache.get(("a",), _Source())
        clock.now += 30
        assert await cache.get(("a",), broken) == 1
        await asyncio.sleep(0.01)
        assert await cache.get(("a",), broken) == 1
        clock.now += 30
        with pytest.raises(RuntimeError):
            await cache.get(("a",), broken)
        # Not remembered: the next caller tries again.
        assert await cache.get(("a",), _Source()) == 1

    asyncio.run(body())


def test_forget_drops_the_group_and_does_not_keep_a_load_begun_before_it():
    async def body():
        cache, source = _cache(), _Source()
        await cache.get(("a", 1), source)
        await cache.get(("b", 1), source)
        source.release.clear()
        early = asyncio.create_task(cache.get(("a", 2), source))
        await asyncio.sleep(0)
        cache.forget("a")
        late = asyncio.create_task(cache.get(("a", 2), source))
        await asyncio.sleep(0)
        source.release.set()
        assert (await early, await late) == (3, 4)
        assert await cache.get(("a", 2), source) == 4
        assert await cache.get(("a", 1), source) == 5
        assert await cache.get(("b", 1), source) == 2

    asyncio.run(body())


def test_the_least_recently_used_goes_first_and_the_oversized_is_not_kept():
    async def body():
        cache = SharedCache(max_age=60, max_weight=10, weigh=len)

        def load(text: str):
            async def _load():
                loads.append(text)
                return text

            return _load

        loads: list[str] = []
        await cache.get(("a",), load("aaaa"))
        await cache.get(("b",), load("bbbb"))
        await cache.get(("a",), load("aaaa"))
        await cache.get(("c",), load("cccc"))  # b goes
        await cache.get(("a",), load("aaaa"))
        assert loads == ["aaaa", "bbbb", "cccc"]
        await cache.get(("b",), load("bbbb"))
        assert loads[-1] == "bbbb"
        assert await cache.get(("big",), load("x" * 11)) == "x" * 11
        assert await cache.get(("big",), load("x" * 11)) == "x" * 11
        assert loads[-2:] == ["x" * 11] * 2

    asyncio.run(body())


def test_a_load_does_not_run_under_its_callers_neo4j_timeout():
    async def body():
        async def read():
            return timed("RETURN 1")

        with neo4j_query_timeout(1.0):
            assert await _cache().get(("a",), read) == "RETURN 1"

    asyncio.run(body())


def test_a_held_value_that_no_longer_fits_is_replaced_not_kept_beside():
    async def body():
        cache, source = _cache(), _Source()
        assert await cache.get(("a",), source) == 1
        assert await cache.get(("a",), source, fits=lambda run: run == 1) == 1
        assert await cache.get(("a",), source, fits=lambda run: run == 2) == 2
        assert await cache.get(("a",), source, fits=lambda run: run == 1) == 3

    asyncio.run(body())


def test_forgetting_a_group_looks_at_no_other():
    """It runs for every list ingested: with every profile anyone opened held, it
    once stopped the server for a tenth of a second each time."""

    class _Entries(OrderedDict):
        def __iter__(self):
            raise AssertionError("forget walked every entry")

    async def body():
        cache, source = _cache(), _Source()
        for key in (("a", 1), ("a", 2), ("b", 1)):
            await cache.get(key, source)
        cache._entries = _Entries(cache._entries.items())
        cache.forget("a")
        cache.forget("never held")
        assert list(cache._entries.keys()) == [("b", 1)]
        assert cache._groups == {"b": {("b", 1)}}

    asyncio.run(body())


def test_entries_nobody_asks_for_again_go_once_they_are_too_old(clock):
    async def body():
        cache, source = _cache(), _Source()
        await cache.get(("a",), source)
        clock.now += 30
        await cache.get(("b",), source)
        clock.now += 30
        await cache.get(("c",), source)
        assert list(cache._entries) == [("b",), ("c",)]
        assert (cache._weight, set(cache._groups)) == (2, {"b", "c"})

    asyncio.run(body())
