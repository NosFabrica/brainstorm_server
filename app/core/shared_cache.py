"""A small in-process cache whose callers share one load per key.

A profile page asks for the same slow read several times at once, and many
visitors ask for the same profile. One load answers all of them, and its answer
is kept for a short while.
"""

import asyncio
import contextvars
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from typing import Any, NamedTuple

from app.core.loggr import loggr

logger = loggr.get_logger(__name__)


class _Entry(NamedTuple):
    value: Any
    loaded_at: float
    weight: int


class SharedCache:
    """Keys are tuples whose first item is the group `forget` drops by.

    An entry is served for `max_age` seconds from when its load began. With
    `refresh_after`, one older than that is still served, and a background load
    replaces it. At most `max_weight` is held, the least recently used going
    first; a value heavier than that is shared but not kept. Entries too old to
    be served go when another is kept.

    A load runs in a task of its own, in an empty context: a caller that gives
    up doesn't fail the others, and one caller's Neo4j timeout isn't theirs. So
    a load must bring its own limits and open its own sessions.
    """

    def __init__(
        self,
        *,
        max_age: float,
        max_weight: int,
        refresh_after: float | None = None,
        weigh: Callable[[Any], int] = lambda value: 1,
    ):
        self._max_age = max_age
        self._max_weight = max_weight
        self._refresh_after = refresh_after
        self._weigh = weigh
        self._entries: OrderedDict[tuple[Hashable, ...], _Entry] = OrderedDict()
        # The held keys by group, so that `forget` needn't look at the others.
        self._groups: dict[Hashable, set[tuple[Hashable, ...]]] = {}
        self._weight = 0
        self._loads: dict[tuple[Hashable, ...], asyncio.Task] = {}

    async def get(
        self,
        key: tuple[Hashable, ...],
        load: Callable[[], Awaitable[Any]],
        fits: Callable[[Any], bool] = lambda value: True,
    ) -> Any:
        """The held value if it is young enough and `fits` still says yes, else
        `load`'s. A load already running is joined whatever `fits` says."""
        entry = self._entries.get(key)
        if entry is not None:
            age = time.monotonic() - entry.loaded_at
            if age < self._max_age and fits(entry.value):
                self._entries.move_to_end(key)
                if self._refresh_after is not None and age >= self._refresh_after:
                    self._load(key, load)
                return entry.value
            self._drop(key)
        # Shielded: the load is not this caller's to cancel.
        return await asyncio.shield(self._load(key, load))

    def forget(self, group: Hashable) -> None:
        """Drop the group's entries, and don't keep what is being loaded for it:
        that read may have begun before the change."""
        for key in list(self._groups.get(group, ())):
            self._drop(key)
        for key in [k for k in self._loads if k[0] == group]:
            del self._loads[key]

    def clear(self) -> None:
        self._entries.clear()
        self._groups.clear()
        self._loads.clear()
        self._weight = 0

    def _load(
        self, key: tuple[Hashable, ...], load: Callable[[], Awaitable[Any]]
    ) -> asyncio.Task:
        running = self._loads.get(key)
        if running is not None and running.get_loop() is asyncio.get_running_loop():
            return running
        task = asyncio.create_task(self._run(key, load), context=contextvars.Context())
        self._loads[key] = task
        task.add_done_callback(lambda done: self._finished(key, done))
        return task

    async def _run(
        self, key: tuple[Hashable, ...], load: Callable[[], Awaitable[Any]]
    ) -> Any:
        started = time.monotonic()
        value = await load()
        if self._loads.get(key) is asyncio.current_task():
            self._keep(key, _Entry(value, started, self._weigh(value)))
        return value

    def _finished(self, key: tuple[Hashable, ...], task: asyncio.Task) -> None:
        if self._loads.get(key) is task:
            del self._loads[key]
        # Read here so a background refresh nobody awaits doesn't end unseen.
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning(f"shared read of {key[1:]} failed: {error!r}")

    def _keep(self, key: tuple[Hashable, ...], entry: _Entry) -> None:
        self._drop(key)
        if entry.weight > self._max_weight:
            return
        self._entries[key] = entry
        self._groups.setdefault(key[0], set()).add(key)
        self._weight += entry.weight
        # The front is the one unused for longest: every entry gets there once it
        # is no longer served, so what nobody asks for again doesn't pile up.
        while self._weight > self._max_weight or self._front_is_expired():
            self._drop(next(iter(self._entries)))

    def _front_is_expired(self) -> bool:
        front = next(iter(self._entries.values()), None)
        return front is not None and time.monotonic() - front.loaded_at >= self._max_age

    def _drop(self, key: tuple[Hashable, ...]) -> None:
        entry = self._entries.pop(key, None)
        if entry is None:
            return
        self._weight -= entry.weight
        group = self._groups[key[0]]
        group.discard(key)
        if not group:
            del self._groups[key[0]]
