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
from app.core.tier_thresholds import TIER_NAMES, classify_tier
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
    # Exactly on a band edge and on the verified line.
    "edge_high": 0.5,
    "edge_medium_high": 0.2,
    "edge_medium": 0.07,
    "edge_line": 0.0625,
    # Network alerts: five reporters above the cutoff, on a reachable target.
    "r3": 0.5,
    "r4": 0.5,
    "r5": 0.5,
    "alerted_scored": 0.4,
}
UNSCORED = ("unscored", "quiet", "once_reported", "alerted", "alerted_unreached")
PAGED = (
    "t1",
    "t2",
    "t3",
    "high",
    "medium",
    "below",
    "below_flagged",
    "quiet",
    "edge_high",
    "edge_medium_high",
    "edge_medium",
    "edge_line",
)
VERIFIED_LINE = 0.0625
REPORTER_CUTOFF = 0.25
VERIFIED_CUTOFF = 0.25

# What `_seed` builds around the subject, restated so the tests can say what
# each read must answer. (name, relationship, direction seen from the subject)
SUBJECT_EDGES = [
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
# Who reports whom among the people, by name; "subject" is the subject (0.25).
REPORTERS = {
    **{target: ["r1", "r2", "c"] for target in ("a", "unscored", "below_flagged")},
    "d": ["r1", "r2", "c", "subject"],
    "b": ["r1"],
    "once_reported": ["r1"],
}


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
        for name, rel, direction in SUBJECT_EDGES:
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


def _members(g: Graph, rel: str, direction: str) -> dict[str, str | None]:
    """The section's members: pubkey -> fixture name (None: the follower without an id)."""
    out: dict[str, str | None] = {
        g.people[name]: name
        for name, r, d in SUBJECT_EDGES
        if (r, d) == (rel, direction)
    }
    if (rel, direction) == ("FOLLOWS", "in"):
        out[g.no_id] = None
    return out


def _live_reporters(name: str | None) -> int:
    scores = {**SCORES, "subject": 0.25}
    return sum(
        1 for r in REPORTERS.get(name or "", []) if scores.get(r, 0) > REPORTER_CUTOFF
    )


def _tier(name: str | None) -> str:
    return classify_tier(SCORES.get(name or ""), _live_reporters(name), VERIFIED_LINE)


def _expected(g, rel, direction, order="desc", tier=None, verified_only=False):
    """The section's pubkeys in page order: Influence (none last when descending),
    then pubkey."""
    rows = [
        (SCORES.get(name or ""), pk)
        for pk, name in _members(g, rel, direction).items()
        if (tier is None or _tier(name) == tier)
        and (not verified_only or (SCORES.get(name or "") or 0) > VERIFIED_CUTOFF)
    ]
    sign = -1 if order == "desc" else 1
    rows.sort(key=lambda r: (sign * (-1.0 if r[0] is None else r[0]), r[1]))
    return [pk for _, pk in rows]


def test_batch_influence(graph):
    wanted = [*graph.people.values(), graph.no_id, graph.unknown]

    async def read(session):
        return await user_repo.batch_influence_for_pubkeys(wanted, graph.observer)

    by_pubkey = {pk: name for name, pk in graph.people.items()}
    assert _read(graph, read) == {
        pk: SCORES.get(by_pubkey.get(pk, "")) for pk in wanted
    }


def test_qualifying_asserters(graph):
    wanted = [*graph.people.values(), graph.unknown]

    async def read(session):
        return await user_repo.get_qualifying_asserters_for_observer(
            wanted, graph.observer, 0.125
        )

    answer = _read(graph, read)
    # Inclusive floor, weight quantized to the Rank quantum.
    assert answer == {
        graph.people[name]: round(value * 100) / 100
        for name, value in SCORES.items()
        if value >= 0.125
    }
    assert answer[graph.people["c"]] == 0.12


def test_counts_and_influence(graph):
    async def read(session):
        key = graph.observer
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


def test_trust_signals(graph):
    wanted = [*graph.people.values(), graph.subject, graph.no_id, graph.unknown]

    async def read(session):
        return await user_repo.get_trust_signals_for_pubkeys(
            session,
            wanted,
            graph.observer,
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


def test_the_overview(graph):
    async def read(session):
        return [
            await user_repo.get_subject_overview(
                session,
                pk,
                graph.observer,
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


def test_a_score_exactly_on_the_line_is_not_verified(graph):
    """d's Influence equals the line; verified is strictly above it."""

    async def read(session):
        rows = await user_repo.get_trust_signals_for_pubkeys(
            session,
            [graph.people["d"]],
            graph.observer,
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
def test_connection_pages(graph, rel_type, direction, order):
    """Every tier filter, with and without verified_only, two rows a page."""

    def pages_for(tier, verified_only):
        async def read_page(session, cursor_inf, cursor_pk):
            return await user_repo.get_paginated_section_connections(
                session,
                graph.subject,
                graph.observer,
                rel_type,
                direction,
                2,
                cursor_inf,
                cursor_pk,
                verified_cutoff=VERIFIED_CUTOFF,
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
    for (tier, verified_only), pages in answer.items():
        want = _expected(graph, rel_type, direction, order, tier, verified_only)
        got = [item.pubkey for items, _, _ in pages for item in items]
        assert got == want, (tier, verified_only)
        assert all(len(items) <= 2 for items, _, _ in pages)
        assert {total for _, _, total in pages} == {len(want)}, (tier, verified_only)
    members = _members(graph, rel_type, direction)
    for items, _, _ in answer[(None, False)]:
        for item in items:
            name = members[item.pubkey]
            assert item.influence == SCORES.get(name or "")
            assert item.trusted_reporters == _live_reporters(name)
            assert item.tier == _tier(name)


def test_a_page_without_a_total(graph):
    async def read(session):
        return await user_repo.get_paginated_section_connections(
            session,
            graph.subject,
            graph.observer,
            "FOLLOWS",
            "in",
            50,
            None,
            None,
            verified_cutoff=0.25,
            verified_line=VERIFIED_LINE,
            reporter_cutoff=REPORTER_CUTOFF,
        )

    items, cursor, total = _read(graph, read)
    assert cursor is None and total is None
    assert [i.pubkey for i in items] == _expected(graph, "FOLLOWS", "in")


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_flagged_pages(graph, order):
    async def read_page(session, cursor_inf, cursor_pk):
        return await user_repo.get_paginated_flagged_connections(
            session,
            graph.subject,
            graph.observer,
            2,
            cursor_inf,
            cursor_pk,
            verified_line=VERIFIED_LINE,
            reporter_cutoff=REPORTER_CUTOFF,
            order=order,
            with_total=True,
        )

    answer = _read(graph, _walk(read_page))
    # Every flagged neighbour once, whatever the relationship; d is in two sections.
    flagged = {
        pk: name
        for rel, direction in SECTIONS
        for pk, name in _members(graph, rel, direction).items()
        if _tier(name) == user_repo.FLAGGED_TIER
    }
    assert set(flagged.values()) == {"d", "unscored", "below_flagged"}
    sign = -1 if order == "desc" else 1
    want = sorted(
        flagged,
        key=lambda pk: (sign * (SCORES.get(flagged[pk], -1.0)), pk),
    )
    assert [item.pubkey for items, _, _ in answer for item in items] == want
    assert {total for _, _, total in answer} == {3}
    assert all(
        item.tier == user_repo.FLAGGED_TIER for items, _, _ in answer for item in items
    )


def test_section_stats(graph):
    kinds = [name for name, _, _ in user_repo._STATS_KINDS]

    async def read(session):
        return [
            await user_repo.get_all_section_stats(
                session,
                pk,
                graph.observer,
                {
                    kind: VERIFIED_CUTOFF if kind == "followed_by" else 0.0625
                    for kind in kinds
                },
                verified_line=VERIFIED_LINE,
                reporter_cutoff=REPORTER_CUTOFF,
            )
            for pk in (graph.subject, graph.unknown)
        ]

    answer = _read(graph, read)
    for (kind, rel, direction), cutoff in zip(
        user_repo._STATS_KINDS,
        (VERIFIED_CUTOFF if k == "followed_by" else 0.0625 for k in kinds),
    ):
        members = _members(graph, rel, direction)
        stats = answer[0][kind]
        assert stats.total == len(members), kind
        assert stats.verified == sum(
            1 for name in members.values() if (SCORES.get(name or "") or 0) > cutoff
        ), kind
        assert stats.tier_counts.model_dump() == {
            tier: sum(1 for name in members.values() if _tier(name) == tier)
            for tier in TIER_NAMES
        }, kind
        assert answer[1][kind].total == 0


def test_graph_data(graph):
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
                    graph.observer,
                    reporter_cutoff=REPORTER_CUTOFF,
                )
            )
            for pk in (graph.subject, graph.unknown)
        ]

    answer = _read(graph, read)
    assert answer[0]["influence"] == 0.25
    for kind, rel, direction in user_repo._STATS_KINDS:
        members = _members(graph, rel, direction)
        assert {row["pubkey"]: row["influence"] for row in answer[0][kind]} == {
            pk: SCORES.get(name or "") for pk, name in members.items()
        }, kind
    assert answer[1]["followed_by"] == [] and answer[1]["influence"] is None


@pytest.mark.parametrize("relation", ["FOLLOWS", "MUTES", "REPORTS"])
@pytest.mark.parametrize("limit", [1, 4, 50])
def test_top_inbound(graph, relation, limit):
    async def read(session):
        return await user_repo.get_top_inbound_by_influence(
            session, graph.subject, graph.observer, relation, limit
        )

    answer = _read(graph, read)
    assert [row.pubkey for row in answer] == _expected(graph, relation, "in")[:limit]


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
            session, graph.no_id, graph.observer
        )
        total = await user_repo.get_inbound_count(session, graph.no_id, "FOLLOWS")
        return counts.followed_by, total

    answer = _read(graph, read)
    assert answer == (1, 1)


def test_network_alert_candidates(graph):
    async def read(session):
        rows = await user_repo.get_network_alert_candidates(
            session,
            graph.observer,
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
            VERIFIED_LINE,
            reporter_cutoff=0.5,
        )

    assert _read(graph, read) == []


def test_verified_muter_counts(graph):
    wanted = [graph.subject, graph.people["a"], graph.unknown]

    async def read(session):
        return await user_repo.count_verified_muters(
            session, wanted, graph.observer, 0.2
        )

    answer = _read(graph, read)
    # Muted by c (0.125), t1 (0.3) and below (0.01): one above the line.
    assert answer == {graph.subject: 1, graph.people["a"]: 0}


@pytest.mark.parametrize("cap", [4, 50])
def test_capped_follower_counts(graph, cap):
    wanted = [graph.subject, graph.people["quiet"], graph.unknown]

    async def read(session):
        return await user_repo.count_above_cutoff_followers_capped(
            session, wanted, graph.observer, 0.25, cap
        )

    answer = _read(graph, read)
    above = len(_expected(graph, "FOLLOWS", "in", verified_only=True))
    assert above == 7  # a, b, t1, t2, t3, high and edge_high
    assert answer == {graph.subject: min(above, cap), graph.people["quiet"]: 0}


def test_ta_observees(graph):
    async def read(session):
        return await user_repo.get_ta_observees_for_observer(graph.observer, 0.3)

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
            await user_repo.get_user_graph_data(
                session, graph.subject, graph.observer, reporter_cutoff=REPORTER_CUTOFF
            )
        return "raised"

    assert _read(graph, read) == "raised"
