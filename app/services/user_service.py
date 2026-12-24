import asyncio
import base64
import binascii
import json
import math
from datetime import datetime, timedelta
from typing import Literal, NamedTuple

from fastapi import HTTPException, status
from nostr_sdk import Keys
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings

# Tier boundaries match the FE (high ≥ 0.5, trusted ≥ 0.2, neutral ≥ 0.07).
# The verified line separating "low" from "unverified" is preset-driven on all
# three read endpoints — see app.services.verified_cutoffs.
# Re-export so existing call sites that import from user_service keep working.
# Canonical source: app.core.tier_thresholds.
from app.core.tier_thresholds import (  # noqa: E402,F401
    DEFAULT_VERIFIED_THRESHOLD,
    TIER_HIGH,
    TIER_MEDIUM,
    TIER_MEDIUM_HIGH,
)
from app.db_models import BrainstormNsec, BrainstormRequestStatus
from app.neo4j_db.driver import driver as neo4j_driver
from app.repos.brainstorm_nsec import select_brainstorm_nsec_history_fields_on_db
from app.repos.brainstorm_request_repo import (
    count_brainstorm_requests_with_priority_over_one_on_db,
    select_latest_blocking_manual_request_at_on_db,
    select_latest_brainstorm_request_on_db,
)
from app.repos.scorecard_repo import observee_pubkeys_at_or_above, observer_written_at
from app.repos.user_repo import (
    CountsAndInfluence,
    SubjectOverview,
    get_all_section_stats,
    get_counts_and_influence,
    get_paginated_flagged_connections,
    get_paginated_section_connections,
    get_subject_overview,
    get_trust_signals_for_pubkeys,
)
from app.repos.user_repo import get_user_graph_data as _repo_get_user_graph_data
from app.schemas.schemas import (
    BrainstormRequestInstance,
    PaginatedUserConnections,
    TrustSignal,
    UserConnectionCounts,
    UserConnectionItem,
    UserGraphData,
    UserHistoryInstance,
    UserOverviewData,
    UserSectionsStats,
)
from app.services.brainstorm_request_service import (
    brainstorm_request_db_obj_to_schema_converter,
)
from app.services.compromised_authors import compromised_authors
from app.services.house_answers import answer_for
from app.services.verified_cutoffs import VerifiedCutoffs
from app.utils.datetimes import utc_now
from app.utils.neo4j_values import safe_float

MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50

ConnectionKind = Literal[
    "followed_by",
    "following",
    "muted_by",
    "muting",
    "reported_by",
    "reporting",
    # Virtual kind: DISTINCT flagged users across any relationship.
    "flagged",
]

# (relationship_type, direction). direction "in" = other -[r]-> user, "out" = user -[r]-> other.
_KIND_TO_REL: dict[ConnectionKind, tuple[str, str]] = {
    "followed_by": ("FOLLOWS", "in"),
    "following": ("FOLLOWS", "out"),
    "muted_by": ("MUTES", "in"),
    "muting": ("MUTES", "out"),
    "reported_by": ("REPORTS", "in"),
    "reporting": ("REPORTS", "out"),
}


def _encode_cursor(sort_inf: float, pubkey: str) -> str:
    return base64.urlsafe_b64encode(
        json.dumps({"i": sort_inf, "p": pubkey}).encode()
    ).decode()


def _decode_cursor(cursor: str) -> tuple[float, str]:
    payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    return float(payload["i"]), str(payload["p"])


async def _subject_overview(
    pubkey: str,
    observer: str,
    *,
    verified_line: float,
    reporter_cutoff: float,
    with_flagged_count: bool,
) -> SubjectOverview:
    async with neo4j_driver.session() as session:
        overview = await get_subject_overview(
            session,
            pubkey,
            observer,
            verified_line=verified_line,
            reporter_cutoff=reporter_cutoff,
            with_flagged_count=with_flagged_count,
        )
    return overview._replace(influence=safe_float(overview.influence))


async def _counts_and_influence(
    pubkey: str,
    observer: str,
) -> CountsAndInfluence:
    async with neo4j_driver.session() as session:
        counts = await get_counts_and_influence(session, pubkey, observer)
    return counts._replace(influence=safe_float(counts.influence))


def brainstorm_nsec_db_obj_to_user_history_schema_converter(
    brainstorm_nsec_db_obj: BrainstormNsec,
) -> UserHistoryInstance:
    brainstorm_request_obj = UserHistoryInstance(
        pubkey=brainstorm_nsec_db_obj.pubkey,
        ta_pubkey=Keys.parse(secret_key=brainstorm_nsec_db_obj.nsec)
        .public_key()
        .to_hex(),
        last_time_calculated_graperank=brainstorm_nsec_db_obj.last_time_calculated_graperank,
        last_time_triggered_graperank=brainstorm_nsec_db_obj.last_time_triggered_graperank,
        created_at=brainstorm_nsec_db_obj.created_at,
        updated_at=brainstorm_nsec_db_obj.updated_at,
    )

    return brainstorm_request_obj


async def get_own_latest_graperank(
    db: AsyncDBSession, pubkey: str
) -> BrainstormRequestInstance | None:
    db_obj = await select_latest_brainstorm_request_on_db(db, pubkey)
    if not db_obj:
        return None

    how_many_others_with_priority = (
        0
        if db_obj.status != BrainstormRequestStatus.WAITING.value
        else await count_brainstorm_requests_with_priority_over_one_on_db(
            db, db_obj.private_id
        )
    )

    return brainstorm_request_db_obj_to_schema_converter(
        brainstorm_request_db_obj=db_obj,
        how_many_others_with_priority=how_many_others_with_priority,
    )


async def enforce_graperank_trigger_block(db: AsyncDBSession, pubkey: str) -> None:
    if not settings.block_frequent_graperank_requests:
        return
    latest_at = await select_latest_blocking_manual_request_at_on_db(db, pubkey)
    if latest_at and latest_at > utc_now() - timedelta(
        minutes=settings.block_frequent_graperank_requests_minutes
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The last triggered Graperank was too recent",
        )


async def get_user_graph_data(
    pubkey: str,
    observer: str | None = None,
    *,
    reporter_cutoff: float,
) -> UserGraphData:
    observer = observer or pubkey
    async with neo4j_driver.session() as session:
        return await _repo_get_user_graph_data(
            session, pubkey, observer, reporter_cutoff=reporter_cutoff
        )


async def get_user_history_data(db: AsyncDBSession, pubkey: str) -> UserHistoryInstance:
    brainstorm_nsec_db_obj = await select_brainstorm_nsec_history_fields_on_db(
        db, pubkey
    )
    return brainstorm_nsec_db_obj_to_user_history_schema_converter(
        brainstorm_nsec_db_obj=brainstorm_nsec_db_obj,
    )


async def get_user_overview(
    pubkey: str,
    *,
    verified_line: float,
    reporter_cutoff: float,
    observer: str | None = None,
    with_flagged_count: bool = True,
) -> UserOverviewData:
    """The preset cutoffs decide the flagged fields and the subject's `tier`.
    `flagged_count` reads the subject's whole neighbourhood: a caller that won't
    show it leaves it out, and it comes back None."""
    observer = observer or pubkey

    subject, compromised = await asyncio.gather(
        answer_for(
            observer,
            pubkey,
            ("overview", verified_line, reporter_cutoff, with_flagged_count),
            lambda: _subject_overview(
                pubkey,
                observer,
                verified_line=verified_line,
                reporter_cutoff=reporter_cutoff,
                with_flagged_count=with_flagged_count,
            ),
        ),
        compromised_authors(),
    )
    return UserOverviewData(
        pubkey=pubkey,
        compromised=pubkey in compromised,
        influence=subject.influence,
        tier=subject.tier,
        flagged_by_observer=subject.flagged_by_observer,
        flagged_count=subject.flagged_count,
        counts=UserConnectionCounts(
            followed_by=subject.followed_by,
            following=subject.following,
            muted_by=subject.muted_by,
            muting=subject.muting,
            reported_by=subject.reported_by,
            reporting=subject.reporting,
        ),
    )


async def get_trust_signals(
    pubkeys: list[str],
    observer: str,
    *,
    verified_line: float,
    reporter_cutoff: float,
) -> list[TrustSignal]:
    """Trust signals for many subjects, deduped, in input order."""
    unique = list(dict.fromkeys(pubkeys))
    async with neo4j_driver.session() as session:
        rows = await get_trust_signals_for_pubkeys(
            session,
            unique,
            observer,
            verified_line=verified_line,
            reporter_cutoff=reporter_cutoff,
        )
    return [
        TrustSignal(
            pubkey=pk,
            influence=safe_float(rows[pk].influence),
            verified=rows[pk].verified,
            flagged=rows[pk].flagged,
        )
        for pk in unique
    ]


class UserRankAndCounts(NamedTuple):
    influence: float | None
    counts: UserConnectionCounts


async def get_user_rank_and_counts(
    pubkey: str,
    observer: str | None = None,
) -> UserRankAndCounts:
    """`/overview` minus everything the observer's verified line decides.

    Just a rank and the six raw counts — currently ORE-02. No line means no
    preset read and no line to get wrong, and it reads no
    reporters. Need verified / tier / flagged? Use `get_user_overview`.
    """
    observer = observer or pubkey

    subject = await _counts_and_influence(pubkey, observer)

    return UserRankAndCounts(
        influence=subject.influence,
        counts=UserConnectionCounts(
            followed_by=subject.followed_by,
            following=subject.following,
            muted_by=subject.muted_by,
            muting=subject.muting,
            reported_by=subject.reported_by,
            reporting=subject.reporting,
        ),
    )


async def get_user_stats(
    pubkey: str,
    cutoffs: VerifiedCutoffs,
    observer: str | None = None,
) -> UserSectionsStats:
    observer = observer or pubkey
    return await answer_for(
        observer, pubkey, ("stats", cutoffs), lambda: _stats(pubkey, cutoffs, observer)
    )


async def _stats(
    pubkey: str, cutoffs: VerifiedCutoffs, observer: str
) -> UserSectionsStats:
    async with neo4j_driver.session() as session:
        stats_by_kind = await get_all_section_stats(
            session,
            pubkey,
            observer,
            cutoffs.as_kind_map(),
            verified_line=cutoffs.verified_line,
            reporter_cutoff=cutoffs.reporter,
        )
    return UserSectionsStats(**stats_by_kind)


async def get_user_connections(
    pubkey: str,
    cutoffs: VerifiedCutoffs,
    observer: str | None = None,
    kind: ConnectionKind = "following",
    limit: int = DEFAULT_PAGE_SIZE,
    cursor: str | None = None,
    order: str = "desc",
    tier: str | None = None,
    verified_only: bool = False,
    with_total: bool = False,
) -> PaginatedUserConnections:
    """`cutoffs` comes from the observer's saved preset, exactly as for /stats:
    `verified_only` filters on this section's own cutoff, and the tier buckets
    fall through the follower cutoff."""
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    observer = observer or pubkey

    cursor_inf, cursor_pk = (None, None)
    if cursor:
        try:
            cursor_inf, cursor_pk = _decode_cursor(cursor)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError, binascii.Error):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="invalid cursor",
            )

    return await answer_for(
        observer,
        pubkey,
        (
            *("connections", cutoffs, kind, limit, cursor_inf, cursor_pk),
            *(order, tier, verified_only, with_total),
        ),
        lambda: _connections(
            pubkey,
            cutoffs,
            observer,
            kind,
            limit,
            cursor_inf,
            cursor_pk,
            order=order,
            tier=tier,
            verified_only=verified_only,
            with_total=with_total,
        ),
    )


async def _connections(
    pubkey: str,
    cutoffs: VerifiedCutoffs,
    observer: str,
    kind: ConnectionKind,
    limit: int,
    cursor_inf: float | None,
    cursor_pk: str | None,
    *,
    order: str,
    tier: str | None,
    verified_only: bool,
    with_total: bool,
) -> PaginatedUserConnections:
    if kind == "flagged":
        # Virtual kind: DISTINCT flagged users across any relationship type.
        # Ignores `tier` and `verified_only` — the flagged predicate is fixed,
        # and every flagged user is unverified by definition. Page + (optional)
        # total in one query / one session.
        async with neo4j_driver.session() as session:
            items, last_cursor, total = await get_paginated_flagged_connections(
                session,
                pubkey=pubkey,
                observer=observer,
                verified_line=cutoffs.verified_line,
                reporter_cutoff=cutoffs.reporter,
                limit=limit,
                cursor_inf=cursor_inf,
                cursor_pk=cursor_pk,
                order=order,
                with_total=with_total,
            )
    else:
        rel_type, direction = _KIND_TO_REL[kind]
        async with neo4j_driver.session() as session:
            items, last_cursor, total = await get_paginated_section_connections(
                session,
                pubkey=pubkey,
                observer=observer,
                rel_type=rel_type,
                direction=direction,
                limit=limit,
                cursor_inf=cursor_inf,
                cursor_pk=cursor_pk,
                order=order,
                tier=tier,
                verified_cutoff=cutoffs.for_kind(kind),
                verified_line=cutoffs.verified_line,
                reporter_cutoff=cutoffs.reporter,
                verified_only=verified_only,
                with_total=with_total,
            )

    # Sanitize NaN/Inf floats post-query for safe JSON encoding.
    items = [
        UserConnectionItem(
            pubkey=it.pubkey,
            influence=safe_float(it.influence),
            trusted_reporters=it.trusted_reporters,
            tier=it.tier,
        )
        for it in items
    ]

    next_cursor: str | None = None
    if last_cursor is not None:
        last_sort_inf = safe_float(last_cursor[0])
        if last_sort_inf is not None:
            next_cursor = _encode_cursor(last_sort_inf, last_cursor[1])

    return PaginatedUserConnections(items=items, next_cursor=next_cursor, total=total)


async def get_whitelisted_pubkeys_of_observer(
    db: AsyncDBSession, pubkey: str, threshold: float = 0.02
) -> list[str]:
    """The Observer's Valid users at or above `threshold`, in pubkey order.

    There is no stored snapshot: the list is the Observer's Scorecards,
    filtered the way the snapshot was built (Influence rounded to two decimals,
    at or above the validity cutoff)."""
    line = max(threshold, settings.cutoff_of_valid_graperank_scores)
    return sorted(await observee_pubkeys_at_or_above(pubkey, rounding_floor(line)))


def rounding_floor(line: float) -> float:
    """The smallest float that Python rounds to two decimals at or above `line`.

    Lets SQL compare stored Influence as is: Postgres rounds a half up, Python
    to even on the float's own value, and the snapshot was rounded by Python."""
    below, at = line - 0.01, line + 0.01
    while math.nextafter(below, math.inf) < at:
        middle = below + (at - below) / 2
        if round(middle, 2) >= line:
            at = middle
        else:
            below = middle
    return at


async def whitelist_updated_at(db: AsyncDBSession, pubkey: str) -> datetime | None:
    """When the Observer's whitelist last changed; None if it has none."""
    return await observer_written_at(pubkey)
