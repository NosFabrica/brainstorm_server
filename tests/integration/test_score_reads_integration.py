"""Score reads over one small seeded graph: the graph says who, the Scorecard
database gives the scores.

Needs Neo4j, and a Postgres at SCORECARD_DB_URL.
"""

import asyncio
import secrets

import pytest
from neo4j import AsyncGraphDatabase
from sqlalchemy import text

from app.core.config import settings
from app.core.scorecard_database import dispose_scorecard_engine, scorecard_session
from app.core.tier_thresholds import TIER_NAMES
from app.repos import user_repo
from app.repos.scorecard_repo import MissingUserIds
from app.repos.user_id_repo import ids_for
from tests.integration.test_user_ids_integration import migrated  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not settings.scorecard_db_url, reason="SCORECARD_DB_URL is not set"
    ),
]

# `a` and `d` are not representable in single precision: the stores must still agree.
SCORES = {
    "a": 0.7512345678901234,
    "b": 0.5,
    "c": 0.125,
    "d": 0.05,
    "r1": 0.5,
    "r2": 0.5,
    # Followers of the subject for the paged reads: ties, every band, and two
    # below the verified line (one of them reported twice, so flagged).
    "t1": 0.3,
    "t2": 0.3,
    "t3": 0.3,
    "high": 0.9,
    "medium": 0.08,
    "below": 0.01,
    "below_flagged": 0.02,
    # Network alerts: five reporters above the cutoff, on a reachable target.
    "r3": 0.5,
    "r4": 0.5,
    "r5": 0.5,
    "alerted_scored": 0.4,
}
UNSCORED = ("unscored", "quiet", "once_reported", "alerted", "alerted_unreached")
PAGED = ("t1", "t2", "t3", "high", "medium", "below", "below_flagged", "quiet")
VERIFIED_LINE = 0.0625
REPORTER_CUTOFF = 0.25


def _pk() -> str:
    return secrets.token_hex(32)


class Graph:
    def __init__(self):
        self.observer = _pk()
        self.subject = _pk()
        self.people = {name: _pk() for name in (*SCORES, *UNSCORED)}
        self.no_id = _pk()
        self.unknown = _pk()

    @property
    def all(self) -> list[str]:
        return [self.observer, self.subject, *self.people.values()]


@pytest.fixture
def graph():
    g = Graph()
    yield g


async def _seed(g: Graph, driver) -> None:
    ids = await ids_for(g.all)
    async with driver.session() as s:
        for pk in g.all:
            await s.run(
                "MERGE (n:NostrUser {pubkey: $pk}) SET n.user_id = $id",
                pk=pk,
                id=ids[pk],
            )
        await s.run("MERGE (n:NostrUser {pubkey: $pk})", pk=g.no_id)
        edges = [
            *((name, "FOLLOWS", "in") for name in (*PAGED, "once_reported")),
            ("t1", "MUTES", "in"),
            ("below", "MUTES", "in"),
            ("high", "REPORTS", "in"),
            ("a", "FOLLOWS", "in"),
            ("b", "FOLLOWS", "in"),
            ("unscored", "FOLLOWS", "in"),
            ("c", "MUTES", "in"),
            ("d", "REPORTS", "in"),
            ("a", "FOLLOWS", "out"),
            ("c", "FOLLOWS", "out"),
            ("b", "MUTES", "out"),
            ("d", "REPORTS", "out"),
        ]
        for name, rel, direction in edges:
            src, dst = (
                (g.people[name], g.subject)
                if direction == "in"
                else (g.subject, g.people[name])
            )
            await s.run(
                f"MATCH (x:NostrUser {{pubkey: $src}}), (y:NostrUser {{pubkey: $dst}})"
                f" MERGE (x)-[:{rel}]->(y)",
                src=src,
                dst=dst,
            )
        await s.run(
            "MATCH (x:NostrUser {pubkey: $src}), (y:NostrUser {pubkey: $dst})"
            " MERGE (x)-[:FOLLOWS]->(y)",
            src=g.no_id,
            dst=g.subject,
        )
        # Two trusted reporters on a verified, an unverified and an unscored
        # user; c is below the reporter cutoff, so its report never counts.
        for reporter in ("r1", "r2", "c"):
            for target in ("a", "d", "unscored", "below_flagged"):
                await s.run(
                    "MATCH (x:NostrUser {pubkey: $src}), (y:NostrUser {pubkey: $dst})"
                    " MERGE (x)-[:REPORTS]->(y)",
                    src=g.people[reporter],
                    dst=g.people[target],
                )
        await s.run(
            "MATCH (x:NostrUser {pubkey: $src}), (y:NostrUser {pubkey: $dst})"
            " MERGE (x)-[:REPORTS]->(y)",
            src=g.people["r1"],
            dst=g.people["b"],
        )
        await s.run(
            "MATCH (x:NostrUser {pubkey: $src}), (y:NostrUser {pubkey: $dst})"
            " MERGE (x)-[:REPORTS]->(y)",
            src=g.people["r1"],
            dst=g.people["once_reported"],
        )
        # c is below the reporter cutoff: six reporters, five of them live.
        for reporter in ("r1", "r2", "r3", "r4", "r5", "c"):
            for target in ("alerted", "alerted_scored", "alerted_unreached"):
                await s.run(
                    "MATCH (x:NostrUser {pubkey: $src}), (y:NostrUser {pubkey: $dst})"
                    " MERGE (x)-[:REPORTS]->(y)",
                    src=g.people[reporter],
                    dst=g.people[target],
                )
        await s.run(
            "MATCH (x:NostrUser {pubkey: $src}), (y:NostrUser {pubkey: $dst})"
            " MERGE (x)-[:FOLLOWS]->(y)",
            src=g.observer,
            dst=g.people["alerted"],
        )
    async with scorecard_session() as db:
        for pk, value in [
            *((g.people[name], value) for name, value in SCORES.items()),
            (g.subject, 0.25),
        ]:
            await db.execute(
                text(
                    "INSERT INTO scorecard VALUES (:o, :e, :influence, 2, 0)"
                    " ON CONFLICT DO NOTHING"
                ),
                {"o": ids[g.observer], "e": ids[pk], "influence": value},
            )


async def _cleanup(g: Graph, driver) -> None:
    async with driver.session() as s:
        await s.run(
            "MATCH (n:NostrUser) WHERE n.pubkey IN $pks DETACH DELETE n",
            pks=[*g.all, g.no_id],
        )
    async with scorecard_session() as db:
        await db.execute(
            text(
                "DELETE FROM scorecard s USING nostr_user u"
                " WHERE u.pubkey = ANY(:p) AND u.id IN (s.observer_id, s.observee_id)"
            ),
            {"p": g.all},
        )
        await db.execute(
            text("DELETE FROM nostr_user WHERE pubkey = ANY(:p)"), {"p": g.all}
        )


def _read(g: Graph, read):
    """`read(session)` over the seeded graph."""

    async def _run():
        driver = AsyncGraphDatabase.driver(
            settings.neo4j_db_url,
            auth=(settings.neo4j_db_username, settings.neo4j_db_password),
        )
        try:
            await _seed(g, driver)
            async with driver.session() as session:
                return await read(session)
        finally:
            await _cleanup(g, driver)
            await driver.close()
            await dispose_scorecard_engine()

    return asyncio.run(_run())


def _by_pubkey(connections) -> dict:
    return {c.pubkey: c.influence for c in connections}


LISTS = [
    "get_list_of_pubkeys_following_user",
    "get_list_of_pubkeys_that_user_follows",
    "get_list_of_pubkeys_muting_user",
    "get_list_of_pubkeys_that_user_mutes",
    "get_list_of_pubkeys_reporting_user",
    "get_list_of_pubkeys_that_user_reports",
]


@pytest.mark.parametrize("name", LISTS)
def test_the_connection_lists_agree(graph, name):
    async def read(session):
        return _by_pubkey(
            await getattr(user_repo, name)(session, graph.subject, graph.observer)
        )

    answer = _read(graph, read)
    assert answer


def test_followers_include_the_unscored_and_the_node_without_an_id(graph):
    async def read(session):
        return _by_pubkey(
            await user_repo.get_list_of_pubkeys_following_user(
                session, graph.subject, graph.observer
            )
        )

    answer = _read(graph, read)
    assert answer[graph.people["a"]] == SCORES["a"]
    assert answer[graph.people["unscored"]] is None
    assert answer[graph.no_id] is None


def test_a_list_with_no_observer_reads_the_subjects_own_scores(graph):
    async def read(session):
        return _by_pubkey(
            await user_repo.get_list_of_pubkeys_that_user_follows(
                session, graph.observer
            )
        )

    answer = _read(graph, read)
    assert answer == {graph.people["alerted"]: None}


def test_single_influence_agrees(graph):
    async def read(session):
        return [
            await user_repo.get_influence_for_observer(session, pk, graph.observer)
            for pk in (
                graph.people["a"],
                graph.people["unscored"],
                graph.no_id,
                graph.unknown,
            )
        ]

    answer = _read(graph, read)
    assert answer == [SCORES["a"], None, None, None]


def test_batch_influence_agrees(graph):
    wanted = [*graph.people.values(), graph.no_id, graph.unknown]

    async def read(session):
        return await user_repo.batch_influence_for_pubkeys(
            session, wanted, graph.observer
        )

    answer = _read(graph, read)
    assert set(answer) == set(wanted)
    assert answer[graph.people["d"]] == SCORES["d"]


def test_qualifying_asserters_agree(graph):
    wanted = [*graph.people.values(), graph.unknown]

    async def read(session):
        return await user_repo.get_qualifying_asserters_for_observer(
            session, wanted, graph.observer, 0.125
        )

    answer = _read(graph, read)
    # Inclusive floor, weight quantized to the Rank quantum.
    assert answer == {
        graph.people[name]: round(value * 100) / 100
        for name, value in SCORES.items()
        if value >= 0.125
    }
    assert answer[graph.people["c"]] == 0.12


def test_counts_and_influence_agree(graph):
    async def read(session):
        key = f"influence_{graph.observer}"
        return [
            await user_repo.get_counts_and_influence(session, graph.subject, key),
            await user_repo.get_counts_and_influence(session, graph.unknown, key),
        ]

    answer = _read(graph, read)
    # Inbound: the paged followers, once_reported, a, b, unscored and the
    # follower without an id; three muters; two reporters.
    assert answer[0] == user_repo.CountsAndInfluence(
        0.25, 2, 1, 1, len(PAGED) + 5, 3, 2
    )
    assert answer[1] == user_repo.CountsAndInfluence(None, 0, 0, 0, 0, 0, 0)


def test_trust_signals_agree(graph):
    wanted = [*graph.people.values(), graph.subject, graph.no_id, graph.unknown]

    async def read(session):
        return await user_repo.get_trust_signals_for_pubkeys(
            session,
            wanted,
            f"influence_{graph.observer}",
            verified_line=VERIFIED_LINE,
            reporter_cutoff=REPORTER_CUTOFF,
        )

    answer = _read(graph, read)
    row = user_repo.TrustSignalRow
    people = graph.people
    assert answer[people["a"]] == row(
        SCORES["a"], True, False
    )  # verified, never flagged
    assert answer[people["d"]] == row(SCORES["d"], False, True)
    assert answer[people["unscored"]] == row(None, False, True)
    assert answer[people["b"]] == row(0.5, True, False)
    assert answer[graph.unknown] == row(None, False, False)


def test_the_overview_agrees(graph):
    async def read(session):
        return [
            await user_repo.get_subject_overview(
                session,
                pk,
                f"influence_{graph.observer}",
                verified_line=VERIFIED_LINE,
                reporter_cutoff=REPORTER_CUTOFF,
            )
            for pk in (
                graph.subject,
                graph.people["d"],
                graph.people["r1"],
                graph.unknown,
            )
        ]

    answer = _read(graph, read)
    subject, reported, reporter, unknown = answer
    # Around the subject: d, unscored and below_flagged; a is reported but verified.
    assert subject.flagged_count == 3
    assert (subject.influence, subject.tier) == (0.25, "medium_high")
    assert subject.flagged_by_observer is False
    assert reported.flagged_by_observer is True
    assert reporter.reporting == 9
    assert (subject.followed_by, subject.muted_by, subject.reported_by) == (
        len(PAGED) + 5,
        3,
        2,
    )
    assert unknown == user_repo.SubjectOverview(None, 0, 0, 0, 0, 0, 0, False, 0, None)


def test_a_score_exactly_on_the_line_is_not_verified_in_either_store(graph):
    """d's Influence equals the line; verified is strictly above it."""

    async def read(session):
        rows = await user_repo.get_trust_signals_for_pubkeys(
            session,
            [graph.people["d"]],
            f"influence_{graph.observer}",
            verified_line=SCORES["d"],
            reporter_cutoff=REPORTER_CUTOFF,
        )
        return rows[graph.people["d"]].verified

    assert _read(graph, read) is False


SECTIONS = [
    ("FOLLOWS", "in"),
    ("FOLLOWS", "out"),
    ("MUTES", "in"),
    ("MUTES", "out"),
    ("REPORTS", "in"),
    ("REPORTS", "out"),
]
TIERS = [None, *TIER_NAMES]


def _walk(read_page):
    """Every page until the cursor runs out: [(items, cursor, total), ...]."""

    async def _all(session):
        pages, cursor = [], (None, None)
        while True:
            items, last, total = await read_page(session, *cursor)
            pages.append((items, last, total))
            if last is None:
                return pages
            cursor = last

    return _all


@pytest.mark.parametrize("rel_type,direction", SECTIONS)
@pytest.mark.parametrize("order", ["desc", "asc"])
def test_connection_pages_agree(graph, rel_type, direction, order):
    """Every tier filter, with and without verified_only, two rows a page."""

    def pages_for(tier, verified_only):
        async def read_page(session, cursor_inf, cursor_pk):
            return await user_repo.get_paginated_section_connections(
                session,
                graph.subject,
                f"influence_{graph.observer}",
                rel_type,
                direction,
                2,
                cursor_inf,
                cursor_pk,
                verified_cutoff=0.25,
                verified_line=VERIFIED_LINE,
                reporter_cutoff=REPORTER_CUTOFF,
                order=order,
                tier=tier,
                verified_only=verified_only,
                with_total=True,
            )

        return _walk(read_page)

    async def read(session):
        return {
            (tier, verified_only): await pages_for(tier, verified_only)(session)
            for tier in TIERS
            for verified_only in (False, True)
        }

    answer = _read(graph, read)
    if (rel_type, direction) == ("FOLLOWS", "in"):
        everyone = [item for items, _, _ in answer[(None, False)] for item in items]
        influences = [-1.0 if i.influence is None else i.influence for i in everyone]
        assert influences == sorted(influences, reverse=order == "desc")
        tied = [i.pubkey for i in everyone if i.influence == 0.3]
        assert tied == sorted(tied) and len(tied) == 3
        assert answer[(None, False)][0][2] == len(everyone) == 13
        flagged = answer[(user_repo.FLAGGED_TIER, False)]
        assert {i.pubkey for items, _, _ in flagged for i in items} == {
            graph.people["unscored"],
            graph.people["below_flagged"],
        }
        once = next(i for i in everyone if i.pubkey == graph.people["once_reported"])
        assert (once.trusted_reporters, once.tier) == (1, "low")


def test_a_page_without_a_total_agrees(graph):
    async def read(session):
        return await user_repo.get_paginated_section_connections(
            session,
            graph.subject,
            f"influence_{graph.observer}",
            "FOLLOWS",
            "in",
            50,
            None,
            None,
            verified_cutoff=0.25,
            verified_line=VERIFIED_LINE,
            reporter_cutoff=REPORTER_CUTOFF,
        )

    answer = _read(graph, read)
    assert answer[1] is None and answer[2] is None


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_flagged_pages_agree(graph, order):
    async def read_page(session, cursor_inf, cursor_pk):
        return await user_repo.get_paginated_flagged_connections(
            session,
            graph.subject,
            f"influence_{graph.observer}",
            2,
            cursor_inf,
            cursor_pk,
            verified_line=VERIFIED_LINE,
            reporter_cutoff=REPORTER_CUTOFF,
            order=order,
            with_total=True,
        )

    answer = _read(graph, _walk(read_page))
    assert answer[0][2] == 3
    assert all(
        item.tier == user_repo.FLAGGED_TIER for items, _, _ in answer for item in items
    )


def test_section_stats_agree(graph):
    kinds = [name for name, _, _ in user_repo._STATS_KINDS]

    async def read(session):
        return [
            await user_repo.get_all_section_stats(
                session,
                pk,
                f"influence_{graph.observer}",
                {kind: 0.25 if kind == "followed_by" else 0.0625 for kind in kinds},
                verified_line=VERIFIED_LINE,
                reporter_cutoff=REPORTER_CUTOFF,
            )
            for pk in (graph.subject, graph.unknown)
        ]

    answer = _read(graph, read)
    followed_by = answer[0]["followed_by"]
    assert followed_by.total == 13
    assert sum(followed_by.tier_counts.model_dump().values()) == 13
    assert getattr(followed_by.tier_counts, user_repo.FLAGGED_TIER) == 2
    assert answer[1]["followed_by"].total == 0


def test_graph_data_agrees(graph):
    def _sorted(data):
        return {
            name: (
                sorted(rows, key=lambda r: r["pubkey"]) if name != "influence" else rows
            )
            for name, rows in data.model_dump().items()
        }

    async def read(session):
        return [
            _sorted(
                await user_repo.get_user_graph_data(
                    session,
                    pk,
                    f"influence_{graph.observer}",
                    reporter_cutoff=REPORTER_CUTOFF,
                )
            )
            for pk in (graph.subject, graph.unknown)
        ]

    answer = _read(graph, read)
    assert answer[0]["influence"] == 0.25
    assert len(answer[0]["followed_by"]) == 13
    assert answer[1]["followed_by"] == [] and answer[1]["influence"] is None


@pytest.mark.parametrize("relation", ["FOLLOWS", "MUTES", "REPORTS"])
@pytest.mark.parametrize("limit", [1, 4, 50])
def test_top_inbound_agrees(graph, relation, limit):
    async def read(session):
        return await user_repo.get_top_inbound_by_influence(
            session, graph.subject, graph.observer, relation, limit
        )

    answer = _read(graph, read)
    if relation == "FOLLOWS":
        assert answer[0].pubkey == graph.people["high"]


def test_inbound_count_is_every_edge_into_the_subject(graph):
    async def read(session):
        return [
            await user_repo.get_inbound_count(session, pubkey, relation)
            for pubkey in (graph.subject, graph.unknown)
            for relation in ("FOLLOWS", "MUTES", "REPORTS")
        ]

    answer = _read(graph, read)
    assert answer == [len(PAGED) + 5, 3, 2, 0, 0, 0]


def test_a_self_follow_counts_as_a_follower(graph):
    async def read(session):
        await session.run(
            "MATCH (n:NostrUser {pubkey: $pk}) MERGE (n)-[:FOLLOWS]->(n)",
            pk=graph.no_id,
        )
        counts = await user_repo.get_counts_and_influence(
            session, graph.no_id, f"influence_{graph.observer}"
        )
        total = await user_repo.get_inbound_count(session, graph.no_id, "FOLLOWS")
        return counts.followed_by, total

    answer = _read(graph, read)
    assert answer == (1, 1)


def test_network_alert_candidates_agree(graph):
    async def read(session):
        rows = await user_repo.get_network_alert_candidates(
            session,
            graph.observer,
            f"influence_{graph.observer}",
            f"hops_{graph.observer}",
            f"trusted_followers_{graph.observer}",
            VERIFIED_LINE,
            reporter_cutoff=REPORTER_CUTOFF,
        )
        return sorted(rows, key=lambda r: r["pubkey"])

    answer = _read(graph, read)
    by_pubkey = {row["pubkey"]: row for row in answer}
    # Reached by a direct follow, and by score; the unreached one is left out.
    assert set(by_pubkey) == {
        graph.people["alerted"],
        graph.people["alerted_scored"],
    }
    direct = by_pubkey[graph.people["alerted"]]
    assert direct["verified_reporters"] == 5  # the sixth is below the cutoff
    assert (direct["is_direct"], direct["stored_followers"]) == (True, None)
    scored = by_pubkey[graph.people["alerted_scored"]]
    assert (scored["influence"], scored["hops"], scored["stored_followers"]) == (
        0.4,
        2,
        0,
    )


def test_a_reporter_cutoff_above_every_reporter_leaves_no_candidate(graph):
    async def read(session):
        return await user_repo.get_network_alert_candidates(
            session,
            graph.observer,
            f"influence_{graph.observer}",
            f"hops_{graph.observer}",
            f"trusted_followers_{graph.observer}",
            VERIFIED_LINE,
            reporter_cutoff=0.5,
        )

    assert _read(graph, read) == []


def test_verified_muter_counts_agree(graph):
    wanted = [graph.subject, graph.people["a"], graph.unknown]

    async def read(session):
        return await user_repo.count_verified_muters(
            session, wanted, f"influence_{graph.observer}", 0.2
        )

    answer = _read(graph, read)
    # Muted by c (0.125), t1 (0.3) and below (0.01): one above the line.
    assert answer == {graph.subject: 1, graph.people["a"]: 0}


@pytest.mark.parametrize("cap", [4, 50])
def test_capped_follower_counts_agree(graph, cap):
    wanted = [graph.subject, graph.people["quiet"], graph.unknown]

    async def read(session):
        return await user_repo.count_above_cutoff_followers_capped(
            session, wanted, f"influence_{graph.observer}", 0.25, cap
        )

    answer = _read(graph, read)
    # a, b, t1, t2, t3 and high follow the subject above 0.25.
    assert answer == {graph.subject: min(6, cap), graph.people["quiet"]: 0}


def test_ta_observees_agree(graph):
    async def read(session):
        return await user_repo.get_ta_observees_for_observer(
            session, graph.observer, 0.3
        )

    answer = _read(graph, read)
    assert answer == {
        graph.people[name] for name, value in SCORES.items() if value >= 0.3
    }


def test_a_graph_id_missing_from_the_table_fails_the_read(graph):
    async def read(session):
        await session.run(
            "MATCH (n:NostrUser {pubkey: $pk}) SET n.user_id = 2147483000",
            pk=graph.people["a"],
        )
        with pytest.raises(MissingUserIds):
            await user_repo.get_list_of_pubkeys_following_user(
                session, graph.subject, graph.observer
            )
        return "raised"

    assert _read(graph, read) == "raised"
