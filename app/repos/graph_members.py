"""Who the graph puts in each of a user's sections, and who reports whom.

Both are the slow part of a profile read and the same for every Observer, so a
process holds them for a short while: the ids of a section, and every REPORTS
edge. Neither carries a score or a verdict.

This process is not the graph's only writer (graph-streamer writes the same
edges), so a held answer is checked against the graph on every request instead of
trusted: `read_degrees` reads how many edges each section, and REPORTS as a
whole, has now. All are stored counts, so the check costs the same for a hub.
What a count can't show, one edge gone and another come, waits for the ages
below. What this process writes shows at once (`forget_author`,
`report_edges.add` / `.remove`).

A section whose count moved is read again. Reading every report again takes too
long for that, so a report someone else wrote is found another way: for sections
of up to `DIRECT_MAX_MEMBERS` people the reports on them are read from the graph,
and a larger read may be `REPORTS_MAX_LAG_SECONDS` behind (`ReportEdges.current`).
"""

import asyncio
import time
from array import array
from collections.abc import Iterable, Mapping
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
    # `ids` as the statements that rank them take them. Kept: writing out a large
    # account's takes longer than reading them here.
    ids_text: str


NOBODY = Section(array("i"), (), 0, "")

SECTION_MAX_AGE_SECONDS = 45.0
# What is held in all, in units of four bytes: 60 MB.
SECTION_MAX_WEIGHT = 15_000_000
# An entry's own objects, whoever is in it: about 460 bytes.
_ENTRY_WEIGHT = 120


def _weigh(section: Section) -> int:
    no_id = 32 * len(section.no_id)
    return _ENTRY_WEIGHT + len(section.ids) + len(section.ids_text) // 4 + no_id


_sections = SharedCache(
    max_age=SECTION_MAX_AGE_SECONDS,
    max_weight=SECTION_MAX_WEIGHT,
    weigh=_weigh,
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
            # In a thread: tens of milliseconds for a few hundred thousand.
            ids, ids_text = await asyncio.to_thread(_pack, record["members"])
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
    return Section(ids, tuple(no_id), degree, ids_text)


def _pack(members: list[int]) -> tuple[array, str]:
    return array("i", members), ",".join(map(str, members))


def forget_author(pubkey: str) -> None:
    """This user's own list was replaced: the same number of other people would
    pass the degree check."""
    _sections.forget(pubkey)


# ----------------- reports -----------------

# A subject: its User id, or its pubkey for a node that has none.
Subject = int | str

# Held edges older than this are read again behind the reader, whatever the count.
REPORTS_MAX_AGE_SECONDS = 60.0
# How long after the graph's count was last seen to match may the held edges
# still be served.
REPORTS_MAX_LAG_SECONDS = 5.0
# At least this long between the starts of two loads behind a reader: with what a
# load takes it must stay under the lag, or readers wait.
REPORTS_REFRESH_GAP_SECONDS = 3.0
# Up to this many members, the reports on them are read from the graph when the
# held edges don't match it.
DIRECT_MAX_MEMBERS = 20_000


class ReportEdges:
    """Every REPORTS edge, as subject -> its reporters' User ids. A reporter
    without an id has no score, so it is counted and not listed."""

    def __init__(self) -> None:
        # An array is replaced, never changed: a reader in a thread may hold it.
        self._by_subject: dict[Subject, array] = {}
        self._edges = 0
        self._loaded_at: float | None = None
        self._matched_at = 0.0
        self._started_at = 0.0
        self._loading: asyncio.Task | None = None
        # What was written since the running load began: it may have read the
        # graph before that.
        self._since: list[tuple[bool, int, list[Subject]]] = []

    def matching(self, edges: int) -> dict[Subject, array] | None:
        """The held edges if they are young and as many as the graph holds now."""
        now = time.monotonic()
        if (
            self._loaded_at is None
            or edges != self._edges
            or now - self._loaded_at >= REPORTS_MAX_AGE_SECONDS
        ):
            return None
        self._matched_at = now
        return self._by_subject

    async def current(
        self, edges: int, max_lag: float = REPORTS_MAX_LAG_SECONDS
    ) -> dict[Subject, array]:
        """The edges, given that the graph holds `edges` now. Read-only.

        With another count than the held one, someone else wrote: the held edges
        are served while they are read again, for as long as the counts matched
        within `max_lag` seconds. Past that the caller waits for a load, which
        may be one that was already running."""
        now = time.monotonic()
        if self._loaded_at is not None and edges == self._edges:
            self._matched_at = now
            if now - self._loaded_at >= REPORTS_MAX_AGE_SECONDS:
                self._refresh_behind(now)
        elif self._loaded_at is not None and now - self._matched_at < max_lag:
            self._refresh_behind(now)
        else:
            # Shielded: the load is shared, not this caller's to cancel.
            await asyncio.shield(self._start())
        return self._by_subject

    def add(self, reporter: int, subjects: Iterable[Subject]) -> None:
        """This process wrote these edges."""
        self._write(True, reporter, list(subjects))

    def remove(self, reporter: int, subjects: Iterable[Subject]) -> None:
        """This process deleted these edges."""
        self._write(False, reporter, list(subjects))

    def clear(self) -> None:
        self.__init__()  # type: ignore[misc]

    def _write(self, there: bool, reporter: int, subjects: list[Subject]) -> None:
        if self._loading is not None and not self._loading.done():
            self._since.append((there, reporter, subjects))
        self._apply(there, reporter, subjects)

    def _apply(self, there: bool, reporter: int, subjects: list[Subject]) -> None:
        for subject in subjects:
            held = self._by_subject.get(subject, array("i"))
            if (reporter in held) == there:
                continue
            if there:
                self._by_subject[subject] = held + array("i", [reporter])
                self._edges += 1
            else:
                self._by_subject[subject] = array(
                    "i", [uid for uid in held if uid != reporter]
                )
                self._edges -= 1

    def _refresh_behind(self, now: float) -> None:
        if now - self._started_at >= REPORTS_REFRESH_GAP_SECONDS:
            self._start()

    def _start(self) -> asyncio.Task:
        task = self._loading
        if (
            task is None
            or task.done()
            or task.get_loop() is not asyncio.get_running_loop()
        ):
            self._started_at = time.monotonic()
            self._since = []
            task = self._loading = asyncio.create_task(self._load())
            task.add_done_callback(_log_failure)
        return task

    async def _load(self) -> None:
        started = self._started_at
        subjects, reporters = await _load_report_edges()
        # In a thread: tens of milliseconds at a few hundred thousand edges.
        by_subject = await asyncio.to_thread(_by_subject, subjects, reporters)
        self._by_subject, self._edges = by_subject, len(subjects)
        self._loaded_at = self._matched_at = started
        # Whether or not the load saw them, these are in place once.
        for written in self._since:
            self._apply(*written)
        self._since = []


async def reporters_among(pubkey: str, degrees: Degrees) -> Mapping[Subject, array]:
    """Who reports whom, for at least everyone in the user's sections in
    `degrees`. Read-only."""
    held = report_edges.matching(degrees.reports)
    if held is not None:
        return held
    if sum(degrees.sections.values()) <= DIRECT_MAX_MEMBERS:
        return await _reports_on_members(
            pubkey, [name for name, degree in degrees.sections.items() if degree]
        )
    return await report_edges.current(degrees.reports)


async def _reports_on_members(pubkey: str, names: list[str]) -> dict[Subject, array]:
    if not names:
        return {}
    # UNION: someone in two sections once, or their reporters would count twice.
    members = " UNION ".join(
        f"MATCH {_EDGE[name]} RETURN DISTINCT other" for name in names
    )
    async with neo4j_driver.session() as session:
        result = await session.run(
            timed(f"""
            MATCH (user:NostrUser {{pubkey: $pubkey}})
            CALL (user) {{ {members} }}
            MATCH (reporter)-[:REPORTS]->(other)
            RETURN collect(coalesce(other.user_id, other.pubkey)) AS subjects,
                collect(coalesce(reporter.user_id, -1)) AS reporters
            """),
            pubkey=pubkey,
        )
        record = await result.single(strict=True)
    return _by_subject(record["subjects"], record["reporters"])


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
