"""Who the graph puts in each of a user's sections, and who reports whom.

Both are the slow part of a profile read and the same for every Observer, so a
process holds them for a short while: the ids of a section, and every REPORTS
edge. Neither carries a score or a verdict.

This process is not the graph's only writer (graph-streamer writes the same
edges), so a held answer is checked against the graph on every request instead of
trusted: `read_degrees` reads how many edges each section, and REPORTS as a
whole, has now. All are stored counts, so the check costs the same for a hub.
A count that moved is a new read. What a count can't show, one edge gone and
another come, is bounded by the ages below, and dropped at once when it is this
process that wrote it (`forget_author`, `report_edges`).
"""

import asyncio
import time
from array import array
from collections.abc import Iterable
from typing import NamedTuple

from neo4j import AsyncSession as AsyncNeoSession

from app.core.loggr import loggr
from app.core.shared_cache import SharedCache
from app.neo4j_db.driver import driver as neo4j_driver
from app.neo4j_db.query_timeout import neo4j_query_timeout, timed

logger = loggr.get_logger(__name__)

# (name, relationship, direction seen from the user), in `/stats`' order.
SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("followed_by", "FOLLOWS", "in"),
    ("following", "FOLLOWS", "out"),
    ("muted_by", "MUTES", "in"),
    ("muting", "MUTES", "out"),
    ("reported_by", "REPORTS", "in"),
    ("reporting", "REPORTS", "out"),
)
SECTION_NAMES = tuple(name for name, _, _ in SECTIONS)
_SECTION_OF = {(rel, direction): name for name, rel, direction in SECTIONS}
_EDGE = {
    name: f"(user)<-[:{rel}]-(other)" if way == "in" else f"(user)-[:{rel}]->(other)"
    for name, rel, way in SECTIONS
}

# How long a read shared by several callers may run in Neo4j.
SHARED_READ_TIMEOUT_SECONDS = 60.0


def section_name(rel_type: str, direction: str) -> str:
    return _SECTION_OF[rel_type, direction]


class Degrees(NamedTuple):
    """How many edges the graph holds now: per section asked for, and REPORTS
    in all."""

    sections: dict[str, int]
    reports: int


async def read_degrees(
    session: AsyncNeoSession, pubkey: str, sections: Iterable[str]
) -> Degrees | None:
    """None when the user has no node."""
    names = list(sections)
    # No label on the far end: with one, a hub's edges are read to be counted.
    counts = "".join(
        f", COUNT {{ {_EDGE[name].replace('other', '')} }} AS {name}" for name in names
    )
    result = await session.run(
        timed(f"""
        MATCH (user:NostrUser {{pubkey: $pubkey}})
        CALL () {{ MATCH ()-[r:REPORTS]->() RETURN count(r) AS reports }}
        RETURN reports{counts}
        """),
        pubkey=pubkey,
    )
    record = await result.single()
    if record is None:
        return None
    return Degrees({name: record[name] for name in names}, record["reports"])


# ----------------- sections -----------------


class Section(NamedTuple):
    """A section's members: User ids, and the pubkeys of nodes without one.
    `degree` is the graph's count of its edges when it was read."""

    ids: array
    no_id: tuple[str, ...]
    degree: int


NOBODY = Section(array("i"), (), 0)

SECTION_MAX_AGE_SECONDS = 45.0
# Ids held in all, at four bytes each.
SECTION_MAX_IDS = 5_000_000

_sections = SharedCache(
    max_age=SECTION_MAX_AGE_SECONDS,
    max_weight=SECTION_MAX_IDS,
    weigh=lambda section: len(section.ids) + len(section.no_id) + 1,
)


async def read_sections(pubkey: str, degrees: dict[str, int]) -> list[Section]:
    """The members of each section in `degrees`, in its order."""
    return list(
        await asyncio.gather(
            *(_section(pubkey, name, degree) for name, degree in degrees.items())
        )
    )


async def _section(pubkey: str, name: str, degree: int) -> Section:
    if not degree:
        return NOBODY
    return await _sections.get(
        (pubkey, name),
        lambda: _load_section(pubkey, name, degree),
        fits=lambda section: section.degree == degree,
    )


async def _load_section(pubkey: str, name: str, degree: int) -> Section:
    match = f"MATCH (user:NostrUser {{pubkey: $pubkey}}) MATCH {_EDGE[name]}"
    with neo4j_query_timeout(SHARED_READ_TIMEOUT_SECONDS):
        async with neo4j_driver.session() as session:
            result = await session.run(
                timed(f"{match} RETURN collect(other.user_id) AS members"),
                pubkey=pubkey,
            )
            record = await result.single(strict=True)
            ids = array("i", record["members"])
            no_id: list[str] = []
            # collect() drops nulls: fewer ids than edges is a node without one.
            if len(ids) < degree:
                result = await session.run(
                    timed(
                        f"{match} WHERE other.user_id IS NULL"
                        " RETURN collect(other.pubkey) AS members"
                    ),
                    pubkey=pubkey,
                )
                no_id = (await result.single(strict=True))["members"]
    return Section(ids, tuple(no_id), degree)


def forget_author(pubkey: str) -> None:
    """This user's own list was replaced: the same number of other people would
    pass the degree check."""
    _sections.forget(pubkey)


# ----------------- reports -----------------

# A subject: its User id, or its pubkey for a node that has none.
Subject = int | str

REPORTS_MAX_AGE_SECONDS = 60.0


class ReportEdges:
    """Every REPORTS edge, as subject -> its reporters' User ids. A reporter
    without an id has no score, so it is counted and not listed."""

    def __init__(self) -> None:
        self._by_subject: dict[Subject, array] = {}
        self._edges = 0
        self._loaded_at: float | None = None
        self._stale = False
        self._loading: asyncio.Task | None = None

    async def current(self, edges: int) -> dict[Subject, array]:
        """The edges, given that the graph holds `edges` now. Read-only."""
        if self._loaded_at is None or self._stale or edges != self._edges:
            # Shielded: the load is shared, not this caller's to cancel.
            await asyncio.shield(self._start())
        elif time.monotonic() - self._loaded_at >= REPORTS_MAX_AGE_SECONDS:
            self._start()
        return self._by_subject

    def add(self, reporter: int, subjects: Iterable[int]) -> None:
        """This process wrote these edges."""
        for subject in subjects:
            held = self._by_subject.get(subject)
            if held is not None and reporter in held:
                continue
            if held is None:
                held = self._by_subject[subject] = array("i")
            held.append(reporter)
            self._edges += 1

    def changed(self) -> None:
        """Edges went: the next read loads them again."""
        self._stale = True

    def clear(self) -> None:
        self.__init__()  # type: ignore[misc]

    def _start(self) -> asyncio.Task:
        task = self._loading
        if (
            task is None
            or task.done()
            or task.get_loop() is not asyncio.get_running_loop()
        ):
            task = self._loading = asyncio.create_task(self._load())
            task.add_done_callback(_log_failure)
        return task

    async def _load(self) -> None:
        started = time.monotonic()
        self._stale = False
        try:
            subjects, reporters = await _load_report_edges()
            # Off the loop: tens of milliseconds at a few hundred thousand edges.
            by_subject = await asyncio.to_thread(_by_subject, subjects, reporters)
        except BaseException:
            self._stale = True
            raise
        # An edge `add`ed meanwhile may be missing: the counts then differ, and
        # the next read loads again.
        self._by_subject, self._edges = by_subject, len(subjects)
        self._loaded_at = started


def _log_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.warning(f"loading the report edges failed: {error!r}")


async def _load_report_edges() -> tuple[list[Subject], list[int]]:
    """Two lists, a subject and a reporter per edge."""
    with neo4j_query_timeout(SHARED_READ_TIMEOUT_SECONDS):
        async with neo4j_driver.session() as session:
            result = await session.run(timed("""
                MATCH (reporter)-[:REPORTS]->(subject)
                RETURN collect(coalesce(subject.user_id, subject.pubkey)) AS subjects,
                    collect(coalesce(reporter.user_id, -1)) AS reporters
                """))
            record = await result.single(strict=True)
    return record["subjects"], record["reporters"]


def _by_subject(subjects: list[Subject], reporters: list[int]) -> dict[Subject, array]:
    out: dict[Subject, array] = {}
    for subject, reporter in zip(subjects, reporters):
        held = out.setdefault(subject, array("i"))
        if reporter != -1:
            held.append(reporter)
    return out


report_edges = ReportEdges()


def clear() -> None:
    """Forget everything, for tests: each has its own graph."""
    _sections.clear()
    report_edges.clear()
