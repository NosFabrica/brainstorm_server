"""Integration tests for GET /networkAlerts against a real Neo4j.

Requires Neo4j reachable at ``settings.neo4j_db_url``. Run explicitly with::

    poetry run pytest tests/integration/test_network_alerts_integration.py -m integration

These cover what the mocked suite structurally cannot: that the Cypher parses,
that REPORTS anchoring and live-edge section membership behave as intended, and
that the capped follower count truncates where it should.

Fixture graph — all per-observer properties are set from alice's perspective
(``influence_<alice>``, ``trusted_followers_<alice>``, ...). ``tf`` is the
stored verified-follower count, and ``None`` means the property is absent, which
is what forces the counted fallback. ``tr`` is the number of REPORTS edges from
verified reporters (influence 0.8); ``weak`` adds edges from reporters below the
0.1 reporter cutoff. ``N`` is ``4 + floor(tf / 500)``; a row alerts when its
verified reporter count is strictly greater than N.

Every ``tr`` here clears ``MIN_ALERT_REPORTERS`` (5), so the rows that don't
alert are decided by the rule under test rather than dropped by the candidate
prefilter before it applies. That is also why ``direct_boundary`` carries 500
stored followers: at the floor, "exactly N reports" would be 4 and the prefilter
would swallow it, testing nothing.

    name                  follows?  influence  tf     tr  weak  N   alerts?
    direct_flagged        yes       0.001      0      7   0     4   direct
    direct_boundary       yes       0.400      500    5   0     5   no  (5 > 5 false)
    direct_just_over      yes       0.400      0      5   0     4   direct
    ext_flagged           no        0.500      0      6   0     4   extended
    ext_below_cutoff      no        0.001      0      9   0     4   no  (under cutoff)
    ext_scaled_blocked    no        0.500      1000   6   0     6   no  (6 > 6 false)
    ext_scaled_flagged    no        0.500      1000   7   0     6   extended
    both_sections         yes       0.900      0      8   0     4   direct ONLY
    padded_by_weak        yes       0.400      0      4   3     4   no  (weak don't count)
    fallback_counted      yes       0.400      None   5   0     4   direct, tf counted
    alice (self)          --        0.990      0      9   0     4   no  (self-excluded)

``direct_flagged`` sits *below* the cutoff on purpose: the direct section is
defined by the follow edge alone, with no influence requirement.
``padded_by_weak`` has 7 REPORTS edges but only 4 from verified reporters, so it
falls below the prefilter. ``fallback_counted`` is seeded with
three above-cutoff followers and one below; alice follows it too and counts as a
fourth (matching ``countTrustedRaters``, which doesn't exclude the observer), so
the counted value is a known 4.
"""

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from neo4j import AsyncGraphDatabase
from nostr_sdk import Keys

import app.services.network_alerts_service as alerts_service_module
from app.api import app
from app.routers.network_alerts.dependencies import get_alert_cutoffs
from app.core import scorecard_database
from app.core.config import settings
from app.repos.user_repo import count_above_cutoff_followers_capped
from app.services.verified_cutoffs import VerifiedCutoffs
from tests.integration.preset_graph import forget_users, scorecards_from_props

pytestmark = pytest.mark.integration

# influence, stored trusted_followers (None = absent), verified reports,
# alice-follows, weak reports
_FIXTURE = {
    "direct_flagged": (0.001, 0, 7, True, 0),
    "direct_boundary": (0.400, 500, 5, True, 0),
    "direct_just_over": (0.400, 0, 5, True, 0),
    "ext_flagged": (0.500, 0, 6, False, 0),
    "ext_below_cutoff": (0.001, 0, 9, False, 0),
    "ext_scaled_blocked": (0.500, 1000, 6, False, 0),
    "ext_scaled_flagged": (0.500, 1000, 7, False, 0),
    "both_sections": (0.900, 0, 8, True, 0),
    "padded_by_weak": (0.400, 0, 4, True, 3),
    "fallback_counted": (0.400, None, 5, True, 0),
    # Same follower set as fallback_counted, but with the count stored — so the
    # two must agree once both paths use the same cutoff and membership.
    "stored_twin": (0.400, 4, 5, True, 0),
}

_VERIFIED_REPORTERS = [f"rep_{i}" for i in range(9)]
_WEAK_REPORTERS = [f"weak_rep_{i}" for i in range(3)]

# Followers seeded onto `fallback_counted`: three above the 0.02 cutoff, one
# below. Alice (0.99) follows it as well, so the count is these plus her.
_FALLBACK_FOLLOWERS = [("f_hi1", 0.30), ("f_hi2", 0.20), ("f_hi3", 0.10)]
_FALLBACK_WEAK_FOLLOWERS = [("f_lo1", 0.001)]


def _fresh_driver():
    return AsyncGraphDatabase.driver(
        settings.neo4j_db_url,
        auth=(settings.neo4j_db_username, settings.neo4j_db_password),
    )


@pytest.fixture(scope="module")
def graph():
    """Seed the fixture graph; yield {name: hex_pubkey}; clean up after."""
    follower_names = [n for n, _ in _FALLBACK_FOLLOWERS + _FALLBACK_WEAK_FOLLOWERS]
    names = (
        list(_FIXTURE)
        + follower_names
        + _VERIFIED_REPORTERS
        + _WEAK_REPORTERS
        + ["alice", "muter_verified", "muter_weak"]
    )
    pks = {name: Keys.generate().public_key().to_hex() for name in names}
    alice = pks["alice"]

    inf_key = f"influence_{alice}"
    hops_key = f"hops_{alice}"
    tf_key = f"trusted_followers_{alice}"

    async def _report(s, reporters, target):
        await s.run(
            """
            UNWIND $reporters AS rpk
            MERGE (r:NostrUser {pubkey: rpk})
            MERGE (b:NostrUser {pubkey: $pk})
            MERGE (r)-[:REPORTS]->(b)
            """,
            reporters=[pks[r] for r in reporters],
            pk=pks[target],
        )

    async def _seed():
        driver = _fresh_driver()
        try:
            async with driver.session() as s:
                for name, finf in [(r, 0.8) for r in _VERIFIED_REPORTERS] + [
                    (r, 0.05) for r in _WEAK_REPORTERS
                ]:
                    await s.run(
                        f"MERGE (r:NostrUser {{pubkey: $pk}}) SET r.`{inf_key}` = $inf",
                        pk=pks[name],
                        inf=finf,
                    )
                for name, (inf, tf, tr, followed, weak) in _FIXTURE.items():
                    # tf is set only when not None — absent means "no GrapeRank
                    # run has written trusted_followers for this observer yet".
                    tf_clause = f", n.`{tf_key}` = $tf" if tf is not None else ""
                    await s.run(
                        f"""
                        MERGE (n:NostrUser {{pubkey: $pk}})
                        SET n.`{inf_key}` = $inf,
                            n.`{hops_key}` = 2
                            {tf_clause}
                        """,
                        pk=pks[name],
                        inf=inf,
                        tf=tf,
                    )
                    if followed:
                        await s.run(
                            """
                            MERGE (a:NostrUser {pubkey: $alice})
                            MERGE (b:NostrUser {pubkey: $pk})
                            MERGE (a)-[:FOLLOWS]->(b)
                            """,
                            alice=alice,
                            pk=pks[name],
                        )
                    await _report(s, _VERIFIED_REPORTERS[:tr], name)
                    await _report(s, _WEAK_REPORTERS[:weak], name)

                # Followers of `fallback_counted`, straddling the cutoff.
                for fname, finf in _FALLBACK_FOLLOWERS + _FALLBACK_WEAK_FOLLOWERS:
                    await s.run(
                        f"""
                        MERGE (f:NostrUser {{pubkey: $fpk}})
                        SET f.`{inf_key}` = $finf
                        MERGE (b:NostrUser {{pubkey: $target}})
                        MERGE (f)-[:FOLLOWS]->(b)
                        """,
                        fpk=pks[fname],
                        finf=finf,
                        target=pks["fallback_counted"],
                    )
                    await s.run(
                        f"""
                        MERGE (f:NostrUser {{pubkey: $fpk}})
                        MERGE (b:NostrUser {{pubkey: $target}})
                        MERGE (f)-[:FOLLOWS]->(b)
                        """,
                        fpk=pks[fname],
                        target=pks["stored_twin"],
                    )

                # Alice is above the bar and follows several fixtures, so she
                # counts toward their verified-follower totals.
                await s.run(
                    f"""
                    MERGE (a:NostrUser {{pubkey: $alice}})
                    SET a.`{inf_key}` = 0.99, a.`{tf_key}` = 0
                    """,
                    alice=alice,
                )
                await _report(s, _VERIFIED_REPORTERS, "alice")

                # Two muters on direct_flagged: only the above-cutoff one counts.
                await s.run(
                    f"""
                    MERGE (mv:NostrUser {{pubkey: $mv}}) SET mv.`{inf_key}` = 0.60
                    MERGE (mw:NostrUser {{pubkey: $mw}}) SET mw.`{inf_key}` = 0.001
                    MERGE (b:NostrUser {{pubkey: $target}})
                    MERGE (mv)-[:MUTES]->(b)
                    MERGE (mw)-[:MUTES]->(b)
                    """,
                    mv=pks["muter_verified"],
                    mw=pks["muter_weak"],
                    target=pks["direct_flagged"],
                )
        finally:
            await driver.close()

    async def _cleanup():
        driver = _fresh_driver()
        try:
            async with driver.session() as s:
                await s.run(
                    "MATCH (n:NostrUser) WHERE n.pubkey IN $pks DETACH DELETE n",
                    pks=list(pks.values()),
                )
        finally:
            await driver.close()

    asyncio.run(_seed())
    scorecards_from_props(alice, list(pks.values()))
    yield pks
    asyncio.run(_cleanup())
    forget_users(list(pks.values()))


@pytest.fixture(autouse=True)
def _no_engine_from_another_loop():
    # Each test body runs in its own loop; the Scorecard engine must not outlive one.
    scorecard_database._engine = None
    yield
    scorecard_database._engine = None


# DEFAULT's seeded values — what the fixture numbers assume.
DEFAULT_CUTOFFS = VerifiedCutoffs(follower=0.02, muter=0.01, reporter=0.1)


@asynccontextmanager
async def _async_client(cutoffs: VerifiedCutoffs):
    """HTTP client over the app, with a loop-local Neo4j driver.

    Same cross-loop caveat as ``preset_graph.api`` — each test body runs in its
    own ``asyncio.run`` loop, and the service's module-level driver pins its
    connections to whichever loop touched it first. Swap in a fresh one for the
    duration or every request through the app raises "attached to a different
    loop".

    The preset comes from a dependency override; scores come from the Scorecard
    database.
    """
    driver = _fresh_driver()
    original = alerts_service_module.neo4j_driver
    alerts_service_module.neo4j_driver = driver

    async def _pinned():
        return cutoffs

    app.dependency_overrides[get_alert_cutoffs] = _pinned
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_alert_cutoffs, None)
        alerts_service_module.neo4j_driver = original
        await driver.close()
        await scorecard_database.dispose_scorecard_engine()


def _fetch(observer: str, cutoffs: VerifiedCutoffs = DEFAULT_CUTOFFS, **params) -> dict:
    """`cutoffs` pins the observer's resolved preset, DEFAULT unless overridden."""

    async def _go():
        async with _async_client(cutoffs) as client:
            resp = await client.get(
                "/networkAlerts", params={"observer": observer, **params}
            )
            assert resp.status_code == 200, resp.text
            return resp.json()["data"]

    return asyncio.run(_go())


def _names(data: dict, section: str, graph: dict) -> set[str]:
    by_pubkey = {v: k for k, v in graph.items()}
    return {by_pubkey[item["pubkey"]] for item in data[section]}


def _row(data: dict, graph: dict, name: str) -> dict:
    everything = data["directFollows"] + data["extendedNetwork"]
    return next(i for i in everything if i["pubkey"] == graph[name])


def test_direct_section_membership(graph):
    data = _fetch(graph["alice"])

    assert _names(data, "directFollows", graph) == {
        "direct_flagged",
        "direct_just_over",
        "both_sections",
        "fallback_counted",
        "stored_twin",
    }


def test_extended_section_membership(graph):
    data = _fetch(graph["alice"])

    assert _names(data, "extendedNetwork", graph) == {
        "ext_flagged",
        "ext_scaled_flagged",
    }


def test_sections_are_disjoint(graph):
    """A pubkey qualifying for both is reported under direct follows only."""
    data = _fetch(graph["alice"])

    direct = _names(data, "directFollows", graph)
    extended = _names(data, "extendedNetwork", graph)
    assert "both_sections" in direct
    assert not direct & extended


def test_threshold_scales_with_verified_followers(graph):
    """1000 verified followers lifts N from 4 to 6, so 6 reports no longer alert."""
    data = _fetch(graph["alice"])

    everything = {i["pubkey"] for i in data["directFollows"] + data["extendedNetwork"]}
    assert graph["ext_scaled_blocked"] not in everything

    flagged = _row(data, graph, "ext_scaled_flagged")
    assert flagged["reporterThreshold"] == 6
    assert flagged["verifiedReporterCount"] == 7
    assert flagged["verifiedFollowerCount"] == 1000


def test_report_count_must_strictly_exceed_threshold(graph):
    """direct_boundary has exactly N=5 reports against 500 followers, so it is
    not an alert — and it clears the prefilter, so the strict `>` is what
    excludes it."""
    data = _fetch(graph["alice"])

    assert "direct_boundary" not in _names(data, "directFollows", graph)
    assert "direct_just_over" in _names(data, "directFollows", graph)


def test_direct_section_ignores_influence(graph):
    """A directly-followed pubkey alerts even below the trust cutoff."""
    data = _fetch(graph["alice"])

    assert _row(data, graph, "direct_flagged")["influence"] < 0.02


def test_below_cutoff_and_unfollowed_is_not_an_alert(graph):
    data = _fetch(graph["alice"])

    all_names = _names(data, "directFollows", graph) | _names(
        data, "extendedNetwork", graph
    )
    assert "ext_below_cutoff" not in all_names


def test_weak_reporters_do_not_count(graph):
    """padded_by_weak has 7 REPORTS edges, 4 from verified reporters: no alert."""
    data = _fetch(graph["alice"])

    assert "padded_by_weak" not in _names(data, "directFollows", graph)


def test_reporter_count_uses_the_observers_preset_reporter_cutoff(graph):
    """Lower the reporter cutoff below the weak reporters and they count."""
    cutoffs = VerifiedCutoffs(follower=0.02, muter=0.01, reporter=0.01)
    data = _fetch(graph["alice"], cutoffs=cutoffs)

    assert _row(data, graph, "padded_by_weak")["verifiedReporterCount"] == 7


def test_verified_reporter_count_is_live(graph):
    data = _fetch(graph["alice"])

    assert _row(data, graph, "direct_flagged")["verifiedReporterCount"] == 7
    assert _row(data, graph, "ext_scaled_flagged")["verifiedReporterCount"] == 7


def test_retracting_reports_drops_the_alert_on_the_next_request(graph):
    """Retract 8 of 9 and the alert is gone straight away, no GrapeRank run."""
    target = Keys.generate().public_key().to_hex()
    alice = graph["alice"]
    reporters = [graph[r] for r in _VERIFIED_REPORTERS]

    async def _run(query, **params):
        driver = _fresh_driver()
        try:
            async with driver.session() as s:
                await s.run(query, **params)
        finally:
            await driver.close()

    asyncio.run(
        _run(
            f"""
            MATCH (a:NostrUser {{pubkey: $alice}})
            MERGE (b:NostrUser {{pubkey: $target}})
            SET b.`influence_{alice}` = 0.4, b.`trusted_followers_{alice}` = 0
            MERGE (a)-[:FOLLOWS]->(b)
            WITH b
            UNWIND $reporters AS rpk
            MATCH (r:NostrUser {{pubkey: rpk}})
            MERGE (r)-[:REPORTS]->(b)
            """,
            alice=alice,
            target=target,
            reporters=reporters,
        )
    )
    scorecards_from_props(alice, [target])
    try:
        before = _fetch(alice)
        assert target in {i["pubkey"] for i in before["directFollows"]}

        asyncio.run(
            _run(
                """
                MATCH (r:NostrUser)-[e:REPORTS]->(:NostrUser {pubkey: $target})
                WHERE r.pubkey IN $retracted
                DELETE e
                """,
                target=target,
                retracted=reporters[:8],
            )
        )

        after = _fetch(alice)
        assert target not in {i["pubkey"] for i in after["directFollows"]}
    finally:
        asyncio.run(
            _run(
                "MATCH (n:NostrUser {pubkey: $target}) DETACH DELETE n",
                target=target,
            )
        )
        forget_users([target])


def test_observer_is_never_alerted_about_themselves(graph):
    data = _fetch(graph["alice"])

    pubkeys = {i["pubkey"] for i in data["directFollows"] + data["extendedNetwork"]}
    assert graph["alice"] not in pubkeys


def test_verified_muter_count_excludes_below_cutoff_muters(graph):
    """direct_flagged has 2 muters; only the above-cutoff one is counted."""
    data = _fetch(graph["alice"])

    assert _row(data, graph, "direct_flagged")["verifiedMuterCount"] == 1


# ---------------------------------------------------------------------------
# Counted-fallback path (no stored trusted_followers_<observer>)
# ---------------------------------------------------------------------------
def test_missing_stored_count_is_counted_from_the_graph(graph):
    """fallback_counted has no stored property; 3 of its 4 seeded followers
    clear the cutoff, plus alice, so the endpoint must report 4 — not 0."""
    data = _fetch(graph["alice"])

    row = _row(data, graph, "fallback_counted")
    assert row["verifiedFollowerCount"] == 4
    assert row["reporterThreshold"] == 4


def test_stored_and_counted_paths_agree(graph):
    """The regression this ticket exists for.

    `stored_twin` and `fallback_counted` have identical follower sets; only the
    first has `trusted_followers_<alice>` written. Under the preset the stored
    value was computed at, both paths must return the same number — otherwise an
    alert depends on whether a run happened to have landed.
    """
    data = _fetch(graph["alice"])

    counted = _row(data, graph, "fallback_counted")["verifiedFollowerCount"]
    stored = _row(data, graph, "stored_twin")["verifiedFollowerCount"]
    assert counted == stored == 4


def test_counted_followers_use_the_observers_preset_cutoff(graph):
    """The counted path rides the observer's saved preset, not a flat 0.02.

    `fallback_counted`'s followers sit at 0.30 / 0.20 / 0.10 / 0.001, plus alice
    at 0.99, so the count is a function of where the cutoff lands.
    """
    for follower_cutoff, expected in ((0.02, 4), (0.15, 3), (0.5, 1)):
        cutoffs = VerifiedCutoffs(
            follower=follower_cutoff, muter=follower_cutoff, reporter=follower_cutoff
        )
        data = _fetch(graph["alice"], cutoffs=cutoffs)

        row = _row(data, graph, "fallback_counted")
        assert row["verifiedFollowerCount"] == expected, follower_cutoff


def test_capped_count_stops_at_the_cap(graph):
    """The LIMIT is what bounds a scan on a huge account — verify it truncates.

    Below the cap the count is exact; at the cap it stops, which is the signal
    the service uses to drop a row rather than publish a truncated number.
    """

    async def _go():
        driver = _fresh_driver()
        try:
            async with driver.session() as s:
                inf_key = f"influence_{graph['alice']}"
                exact = await count_above_cutoff_followers_capped(
                    session=s,
                    pubkeys=[graph["fallback_counted"]],
                    influence_key=inf_key,
                    cutoff=0.02,
                    cap=10,
                )
                truncated = await count_above_cutoff_followers_capped(
                    session=s,
                    pubkeys=[graph["fallback_counted"]],
                    influence_key=inf_key,
                    cutoff=0.02,
                    cap=2,
                )
                return exact, truncated
        finally:
            await driver.close()

    exact, truncated = asyncio.run(_go())

    assert exact[graph["fallback_counted"]] == 4
    assert truncated[graph["fallback_counted"]] == 2


def test_capped_count_rejects_a_nonsense_cap(graph):
    """`cap` is a bound parameter, so a Cypher-shaped string can't alter the
    query — it just fails to coerce to an int."""

    async def _go():
        driver = _fresh_driver()
        try:
            async with driver.session() as s:
                await count_above_cutoff_followers_capped(
                    session=s,
                    pubkeys=[graph["fallback_counted"]],
                    influence_key=f"influence_{graph['alice']}",
                    cutoff=0.02,
                    cap="1 RETURN 1 //",
                )
        finally:
            await driver.close()

    with pytest.raises(ValueError):
        asyncio.run(_go())


def test_limit_caps_each_section_and_flags_truncation(graph):
    data = _fetch(graph["alice"], limit=1)

    assert len(data["directFollows"]) == 1
    assert len(data["extendedNetwork"]) == 1
    assert data["directFollowsTruncated"] is True
    assert data["extendedNetworkTruncated"] is True


def test_unknown_observer_returns_empty_sections(graph):
    """A pubkey absent from the graph has no perspective — not an error."""
    data = _fetch(Keys.generate().public_key().to_hex())

    assert data["directFollows"] == []
    assert data["extendedNetwork"] == []


def test_the_endpoint_resolves_the_preset_when_nothing_is_overridden(graph):
    """The router → `get_alert_cutoffs` → Postgres wiring, end to end.

    Every other test here pins the cutoffs. Alice has no saved preset, so this
    resolves to DEFAULT and the expected rows are unchanged.
    """

    async def _go():
        driver = _fresh_driver()
        original = alerts_service_module.neo4j_driver
        alerts_service_module.neo4j_driver = driver
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                resp = await client.get(
                    "/networkAlerts", params={"observer": graph["alice"]}
                )
                assert resp.status_code == 200, resp.text
                return resp.json()["data"]
        finally:
            alerts_service_module.neo4j_driver = original
            await driver.close()

    data = asyncio.run(_go())

    assert _names(data, "directFollows", graph) == {
        "direct_flagged",
        "direct_just_over",
        "both_sections",
        "fallback_counted",
        "stored_twin",
    }
