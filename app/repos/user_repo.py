from typing import Any, NamedTuple

from neo4j import AsyncManagedTransaction
from neo4j import AsyncSession as AsyncNeoSession
from neo4j import Query
from neo4j.exceptions import ClientError

from app.core.tier_thresholds import FLAGGED_TIER, classify_tier
from app.neo4j_db.query_timeout import timed
from app.repos.scorecard_repo import (
    NO_SCORE,
    Members,
    Score,
    count_members,
    ids_above,
    observees_at_or_above,
    page_of_members,
    scores_by_id,
    scores_by_pubkey,
)
from app.schemas.schemas import (
    ConnectionStats,
    ConnectionTierCounts,
    UserConnection,
    UserConnectionItem,
    UserGraphData,
)

# ----------------- Helper Function -----------------


async def _get_pubkeys_with_influence(
    session: AsyncNeoSession,
    pubkey: str,
    observer: str | None,
    relation: str,
    direction: str = "incoming",
) -> list[UserConnection]:
    if direction == "incoming":
        match_clause = (
            f"(other:NostrUser)-[:{relation}]->(user:NostrUser {{pubkey: $pubkey}})"
        )
    else:
        match_clause = (
            f"(user:NostrUser {{pubkey: $pubkey}})-[:{relation}]->(other:NostrUser)"
        )

    return await _connections_from_scorecards(
        session, match_clause, pubkey, observer or pubkey
    )


async def _connections_from_scorecards(
    session: AsyncNeoSession, match_clause: str, pubkey: str, observer: str
) -> list[UserConnection]:
    """Graph first: the graph says who (by User id), the Scorecard database gives
    each one's pubkey and Influence. A node without an id keeps its pubkey and
    has no score."""
    result = await session.run(
        timed(f"""
        MATCH {match_clause}
        RETURN other.user_id AS id,
            CASE WHEN other.user_id IS NULL THEN other.pubkey END AS pubkey
        """),
        pubkey=pubkey,
    )
    rows = [(record["id"], record["pubkey"]) async for record in result]
    scored = await scores_by_id(observer, [uid for uid, _ in rows if uid is not None])
    return [
        (
            UserConnection(pubkey=pk, influence=None)
            if uid is None
            else UserConnection(
                pubkey=scored[uid][0], influence=scored[uid][1].influence
            )
        )
        for uid, pk in rows
    ]


# ----------------- Refactored Functions -----------------


# Follows
async def get_list_of_pubkeys_following_user(
    session: AsyncNeoSession, pubkey: str, observer: str | None = None
) -> list[UserConnection]:
    return await _get_pubkeys_with_influence(
        session, pubkey, observer, relation="FOLLOWS", direction="incoming"
    )


async def get_list_of_pubkeys_that_user_follows(
    session: AsyncNeoSession, pubkey: str, observer: str | None = None
) -> list[UserConnection]:
    return await _get_pubkeys_with_influence(
        session, pubkey, observer, relation="FOLLOWS", direction="outgoing"
    )


# Mutes
async def get_list_of_pubkeys_muting_user(
    session: AsyncNeoSession, pubkey: str, observer: str | None = None
) -> list[UserConnection]:
    return await _get_pubkeys_with_influence(
        session, pubkey, observer, relation="MUTES", direction="incoming"
    )


async def get_list_of_pubkeys_that_user_mutes(
    session: AsyncNeoSession, pubkey: str, observer: str | None = None
) -> list[UserConnection]:
    return await _get_pubkeys_with_influence(
        session, pubkey, observer, relation="MUTES", direction="outgoing"
    )


# Reports
async def get_list_of_pubkeys_reporting_user(
    session: AsyncNeoSession, pubkey: str, observer: str | None = None
) -> list[UserConnection]:
    return await _get_pubkeys_with_influence(
        session, pubkey, observer, relation="REPORTS", direction="incoming"
    )


async def get_list_of_pubkeys_that_user_reports(
    session: AsyncNeoSession, pubkey: str, observer: str | None = None
) -> list[UserConnection]:
    return await _get_pubkeys_with_influence(
        session, pubkey, observer, relation="REPORTS", direction="outgoing"
    )


# ----------------- Follows -----------------


# Number of users following a given pubkey
async def count_following_user(session: AsyncNeoSession, pubkey: str) -> int:
    query = """
    MATCH (:NostrUser)-[:FOLLOWS]->(user:NostrUser {pubkey: $pubkey})
    RETURN COUNT(*) AS count
    """

    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    return record["count"] if record else 0


# Number of other users a given pubkey follows. A self-follow doesn't count: the
# worker's reach excludes the observer, so it leaves nobody to score.
async def count_user_follows(session: AsyncNeoSession, pubkey: str) -> int:
    query = """
    MATCH (user:NostrUser {pubkey: $pubkey})-[:FOLLOWS]->(other:NostrUser)
    WHERE other <> user
    RETURN COUNT(*) AS count
    """

    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    return record["count"] if record else 0


# Which of the given pubkeys follow at least one other user (i.e. are schedulable).
async def pubkeys_following_someone(
    session: AsyncNeoSession, pubkeys: list[str]
) -> set[str]:
    if not pubkeys:
        return set()
    query = """
    MATCH (user:NostrUser)-[:FOLLOWS]->(other:NostrUser)
    WHERE user.pubkey IN $pubkeys AND other <> user
    RETURN DISTINCT user.pubkey AS pubkey
    """
    result = await session.run(timed(query), pubkeys=pubkeys)
    return {record["pubkey"] async for record in result}


# ----------------- Mutes -----------------


# Number of users muting a given pubkey
async def count_muting_user(session: AsyncNeoSession, pubkey: str) -> int:
    query = """
    MATCH (:NostrUser)-[:MUTES]->(user:NostrUser {pubkey: $pubkey})
    RETURN COUNT(*) AS count
    """

    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    return record["count"] if record else 0


# Number of users that a given pubkey mutes
async def count_user_mutes(session: AsyncNeoSession, pubkey: str) -> int:
    query = """
    MATCH (user:NostrUser {pubkey: $pubkey})-[:MUTES]->(:NostrUser)
    RETURN COUNT(*) AS count
    """

    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    return record["count"] if record else 0


# ----------------- Reports -----------------


# Number of users reporting a given pubkey
async def count_reporting_user(session: AsyncNeoSession, pubkey: str) -> int:
    query = """
    MATCH (:NostrUser)-[:REPORTS]->(user:NostrUser {pubkey: $pubkey})
    RETURN COUNT(*) AS count
    """

    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    return record["count"] if record else 0


# Number of users that a given pubkey reports
async def count_user_reports(session: AsyncNeoSession, pubkey: str) -> int:
    query = """
    MATCH (user:NostrUser {pubkey: $pubkey})-[:REPORTS]->(:NostrUser)
    RETURN COUNT(*) AS count
    """

    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    return record["count"] if record else 0


async def get_influence_for_observer(
    session: AsyncNeoSession, pubkey: str, observer_pubkey: str
) -> float | None:
    """
    The Observer's Influence for `pubkey`; None if it has no Scorecard.
    """
    scored = await scores_by_pubkey(observer_pubkey, [pubkey])
    return scored[pubkey].influence if pubkey in scored else None


async def get_qualifying_asserters_for_observer(
    session: AsyncNeoSession,
    pubkeys: list[str],
    observer_pubkey: str,
    min_influence: float,
) -> dict[str, float]:
    """Of `pubkeys`, those whose Influence in `observer_pubkey`'s web of trust
    clears `min_influence` (inclusive), mapped to their trust weight.

    The weight is the asserter's Influence quantized to the Rank quantum —
    `round(influence * 100) / 100`. Tapestry derives the same weight as
    `wot_rank_<pov> / 100` (`src/api/profile-tags/index.js:679`), and Rank is
    `round(Influence * 100)` (CONTEXT.md), so quantizing here is what makes the
    two implementations agree exactly rather than merely closely.

    One round trip for the whole set — the per-pubkey `get_influence_for_observer`
    would be N queries during a Trusted List run.

    A pubkey with no Scorecard for this observer is absent
    from the result: unscored is NOT treated as zero-and-below-threshold, it is
    simply not qualifying. Callers must not read an empty list as "everyone
    failed" without checking whether the observer has been scored at all.
    """
    if not pubkeys:
        return {}
    scored = await scores_by_pubkey(observer_pubkey, pubkeys)
    return {
        pk: round(float(score.influence) * 100) / 100
        for pk, score in scored.items()
        if score.influence is not None and score.influence >= min_influence
    }


# ----------------- overview / stats / paginated connections -----------------
#
# Notes on the Cypher patterns below:
# - Match pattern direction "in" = (other)-[:REL]->(user); "out" = (user)-[:REL]->(other).
# - Scores are never read here: Cypher answers "who", by `user_id`.
# - Never alias a value as `inf`, `infinity` or `nan`: Cypher reads those as the
#   float literals, so `WITH x AS inf` yields Infinity on every row.


def _scoped_match_pattern(rel_type: str, direction: str) -> str:
    """MATCH pattern assuming `user` is already bound in the surrounding scope
    (e.g. inside a `CALL (user)` subquery)."""
    if direction == "in":
        return f"(other:NostrUser)-[:{rel_type}]->(user)"
    return f"(user)-[:{rel_type}]->(other:NostrUser)"


_INFLUENCE_PREFIX = "influence_"


def _observer_of(influence_key: str) -> str:
    """The Observer pubkey behind an `influence_<observer>` key, the form callers still pass."""
    if not influence_key.startswith(_INFLUENCE_PREFIX):
        raise ValueError(f"not an influence key: {influence_key!r:.80}")
    return influence_key[len(_INFLUENCE_PREFIX) :]


class CountsAndInfluence(NamedTuple):
    """A subject's own influence plus its six connection counts."""

    influence: float | None
    following: int
    muting: int
    reporting: int
    followed_by: int
    muted_by: int
    reported_by: int


class SubjectOverview(NamedTuple):
    """What `/overview` needs about one subject, from one query — the counts
    plus everything the observer's verified line decides."""

    influence: float | None
    following: int
    muting: int
    reporting: int
    followed_by: int
    muted_by: int
    reported_by: int
    flagged_by_observer: bool
    flagged_count: int
    tier: str | None


# Shared by the lean and the full query so they can't drift. Single braces: both
# callers interpolate this into an f-string that has already doubled its own.
# Inbound: no label on the far end, so a hub's count is its stored degree.
_COUNT_BLOCKS = """
    CALL (user) { MATCH (user)-[:FOLLOWS]->(o:NostrUser)  RETURN count(o) AS following }
    CALL (user) { MATCH (user)-[:MUTES]->(o:NostrUser)    RETURN count(o) AS muting }
    CALL (user) { MATCH (user)-[:REPORTS]->(o:NostrUser)  RETURN count(o) AS reporting }
    WITH user, following, muting, reporting,
        COUNT { (user)<-[:FOLLOWS]-() } AS followed_by,
        COUNT { (user)<-[:MUTES]-() } AS muted_by,
        COUNT { (user)<-[:REPORTS]-() } AS reported_by"""

_COUNT_NAMES = (
    "following",
    "muting",
    "reporting",
    "followed_by",
    "muted_by",
    "reported_by",
)
_COUNTS = ", ".join(_COUNT_NAMES)
_INBOUND_RELATIONS = ("FOLLOWS", "MUTES", "REPORTS")
_NO_SUBJECT = SubjectOverview(
    influence=None,
    **dict.fromkeys(_COUNT_NAMES, 0),
    flagged_by_observer=False,
    flagged_count=0,
    tier=None,
)


def _counts(record) -> dict[str, int]:
    return {name: int(record[name] or 0) for name in _COUNT_NAMES}


async def get_counts_and_influence(
    session: AsyncNeoSession,
    pubkey: str,
    influence_key: str,
) -> CountsAndInfluence:
    """Influence + the six counts, and nothing the verified line touches.

    The lean half of `get_subject_overview`, for callers surfacing
    neither the flagged fields nor verified/tier — currently ORE-02. Skips the
    flagged DISTINCT scan over every inbound edge, and takes no line, so the
    caller needs no preset read. Need a line-driven field? Use the full query.
    """
    query = f"""
    MATCH (user:NostrUser {{pubkey: $pubkey}}){_COUNT_BLOCKS}
    RETURN {_COUNTS}
    """
    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    if not record:
        return CountsAndInfluence(None, 0, 0, 0, 0, 0, 0)
    scored = await scores_by_pubkey(_observer_of(influence_key), [pubkey])
    influence = scored[pubkey].influence if pubkey in scored else None
    return CountsAndInfluence(influence=influence, **_counts(record))


async def get_subject_overview(
    session: AsyncNeoSession,
    pubkey: str,
    influence_key: str,
    *,
    verified_line: float,
    reporter_cutoff: float,
) -> SubjectOverview:
    """One round-trip: the user's own influence and tier, plus the six counts,
    flagged_by_observer and a DISTINCT flagged_count across all relationships.

    The user's own tier uses the same predicates the section rows do, against
    the follower cutoff (`verified_line`) — the general trusted bar, since the
    subject isn't rating anyone here.

    "Flagged" is *not verified* (no stored influence, or `<= verified_line`: the
    complement of the strict `>` used everywhere else) AND reported by 2+ accounts
    above `reporter_cutoff`, counted live."""
    return await _subject_overview_from_scorecards(
        session,
        pubkey,
        _observer_of(influence_key),
        verified_line=verified_line,
        reporter_cutoff=reporter_cutoff,
    )


def _raters(rel_type: str, node: str) -> str:
    """Who rates `node` over `rel_type`: one map per rater, so a later read can
    carry more than the id (a report's reason, say). A rater without a User id
    has no score."""
    return f"[(rr:NostrUser)-[:{rel_type}]->({node}) | {{id: rr.user_id}}]"


def _reporter_ids(node: str) -> str:
    return _raters("REPORTS", node)


def _live_reporter_count(
    raters: list[dict],
    scored: dict[int, tuple[str, Score]],
    cutoff: float,
) -> int:
    """`_live_reporters` over Scorecards: raters strictly above the cutoff."""
    count = 0
    for rater in raters:
        uid = rater["id"]
        influence = scored[uid][1].influence if uid is not None else None
        if influence is not None and influence > cutoff:
            count += 1
    return count


def _ids(*lists: list[dict]) -> list[int]:
    return [r["id"] for raters in lists for r in raters if r["id"] is not None]


async def _subject_overview_from_scorecards(
    session: AsyncNeoSession,
    pubkey: str,
    observer: str,
    *,
    verified_line: float,
    reporter_cutoff: float,
) -> SubjectOverview:
    """`get_subject_overview`, graph first. Only a neighbour with
    2+ reporters can be flagged, so only those leave the graph."""
    query = f"""
    MATCH (user:NostrUser {{pubkey: $pubkey}}){_COUNT_BLOCKS}
    CALL (user) {{
        MATCH (other:NostrUser)-[:FOLLOWS|MUTES|REPORTS]-(user)
        WITH DISTINCT other
        WITH other, {_reporter_ids("other")} AS reporters
        WHERE size(reporters) >= 2
        RETURN collect({{id: other.user_id, reporters: reporters}}) AS candidates
    }}
    RETURN {_COUNTS}, candidates,
        {_reporter_ids("user")} AS own_reporters
    """
    result = await session.run(timed(query), pubkey=pubkey)
    record = await result.single()
    if not record:
        return _NO_SUBJECT
    candidates = record["candidates"]
    own_reporters = record["own_reporters"]
    scored = await scores_by_id(
        observer,
        _ids(candidates, own_reporters, *(c["reporters"] for c in candidates)),
    )
    own = await scores_by_pubkey(observer, [pubkey])
    influence = own[pubkey].influence if pubkey in own else None

    flagged_count = 0
    for candidate in candidates:
        uid = candidate["id"]
        other = scored[uid][1].influence if uid is not None else None
        live = _live_reporter_count(candidate["reporters"], scored, reporter_cutoff)
        if classify_tier(other, live, verified_line) == FLAGGED_TIER:
            flagged_count += 1
    tier = classify_tier(
        influence,
        _live_reporter_count(own_reporters, scored, reporter_cutoff),
        verified_line,
    )
    return SubjectOverview(
        influence=influence,
        **_counts(record),
        flagged_by_observer=tier == FLAGGED_TIER,
        flagged_count=flagged_count,
        tier=tier,
    )


class TrustSignalRow(NamedTuple):
    influence: float | None
    verified: bool
    flagged: bool


async def get_trust_signals_for_pubkeys(
    session: AsyncNeoSession,
    pubkeys: list[str],
    influence_key: str,
    *,
    verified_line: float,
    reporter_cutoff: float,
) -> dict[str, TrustSignalRow]:
    """`/overview`'s verdicts for many subjects in one UNWIND; unknown pubkeys unrated."""
    if not pubkeys:
        return {}
    return await _trust_signals_from_scorecards(
        session,
        pubkeys,
        _observer_of(influence_key),
        verified_line=verified_line,
        reporter_cutoff=reporter_cutoff,
    )


async def _trust_signals_from_scorecards(
    session: AsyncNeoSession,
    pubkeys: list[str],
    observer: str,
    *,
    verified_line: float,
    reporter_cutoff: float,
) -> dict[str, TrustSignalRow]:
    """`get_trust_signals_for_pubkeys`, graph first: the graph gives each
    subject's reporters, the Scorecard database every score."""
    result = await session.run(
        timed(f"""
        UNWIND $pubkeys AS pk
        MATCH (user:NostrUser {{pubkey: pk}})
        RETURN pk AS pubkey, {_reporter_ids("user")} AS reporters
        """),
        pubkeys=pubkeys,
    )
    reporters = {record["pubkey"]: record["reporters"] async for record in result}
    own = await scores_by_pubkey(observer, pubkeys)
    scored = await scores_by_id(observer, _ids(*reporters.values()))
    out = {}
    for pk in pubkeys:
        influence = own[pk].influence if pk in own else None
        live = _live_reporter_count(reporters.get(pk, []), scored, reporter_cutoff)
        out[pk] = TrustSignalRow(
            influence=influence,
            verified=influence is not None and influence > verified_line,
            flagged=classify_tier(influence, live, verified_line) == FLAGGED_TIER,
        )
    return out


# ----------------- graph first -----------------
#
# The graph says who is in a section: every member's User id in one collected
# list, and, for the few members anyone reports, their reporters' ids. The
# Scorecard database then tiers, filters, sorts and pages
# (`scorecard_repo.page_of_members` / `count_members`).

_NO_ID_PUBKEY = "CASE WHEN other.user_id IS NULL THEN other.pubkey END"


def _members_blocks(scan: str, suffix: str = "") -> str:
    """One pass over `scan`: every member's id (collect drops the nulls, so a
    node without an id lands in `no_id` by pubkey), and the reported members
    with their reporters' ids."""
    return f"""
    CALL (user) {{
        {scan}
        WITH other, EXISTS {{ (:NostrUser)-[:REPORTS]->(other) }} AS is_reported
        RETURN collect(other.user_id) AS ids{suffix},
            collect({_NO_ID_PUBKEY}) AS no_id{suffix},
            collect(CASE WHEN is_reported THEN {{
                id: other.user_id, pk: {_NO_ID_PUBKEY}, r: {_reporter_ids("other")}
            }} END) AS reported{suffix}
    }}"""


async def _members_from(
    observer: str, record, suffixes: list[str], reporter_cutoff: float
) -> list[Members]:
    """`Members` per section from a `_members_blocks` record, with each reported
    member's live reporter count worked out from its reporters' scores."""
    if record is None:
        return [Members([], [], {}) for _ in suffixes]
    scored = await scores_by_id(
        observer,
        {
            uid
            for suffix in suffixes
            for reported in record[f"reported{suffix}"]
            for uid in _ids(reported["r"])
        },
    )
    sections = []
    for suffix in suffixes:
        live: dict[int | str, int] = {}
        for reported in record[f"reported{suffix}"]:
            count = _live_reporter_count(reported["r"], scored, reporter_cutoff)
            if count:
                key = reported["id"] if reported["id"] is not None else reported["pk"]
                live[key] = count
        sections.append(Members(record[f"ids{suffix}"], record[f"no_id{suffix}"], live))
    return sections


async def _section_connections_from_scorecards(
    session: AsyncNeoSession,
    scan: str,
    pubkey: str,
    observer: str,
    limit: int,
    cursor_inf: float | None,
    cursor_pk: str | None,
    *,
    verified_cutoff: float | None,
    verified_line: float,
    reporter_cutoff: float,
    order: str,
    tier: str | None,
    with_total: bool,
) -> tuple[list[UserConnectionItem], tuple[float, str] | None, int | None]:
    result = await session.run(
        timed(f"""
        MATCH (user:NostrUser {{pubkey: $pubkey}}){_members_blocks(scan)}
        RETURN ids, no_id, reported
        """),
        pubkey=pubkey,
    )
    (members,) = await _members_from(
        observer, await result.single(), [""], reporter_cutoff
    )
    rows, total = await page_of_members(
        observer,
        members,
        verified_line=verified_line,
        order=order,
        limit=limit,
        cursor=(
            (cursor_inf, cursor_pk)
            if cursor_inf is not None and cursor_pk is not None
            else None
        ),
        tier=tier,
        verified_cutoff=verified_cutoff,
    )
    items = [
        UserConnectionItem(
            pubkey=row.pubkey,
            influence=row.influence,
            trusted_reporters=row.reporters,
            tier=row.tier,
        )
        for row in rows
    ]
    last_cursor = (
        (float(rows[-1].sort_inf), rows[-1].pubkey)
        if rows and len(rows) == limit
        else None
    )
    return items, last_cursor, total if with_total else None


async def get_paginated_section_connections(
    session: AsyncNeoSession,
    pubkey: str,
    influence_key: str,
    rel_type: str,
    direction: str,
    limit: int,
    cursor_inf: float | None,
    cursor_pk: str | None,
    # Keyword-only: two same-typed cutoffs are too easy to swap positionally,
    # and a swap is silently wrong rather than a TypeError. No defaults either —
    # forgetting them should fail, not serve DEFAULT's line to another observer.
    *,
    verified_cutoff: float,
    verified_line: float,
    reporter_cutoff: float,
    order: str = "desc",
    tier: str | None = None,
    verified_only: bool = False,
    with_total: bool = False,
) -> tuple[list[UserConnectionItem], tuple[float, str] | None, int | None]:
    """Cursor-paginated connection list ordered by (influence <order>, pubkey ASC),
    optionally filtered to a single tier and/or to verified subjects only.

    Two distinct bars. `verified_cutoff` is THIS section's cutoff
    (`cutoffs.for_kind`: muter for muted_by, reporter for reported_by, follower
    otherwise), strict `>`, and drives `verified_only`. `verified_line` is always
    the follower cutoff — the tier ladder's low/unverified boundary — and drives
    each row's `tier`. They differ for muted_by/reported_by, so a DEFAULT muter
    at 0.015 passes `verified_only` (clears 0.01) yet is tiered `low` (under
    0.02); collapsing them is what made muter counts disagree with the TA.

    `order` is "desc" (highest influence first) or "asc" (lowest first).
    When `with_total` is set, a second `CALL` subquery counts all matches for the
    same filter (cursor-independent) in the SAME round-trip.
    Returns (items, last_record_cursor_or_none, total_or_none).
    """
    scoped_pattern = _scoped_match_pattern(rel_type, direction)
    return await _section_connections_from_scorecards(
        session,
        f"MATCH {scoped_pattern}",
        pubkey,
        _observer_of(influence_key),
        limit,
        cursor_inf,
        cursor_pk,
        verified_cutoff=verified_cutoff if verified_only else None,
        verified_line=verified_line,
        reporter_cutoff=reporter_cutoff,
        order=order,
        tier=tier,
        with_total=with_total,
    )


async def get_paginated_flagged_connections(
    session: AsyncNeoSession,
    pubkey: str,
    influence_key: str,
    limit: int,
    cursor_inf: float | None,
    cursor_pk: str | None,
    *,
    verified_line: float,
    reporter_cutoff: float,
    order: str = "desc",
    with_total: bool = False,
) -> tuple[list[UserConnectionItem], tuple[float, str] | None, int | None]:
    """DISTINCT flagged users across any relationship to `pubkey`. A user is
    flagged when (from `pubkey`'s perspective) they are not verified — no stored
    influence, or at or below `verified_line`, the complement of the strict `>`
    used everywhere else — AND at least 2 reporters above `reporter_cutoff`
    report them, counted live.
    Cursor-paginated by (influence <order>, pubkey ASC). Same shape as
    get_paginated_section_connections so the client can reuse one item type.
    One pass yields both the page and the DISTINCT flagged total; `with_total`
    only decides whether the total is returned.
    Returns (items, last_record_cursor_or_none, total_or_none)."""
    return await _section_connections_from_scorecards(
        session,
        "MATCH (other:NostrUser)-[:FOLLOWS|MUTES|REPORTS]-(user)\n"
        "            WITH DISTINCT other",
        pubkey,
        _observer_of(influence_key),
        limit,
        cursor_inf,
        cursor_pk,
        verified_cutoff=None,
        verified_line=verified_line,
        reporter_cutoff=reporter_cutoff,
        order=order,
        tier=FLAGGED_TIER,
        with_total=with_total,
    )


_STATS_KINDS: list[tuple[str, str, str]] = [
    ("followed_by", "FOLLOWS", "in"),
    ("following", "FOLLOWS", "out"),
    ("muted_by", "MUTES", "in"),
    ("muting", "MUTES", "out"),
    ("reported_by", "REPORTS", "in"),
    ("reporting", "REPORTS", "out"),
]


async def get_all_section_stats(
    session: AsyncNeoSession,
    pubkey: str,
    influence_key: str,
    verified_cutoff_by_kind: dict[str, float],
    *,
    verified_line: float,
    reporter_cutoff: float,
) -> dict[str, ConnectionStats]:
    """Single-query version of get_section_stats covering all 6 relationships.
    ~20% faster than 6 parallel sessions on heavy accounts (1 round-trip).

    Each section's `verified` uses its own cutoff from `verified_cutoff_by_kind`,
    strict `>` to match GrapeRank. The tier buckets expand `_TIER_PREDICATES` —
    the same table `/connections?tier=…` filters on — so the two endpoints can't
    disagree about which subject sits in which bucket."""
    return await _section_stats_from_scorecards(
        session,
        pubkey,
        _observer_of(influence_key),
        verified_cutoff_by_kind,
        verified_line=verified_line,
        reporter_cutoff=reporter_cutoff,
    )


async def _members_of_every_section(
    session: AsyncNeoSession, pubkey: str, observer: str, reporter_cutoff: float
) -> list[Members] | None:
    """The six sections' members, in `_STATS_KINDS` order, from one round trip;
    None when the user has no node."""
    names = [name for name, _, _ in _STATS_KINDS]
    blocks = "".join(
        _members_blocks(
            f"MATCH {_scoped_match_pattern(rel_type, direction)}", f"_{name}"
        )
        for name, rel_type, direction in _STATS_KINDS
    )
    fields = ", ".join(
        f"{field}_{name}" for name in names for field in ("ids", "no_id", "reported")
    )
    result = await session.run(
        timed(f"MATCH (user:NostrUser {{pubkey: $pubkey}}){blocks}\nRETURN {fields}"),
        pubkey=pubkey,
    )
    record = await result.single()
    if record is None:
        return None
    return await _members_from(
        observer, record, [f"_{name}" for name in names], reporter_cutoff
    )


async def _section_stats_from_scorecards(
    session: AsyncNeoSession,
    pubkey: str,
    observer: str,
    verified_cutoff_by_kind: dict[str, float],
    *,
    verified_line: float,
    reporter_cutoff: float,
) -> dict[str, ConnectionStats]:
    names = [name for name, _, _ in _STATS_KINDS]
    sections = await _members_of_every_section(
        session, pubkey, observer, reporter_cutoff
    ) or [Members([], [], {}) for _ in names]
    counted = await count_members(
        observer,
        sections,
        [verified_cutoff_by_kind[name] for name in names],
        verified_line=verified_line,
    )
    return {
        name: ConnectionStats(
            total=total, verified=verified, tier_counts=ConnectionTierCounts(**tiers)
        )
        for name, (total, verified, tiers) in zip(names, counted)
    }


async def _graph_data_from_scorecards(
    session: AsyncNeoSession,
    pubkey: str,
    observer: str,
    *,
    reporter_cutoff: float,
) -> UserGraphData:
    """Unpaginated, so every member's pubkey and score is read."""
    names = [name for name, _, _ in _STATS_KINDS]
    sections = await _members_of_every_section(
        session, pubkey, observer, reporter_cutoff
    )
    if sections is None:
        return UserGraphData(influence=None, **{name: [] for name in names})
    scored = await scores_by_id(observer, {uid for m in sections for uid in m.ids})
    own = await scores_by_pubkey(observer, [pubkey])

    def rows(members: Members) -> list[UserConnection]:
        known = [
            UserConnection(
                pubkey=scored[uid][0],
                influence=scored[uid][1].influence,
                trusted_reporters=members.live.get(uid, 0),
            )
            for uid in members.ids
        ]
        unknown = [
            UserConnection(
                pubkey=pk, influence=None, trusted_reporters=members.live.get(pk, 0)
            )
            for pk in members.no_id
        ]
        return known + unknown

    return UserGraphData(
        influence=own[pubkey].influence if pubkey in own else None,
        **{name: rows(members) for name, members in zip(names, sections)},
    )


async def get_user_graph_data(
    session: AsyncNeoSession,
    pubkey: str,
    influence_key: str,
    *,
    reporter_cutoff: float,
) -> UserGraphData:
    """Single Cypher returning all 6 relationship lists (full, unpaginated) plus
    the user's own influence — used by /self and /user/{pubkey}. Row
    `trusted_reporters` is the live count above `reporter_cutoff`."""
    return await _graph_data_from_scorecards(
        session,
        pubkey,
        _observer_of(influence_key),
        reporter_cutoff=reporter_cutoff,
    )


# ============================================================================
# Open Ranking (ORE) helpers
# ============================================================================


async def batch_influence_for_pubkeys(
    session: AsyncNeoSession,
    pubkeys: list[str],
    observer_pubkey: str,
) -> dict[str, float | None]:
    """The Observer's Influence for every pubkey in `pubkeys`; None where it
    has no Scorecard. Used by ORE-03 (POST /rank/pubkeys).
    """
    if not pubkeys:
        return {}

    scored = await scores_by_pubkey(observer_pubkey, pubkeys)
    return {pk: scored[pk].influence if pk in scored else None for pk in pubkeys}


async def get_ta_observees_for_observer(
    session: AsyncNeoSession, observer_pubkey: str, cutoff: float
) -> set[str]:
    """Observees the publisher would assert a TA for: stored influence at or above
    the publish cutoff after the same 2-decimal rounding. One indexed range over
    the Observer's Scorecards; no graph read."""
    return {
        pubkey
        for pubkey, influence in await observees_at_or_above(
            observer_pubkey, cutoff - 0.01
        )
        if round(influence, 2) >= cutoff
    }


async def get_inbound_count(
    session: AsyncNeoSession, pubkey: str, relation: str
) -> int:
    """How many users have a `relation` edge into `pubkey`."""
    if relation not in _INBOUND_RELATIONS:
        raise ValueError(f"Unsupported relation: {relation}")
    result = await session.run(
        timed(f"""
        MATCH (user:NostrUser {{pubkey: $pubkey}})
        RETURN COUNT {{ (user)<-[:{relation}]-() }} AS total
        """),
        pubkey=pubkey,
    )
    record = await result.single()
    return int(record["total"]) if record else 0


async def get_top_inbound_by_influence(
    session: AsyncNeoSession,
    pubkey: str,
    observer_pubkey: str,
    relation: str,
    limit: int,
) -> list[UserConnection]:
    """Top `limit` users with an incoming `relation` edge into `pubkey`,
    sorted by the Observer's Influence DESC, pubkey ASC. Users with no
    Scorecard get sort value -1 (last).

    Used by ORE-06 (relation=FOLLOWS) and ORE-07 (relation=MUTES).
    """
    if relation not in _INBOUND_RELATIONS:
        raise ValueError(f"Unsupported relation: {relation}")

    result = await session.run(
        timed(f"""
        MATCH (other:NostrUser)-[:{relation}]->(user:NostrUser {{pubkey: $pubkey}})
        RETURN collect(other.user_id) AS ids, collect({_NO_ID_PUBKEY}) AS no_id
        """),
        pubkey=pubkey,
    )
    record = await result.single()
    rows, _ = await page_of_members(
        observer_pubkey,
        (
            Members(record["ids"], record["no_id"], {})
            if record
            else Members([], [], {})
        ),
        verified_line=0.0,
        order="desc",
        limit=int(limit),
    )
    return [UserConnection(pubkey=r.pubkey, influence=r.influence) for r in rows]


# Shortest paths


SHORTEST_PATHS_TIMEOUT_SECONDS = 5.0


class ShortestPathTimeout(Exception):
    """Neo4j killed the shortest-paths query at SHORTEST_PATHS_TIMEOUT_SECONDS."""


def _guard_max_hops(max_hops: int) -> None:
    # Interpolated into the pattern (Cypher can't parametrize the bound).
    if type(max_hops) is not int or not 1 <= max_hops <= 50:
        raise ValueError(f"max_hops must be an int in [1, 50], got {max_hops!r}")


async def _shortest_path_records(
    session: AsyncNeoSession, query: str, from_pubkey: str, to_pubkey: str
) -> list[Any]:
    try:
        result = await session.run(
            Query(query, timeout=SHORTEST_PATHS_TIMEOUT_SECONDS),
            from_pubkey=from_pubkey,
            to_pubkey=to_pubkey,
        )
        return [record async for record in result]
    except ClientError as e:
        if "TransactionTimedOut" in (e.code or ""):
            raise ShortestPathTimeout from e
        raise


async def get_all_shortest_follow_paths(
    session: AsyncNeoSession,
    from_pubkey: str,
    to_pubkey: str,
    max_hops: int,
) -> list[list[str]]:
    """Every shortest FOLLOWS Path as a list of pubkeys, ends included; [] when
    unreachable. Uncapped (ADR 0004); raises ShortestPathTimeout, never a
    partial set. Callers must not pass from == to.
    """
    _guard_max_hops(max_hops)
    query = f"""
    MATCH (a:NostrUser {{pubkey: $from_pubkey}}), (b:NostrUser {{pubkey: $to_pubkey}})
    MATCH p = allShortestPaths((a)-[:FOLLOWS*..{max_hops}]->(b))
    RETURN [n IN nodes(p) | n.pubkey] AS path
    """
    records = await _shortest_path_records(session, query, from_pubkey, to_pubkey)
    return [record["path"] for record in records]


async def get_shortest_follow_hops(
    session: AsyncNeoSession,
    from_pubkey: str,
    to_pubkey: str,
    max_hops: int,
) -> int | None:
    """Hops along one shortest FOLLOWS path, or None when unreachable. Stops at
    the first path found. Callers must not pass from == to.
    """
    _guard_max_hops(max_hops)
    query = f"""
    MATCH (a:NostrUser {{pubkey: $from_pubkey}}), (b:NostrUser {{pubkey: $to_pubkey}})
    MATCH p = shortestPath((a)-[:FOLLOWS*..{max_hops}]->(b))
    RETURN length(p) AS hops
    """
    records = await _shortest_path_records(session, query, from_pubkey, to_pubkey)
    return records[0]["hops"] if records else None


# ------------------------------ network alerts ------------------------------
#
# A network alert is a pubkey carrying more verified reports than its reach
# justifies. The bar scales with audience size so a large account isn't flagged
# by the same absolute report count as a small one:
#
#     N     = 4 + floor(verified_follower_count / 500)
#     alert = verified_reporter_count > N
#
# The work is split across three bounded queries rather than one big one,
# because the only expensive input is the verified follower count:
#
#   1. get_network_alert_candidates    — live reporter count, follower count
#                                        read off the node
#   2. count_above_cutoff_followers_capped — counts followers, capped; used for
#                                        any candidate with no stored count
#   3. count_verified_muters           — display-only, over final rows only
#
# Steady state is (1) + (3): `write_neo4j_results.py` persists
# `trusted_followers_<observer>`, so step (1) reads the count straight off the
# node. Step (2) is the fallback for any observer whose run carrying that
# property hasn't landed yet, and goes quiet as they backfill.
#
# Reverting the writer is NOT a clean fallback: the reader prefers the stored
# value and nothing deletes it, so written candidates would freeze at their last
# run rather than return to step (2). A revert has to remove the property too.
#
# Two things keep step (1) off a full label scan:
#
#   Anchoring. Candidates are reached *through* the REPORTS edge instead of by
#   scanning :NostrUser. Only a reported pubkey can clear N >= 4, and the
#   reported set is orders of magnitude smaller than the node count. (There is
#   no index that could help instead: the influence properties are
#   per-observer, so indexing them would mean one index per observer.)
#
#   Prefiltering. The floor term is non-negative, so N >= 4 for everyone and
#   `verified_reporter_count >= 5` is a superset of every possible alert. It
#   applies before any arithmetic without dropping a qualifying row.
#
# Retraction is fully live: the reporter count is counted off live REPORTS
# edges under the observer's reporter cutoff, not read from a stored property.
#
# Section membership uses the live (observer)-[:FOLLOWS]->(bob) edge, NOT
# `hops_<observer> = 1`. The edge is maintained by kind-3 ingest (seconds
# behind the user's follow list); `hops_` is only rewritten by a GrapeRank run,
# so it would keep alerting on people the observer already unfollowed. `hops_`
# is still returned for display, and remains the right input for a future
# "alert me about pubkeys X hops out" control.

# Grain of the threshold: one extra tolerated report per this many verified
# followers. Shared with the service so the two can't drift apart.
FOLLOWERS_PER_EXTRA_REPORT = 500

# Floor of the scaled threshold, before any follower allowance applies:
# N = BASE_REPORTER_THRESHOLD + floor(verified_followers / 500). It lives here
# rather than in the service because the candidate prefilter below is derived
# from it, and the two have to move together — the service's follower-count cap
# is `FOLLOWERS_PER_EXTRA_REPORT * (reporters - BASE_REPORTER_THRESHOLD)`, which
# a candidate under the prefilter would turn into a zero-or-negative Cypher
# LIMIT.
BASE_REPORTER_THRESHOLD = 4

# N is at least BASE_REPORTER_THRESHOLD for everyone, so a candidate at or below
# it cannot clear the threshold whatever its follower count turns out to be.
# Dropping those here is what keeps the arithmetic off the vast majority of
# reported pubkeys.
MIN_ALERT_REPORTERS = BASE_REPORTER_THRESHOLD + 1

# Ceiling on candidates pulled back from step (1). Far above any plausible
# real count — a backstop against a pathological graph, not a paging limit.
# Callers are expected to log when it bites rather than truncate silently.
MAX_ALERT_CANDIDATES = 5000


async def get_network_alert_candidates(
    session: AsyncNeoSession,
    observer_pubkey: str,
    influence_key: str,
    hops_key: str,
    trusted_followers_key: str,
    cutoff: float,
    *,
    reporter_cutoff: float,
    max_candidates: int = MAX_ALERT_CANDIDATES,
) -> list[dict]:
    """Pubkeys that could be network alerts, before the report threshold applies.

    Reachability is already decided here (directly followed, or above `cutoff`),
    but the threshold is NOT — it needs a verified follower count, and
    `stored_followers` comes back None when this observer has no GrapeRank run
    carrying `trusted_followers_<observer>` yet. The caller resolves those.

    Touches no follower or muter edges; the reporter count is live, over
    REPORTS edges from raters above `reporter_cutoff`.
    """
    return await _alert_candidates_from_scorecards(
        session,
        observer_pubkey,
        cutoff,
        reporter_cutoff=reporter_cutoff,
        max_candidates=int(max_candidates),
    )


async def _alert_candidates_from_scorecards(
    session: AsyncNeoSession,
    observer: str,
    cutoff: float,
    *,
    reporter_cutoff: float,
    max_candidates: int,
) -> list[dict]:
    """`get_network_alert_candidates`, graph first. A live count can't exceed
    the number of reporters, so only users with enough reporters leave the graph."""
    result = await session.run(
        timed(f"""
        MATCH (observer:NostrUser {{pubkey: $observer_pubkey}})
        CALL (observer) {{
            MATCH (:NostrUser)-[:REPORTS]->(bob:NostrUser)
            WITH DISTINCT observer, bob
            WHERE bob <> observer
            WITH observer, bob, {_reporter_ids("bob")} AS reporters
            WHERE size(reporters) >= $min_reporters
            RETURN collect({{
                id: bob.user_id,
                pk: CASE WHEN bob.user_id IS NULL THEN bob.pubkey END,
                reporters: reporters,
                is_direct: EXISTS {{ (observer)-[:FOLLOWS]->(bob) }}
            }}) AS candidates
        }}
        RETURN candidates
        """),
        observer_pubkey=observer,
        min_reporters=MIN_ALERT_REPORTERS,
    )
    record = await result.single()
    candidates = record["candidates"] if record else []
    scored = await scores_by_id(
        observer, _ids(candidates, *(c["reporters"] for c in candidates))
    )
    rows = []
    for candidate in candidates:
        live = _live_reporter_count(candidate["reporters"], scored, reporter_cutoff)
        if live < MIN_ALERT_REPORTERS:
            continue
        uid = candidate["id"]
        pubkey, score = (candidate["pk"], NO_SCORE) if uid is None else scored[uid]
        if not candidate["is_direct"] and not (
            score.influence is not None and score.influence > cutoff
        ):
            continue
        rows.append(
            {
                "pubkey": pubkey,
                "verified_reporters": live,
                "stored_followers": score.verified_followers,
                "influence": score.influence,
                "hops": score.hops,
                "is_direct": candidate["is_direct"],
            }
        )
    return rows[:max_candidates]


async def _live_counts_from_scorecards(
    session: AsyncNeoSession,
    rel_type: str,
    pubkeys: list[str],
    observer: str,
    cutoff: float,
) -> dict[str, int]:
    """Per pubkey, how many of its `rel_type` raters sit strictly above
    `cutoff`: the graph returns the raters, the Scorecard database says which
    are above the line. A pubkey with no node is left out."""
    result = await session.run(
        timed(f"""
        UNWIND $pubkeys AS pk
        MATCH (bob:NostrUser {{pubkey: pk}})
        RETURN pk AS pubkey, {_raters(rel_type, "bob")} AS raters
        """),
        pubkeys=pubkeys,
    )
    raters = {record["pubkey"]: record["raters"] async for record in result}
    above = await ids_above(observer, _ids(*raters.values()), cutoff)
    return {
        pubkey: sum(1 for uid in _ids(rated_by) if uid in above)
        for pubkey, rated_by in raters.items()
    }


async def count_above_cutoff_followers_capped(
    session: AsyncNeoSession,
    pubkeys: list[str],
    influence_key: str,
    cutoff: float,
    cap: int,
) -> dict[str, int]:
    """Above-cutoff follower counts, each stopping at `cap`.

    Fallback for candidates with no stored `trusted_followers_<observer>`.

    The observer counts as a follower here, matching
    `GrapeRankAlgorithm.countTrustedRaters` and so the stored value. Excluding
    them would need the same filter in the Java, which also feeds the
    `followers` tag on every published kind-30382 — a protocol-visible change
    for a ±1 that can only move N at an exact multiple of
    FOLLOWERS_PER_EXTRA_REPORT.

    `cap` is what makes this safe to run on a huge account. A row can only clear
    the threshold when its verified follower count is below
    `FOLLOWERS_PER_EXTRA_REPORT * (verified_reporters - BASE_REPORTER_THRESHOLD)`,
    so counting past that point cannot change any decision. Pass that value as
    `cap` and read the result as: **count < cap → exact count, row passes;
    count == cap → the true count is at least `cap`, row fails.** A row that
    survives therefore always carries a real number, never a truncated one.

    Caveat worth knowing: `cap` bounds the above-cutoff followers *collected*,
    not the follower edges *scanned*. An account with many followers but few
    above the cutoff never reaches the cap and still costs a full traversal of
    its follower edges. The cap helps most where the risk is highest (accounts
    with a large trusted following) and never hurts.

    Cypher forbids a LIMIT that varies per row, so callers bucket pubkeys by
    identical `cap` and call this once per bucket.
    """
    if not pubkeys:
        return {}
    # The cap bounded what Neo4j collected; here it only keeps the meaning
    # of the result (a count at the cap is "at least the cap").
    counts = await _live_counts_from_scorecards(
        session, "FOLLOWS", pubkeys, _observer_of(influence_key), cutoff
    )
    return {pubkey: min(count, int(cap)) for pubkey, count in counts.items()}


async def count_verified_muters(
    session: AsyncNeoSession,
    pubkeys: list[str],
    influence_key: str,
    verified_threshold: float,
) -> dict[str, int]:
    """Above-threshold muter counts, keyed by pubkey.

    Display-only — GrapeRank computes `trusted_muters` but doesn't persist it to
    Neo4j, so there is nothing stored to read. Never part of the filter, so
    callers run it last, over the already-limited result rows.
    """
    if not pubkeys:
        return {}
    return await _live_counts_from_scorecards(
        session, "MUTES", pubkeys, _observer_of(influence_key), verified_threshold
    )


# The edges a user's own events write: kind 3, 10000, 1984 and 10040.
OUTGOING_RATING_RELATIONSHIPS = ("FOLLOWS", "MUTES", "REPORTS", "DESIGNATES")


async def delete_outgoing_ratings(
    session: AsyncNeoSession, pubkey: str
) -> dict[str, list[str]]:
    """Delete the user's outgoing FOLLOWS / MUTES / REPORTS / DESIGNATES edges;
    the targets, by relationship type."""

    async def work(tx: AsyncManagedTransaction) -> dict[str, list[str]]:
        result = await tx.run(
            """
            MATCH (:NostrUser {pubkey: $pubkey})-[r:FOLLOWS|MUTES|REPORTS|DESIGNATES]->(t:NostrUser)
            WITH r, type(r) AS kind, t.pubkey AS target
            DELETE r
            RETURN kind, collect(target) AS targets
            """,
            pubkey=pubkey,
        )
        return {record["kind"]: list(record["targets"]) async for record in result}

    return await session.execute_write(work)


async def count_nodes_without_user_id(session) -> tuple[int, int]:
    """(nodes that should have a `user_id` and do not, nodes that cannot have one
    because their pubkey is not 64-char lowercase hex). Reads `user_id` on every
    node, `pubkey` only on those without one."""
    result = await session.run(timed("""
        MATCH (u:NostrUser) WHERE u.user_id IS NULL
        WITH u.pubkey IS NOT NULL AND u.pubkey =~ '[0-9a-f]{64}' AS well_formed
        RETURN sum(CASE WHEN well_formed THEN 1 ELSE 0 END) AS missing,
               sum(CASE WHEN well_formed THEN 0 ELSE 1 END) AS malformed
        """))
    record = await result.single()
    return record["missing"], record["malformed"]
