"""The held sections and report edges against a graph that changes under them,
and the ranking in SQL against the same ranking worked out in Python.

Needs Neo4j, and a Postgres at SCORECARD_DB_URL.
"""

import asyncio
import random
import secrets
from unittest.mock import AsyncMock

import pytest

from app.core.scorecard_database import dispose_scorecard_engine
from app.core.tier_thresholds import TIER_NAMES, classify_tier
from app.message_queue_tasks import process_strfry_event
from app.repos import graph_members, scorecard_repo, user_repo
from app.repos.scorecard_repo import Members, MissingUserIds
from app.repos.user_id_repo import ids_for
from tests.integration.preset_graph import fresh_driver
from tests.integration.scorecards import (
    forget_scorecards,
    needs_scorecard_db,
    seed_scorecards,
)

pytestmark = [pytest.mark.integration, needs_scorecard_db]

LINE, CUTOFF = 0.0625, 0.25


def _pk() -> str:
    return secrets.token_hex(32)


def _run(body, pubkeys: list[str]):
    async def _all():
        driver = fresh_driver()
        try:
            async with driver.session() as session:
                try:
                    return await body(session)
                finally:
                    await session.run(
                        "MATCH (n:NostrUser) WHERE n.pubkey IN $pks DETACH DELETE n",
                        pks=pubkeys,
                    )
        finally:
            await forget_scorecards(pubkeys)
            await driver.close()
            await dispose_scorecard_engine()

    return asyncio.run(_all())


# ----------------- the ranking -----------------


def _oracle(rows, order, cursor, limit, tier, cutoff):
    """`page_of_members`, over (pubkey, influence, live reporters)."""
    matching = [
        (-1.0 if influence is None else influence, pk, influence, live, of)
        for pk, influence, live in rows
        for of in [classify_tier(influence, live, LINE)]
        if (tier is None or of == tier)
        and (cutoff is None or (influence is not None and influence > cutoff))
    ]
    sign = -1 if order == "desc" else 1
    matching.sort(key=lambda m: (sign * m[0], m[1]))
    if cursor is None:
        rest = matching
    else:
        at = (sign * cursor[0], cursor[1])
        rest = [m for m in matching if (sign * m[0], m[1]) > at]
    return [(pk, i, live, of, s) for s, pk, i, live, of in rest[:limit]], len(matching)


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_every_page_matches_the_ranking_done_in_python(order):
    """Every filter, walked to the end, over many ties: the few pubkeys looked up
    must be enough to order a page that starts or ends inside one."""
    rng = random.Random(7)
    observer, no_id = _pk(), [_pk() for _ in range(3)]
    scores = {
        _pk(): rng.choice(
            [None, None, 0.0, 0.01, LINE, 0.065, 0.1, 0.3, 0.3, 0.5, rng.random()]
        )
        for _ in range(120)
    }

    async def body(_session):
        ids = await seed_scorecards(observer, scores)
        live = {ids[pk]: rng.randint(1, 4) for pk in scores if rng.random() < 0.3}
        live[no_id[0]] = 2
        members = Members([ids[pk] for pk in scores], no_id, live)
        rows = [(pk, scores[pk], live.get(ids[pk], 0)) for pk in scores]
        rows += [(pk, None, live.get(pk, 0)) for pk in no_id]
        for tier in (None, *TIER_NAMES):
            for cutoff in (None, 0.1):
                for limit in (1, 7, 200):
                    if limit == 1 and (tier or cutoff):
                        continue
                    cursor, seen = None, 0
                    while True:
                        want, total = _oracle(rows, order, cursor, limit, tier, cutoff)
                        got, got_total = await scorecard_repo.page_of_members(
                            observer,
                            members,
                            verified_line=LINE,
                            order=order,
                            limit=limit,
                            cursor=cursor,
                            tier=tier,
                            verified_cutoff=cutoff,
                        )
                        assert [tuple(row) for row in got] == want
                        assert got_total == total
                        seen += len(got)
                        if len(got) < limit:
                            break
                        cursor = (got[-1].sort_inf, got[-1].pubkey)
                    assert seen == total

    _run(body, [observer, *scores])


def test_a_page_with_an_id_the_table_lacks_fails():
    observer = _pk()

    async def body(_session):
        await seed_scorecards(observer, {})
        with pytest.raises(MissingUserIds):
            await scorecard_repo.page_of_members(
                observer,
                Members([2147483000], [], {}),
                verified_line=LINE,
                order="desc",
                limit=5,
            )

    _run(body, [observer])


def test_counts_put_each_member_in_its_own_section():
    """Sections are told apart by position, empty ones included."""
    observer = _pk()
    scores = {_pk(): value for value in (0.9, 0.3, 0.01, None)}

    async def body(_session):
        ids = await seed_scorecards(observer, scores)
        a, b, c, d = (ids[pk] for pk in scores)
        sections = [
            Members([], [], {}),
            Members([a, b, c], [], {}),
            Members([], [], {}),
            Members([], [_pk()], {}),
            Members([d], [], {}),
            Members([], [], {}),
        ]
        counted = await scorecard_repo.count_members(
            observer, sections, [0.02] * 6, verified_line=0.02
        )
        assert [(total, verified) for total, verified, _ in counted] == [
            (0, 0),
            (3, 2),
            (0, 0),
            (1, 0),
            (1, 0),
            (0, 0),
        ]
        assert counted[1][2]["high"] == 1 and counted[1][2]["low"] == 1

    _run(body, [observer, *scores])


# ----------------- a graph that changes -----------------


class _World:
    """A subject with four followers, two of whom report the first."""

    def __init__(self, session, ids):
        self.session, self.ids = session, ids

    async def link(self, src: str, rel: str, dst: str) -> None:
        await (
            await self.session.run(
                "MATCH (a:NostrUser {pubkey: $s}), (b:NostrUser {pubkey: $d})"
                f" MERGE (a)-[:{rel}]->(b)",
                s=src,
                d=dst,
            )
        ).consume()

    async def unlink(self, src: str, rel: str, dst: str) -> None:
        await (
            await self.session.run(
                f"MATCH (:NostrUser {{pubkey: $s}})-[r:{rel}]->"
                "(:NostrUser {pubkey: $d}) DELETE r",
                s=src,
                d=dst,
            )
        ).consume()


OBSERVER, SUBJECT, NEWCOMER = _pk(), _pk(), _pk()
FANS = [_pk() for _ in range(4)]


def _in_world(body):
    async def _body(session):
        people = [OBSERVER, SUBJECT, NEWCOMER, *FANS]
        await seed_scorecards(OBSERVER, {pk: 0.5 for pk in FANS[1:]})
        ids = await ids_for(people)
        for pk in people:
            await (
                await session.run(
                    "MERGE (n:NostrUser {pubkey: $pk}) SET n.user_id = $id",
                    pk=pk,
                    id=ids[pk],
                )
            ).consume()
        world = _World(session, ids)
        for fan in FANS:
            await world.link(fan, "FOLLOWS", SUBJECT)
        for reporter in FANS[1:3]:
            await world.link(reporter, "REPORTS", FANS[0])
        return await body(world)

    return _run(_body, [OBSERVER, SUBJECT, NEWCOMER, *FANS])


async def _followers(world) -> dict[str, int]:
    items, _, total = await user_repo.get_paginated_section_connections(
        world.session,
        SUBJECT,
        OBSERVER,
        "FOLLOWS",
        "in",
        50,
        None,
        None,
        verified_cutoff=LINE,
        verified_line=LINE,
        reporter_cutoff=CUTOFF,
        with_total=True,
    )
    assert total == len(items)
    return {item.pubkey: item.trusted_reporters for item in items}


def _count_reads(monkeypatch) -> list[str]:
    reads: list[str] = []
    load = graph_members._load_section

    async def counted(pubkey, name, degree):
        reads.append(name)
        return await load(pubkey, name, degree)

    monkeypatch.setattr(graph_members, "_load_section", counted)
    return reads


def _count_loads(monkeypatch) -> list[int]:
    loads: list[int] = []
    load = graph_members._load_report_edges

    async def counted():
        loads.append(1)
        return await load()

    monkeypatch.setattr(graph_members, "_load_report_edges", counted)
    return loads


def test_a_section_is_read_once_until_the_graph_has_another_edge(monkeypatch):
    reads = _count_reads(monkeypatch)

    async def body(world):
        assert set(await _followers(world)) == set(FANS)
        assert set(await _followers(world)) == set(FANS)
        assert reads == ["followed_by"]
        # Written by someone else: the stored degree gives it away.
        await world.link(NEWCOMER, "FOLLOWS", SUBJECT)
        assert set(await _followers(world)) == {*FANS, NEWCOMER}
        await world.unlink(FANS[0], "FOLLOWS", SUBJECT)
        assert set(await _followers(world)) == {NEWCOMER, *FANS[1:]}
        assert len(reads) == 3

    _in_world(body)


def test_a_report_someone_else_writes_or_retracts_counts_on_the_next_read():
    async def body(world):
        assert (await _followers(world))[FANS[0]] == 2
        await world.link(FANS[3], "REPORTS", FANS[0])
        assert (await _followers(world))[FANS[0]] == 3
        await world.unlink(FANS[1], "REPORTS", FANS[0])
        assert (await _followers(world))[FANS[0]] == 2

    _in_world(body)


def test_a_report_this_process_writes_counts_without_reading_them_all_again(
    monkeypatch,
):
    loads = _count_loads(monkeypatch)
    # As for a section too large to have its reports read from the graph.
    monkeypatch.setattr(graph_members, "DIRECT_MAX_MEMBERS", 0)

    async def body(world):
        await _followers(world)
        await world.link(FANS[3], "REPORTS", FANS[0])
        for _ in range(2):  # the same event twice is one edge
            graph_members.report_edges.add(world.ids[FANS[3]], [world.ids[FANS[0]]])
        assert (await _followers(world))[FANS[0]] == 3
        assert len(loads) == 1

    _in_world(body)


def test_a_small_section_never_waits_for_every_report_to_be_read(monkeypatch):
    """One report written anywhere once made the next read of any profile wait for
    all of them."""
    loads = _count_loads(monkeypatch)

    async def body(world):
        assert (await _followers(world))[FANS[0]] == 2
        await graph_members.report_edges.current(0)
        assert len(loads) == 1
        await world.link(FANS[3], "REPORTS", FANS[0])
        assert (await _followers(world))[FANS[0]] == 3
        await world.unlink(FANS[1], "REPORTS", FANS[0])
        assert (await _followers(world))[FANS[0]] == 2
        assert len(loads) == 1

    _in_world(body)


def test_someone_in_two_sections_has_their_reporters_counted_once():
    async def body(world):
        await world.link(SUBJECT, "FOLLOWS", FANS[0])
        await world.link(SUBJECT, "MUTES", FANS[0])
        degrees = await graph_members.read_degrees(
            world.session, SUBJECT, graph_members.SECTION_NAMES
        )
        found = await graph_members.reporters_among(SUBJECT, degrees)
        assert graph_members.report_edges._loaded_at is None
        assert {subject: sorted(uids) for subject, uids in found.items()} == {
            world.ids[FANS[0]]: sorted(world.ids[pk] for pk in FANS[1:3])
        }

    _in_world(body)


def test_what_a_retraction_or_a_marked_key_takes_away_shows_at_once(monkeypatch):
    """Through the handlers that delete the edges, without another load."""
    loads = _count_loads(monkeypatch)
    monkeypatch.setattr(graph_members, "DIRECT_MAX_MEMBERS", 0)
    monkeypatch.setattr(
        process_strfry_event, "fetch_author_user_reports", AsyncMock(return_value=[])
    )

    async def body(world):
        assert (await _followers(world))[FANS[0]] == 2
        await process_strfry_event.process_event_kind_5(
            world.session, {"kind": 5, "pubkey": FANS[1], "tags": []}
        )
        assert (await _followers(world))[FANS[0]] == 1
        cut = await user_repo.delete_outgoing_ratings(world.session, FANS[2])
        assert cut == {"FOLLOWS": [SUBJECT], "REPORTS": [FANS[0]]}
        assert (await _followers(world))[FANS[0]] == 0
        assert len(loads) == 1

    _in_world(body)


def test_a_follow_list_of_the_same_length_shows_once_its_author_is_forgotten():
    async def following(world):
        degrees = await graph_members.read_degrees(
            world.session, NEWCOMER, ["following"]
        )
        (section,) = await graph_members.read_sections(NEWCOMER, degrees.sections)
        return list(section.ids)

    async def body(world):
        await world.link(NEWCOMER, "FOLLOWS", FANS[0])
        assert await following(world) == [world.ids[FANS[0]]]
        await world.unlink(NEWCOMER, "FOLLOWS", FANS[0])
        await world.link(NEWCOMER, "FOLLOWS", FANS[1])
        graph_members.forget_author(NEWCOMER)
        assert await following(world) == [world.ids[FANS[1]]]

    _in_world(body)


def test_the_overview_without_its_flagged_count_reads_no_section(monkeypatch):
    reads = _count_reads(monkeypatch)

    async def body(world):
        async def overview(**kwargs):
            return await user_repo.get_subject_overview(
                world.session,
                SUBJECT,
                OBSERVER,
                verified_line=LINE,
                reporter_cutoff=CUTOFF,
                **kwargs,
            )

        lean = await overview(with_flagged_count=False)
        assert reads == []
        full = await overview()
        assert reads == ["followed_by"]
        assert (lean.flagged_count, full.flagged_count) == (None, 1)
        assert lean == full._replace(flagged_count=None)

    _in_world(body)
