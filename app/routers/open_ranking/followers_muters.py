"""ORE-06 (POST /followers) and ORE-07 (POST /muters).

Both endpoints return the top-ranked inbound connections (FOLLOWS or MUTES
edges) for a target pubkey, sorted by the observer's Influence DESC.
"""

from __future__ import annotations

import math

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import get_db
from app.neo4j_db.driver import driver as neo4j_driver
from app.repos.user_repo import get_inbound_count, get_top_inbound_by_influence
from app.routers.open_ranking.availability import ensure_pov_available
from app.routers.open_ranking.capabilities import resolve_algorithm
from app.routers.open_ranking.common import (
    TTL_HINTS,
    validate_positive_limit,
    validate_pubkey,
)
from app.routers.open_ranking.schemas import (
    FollowersOrMutersRequest,
    FollowersOrMutersResponse,
    RankResult,
    ore_responses,
)
from app.utils.auth.nwt import optional_nwt_signer

router = APIRouter()


DEFAULT_LIMIT = 100  # sensible default per ORE-06/07


def _safe_rank(value) -> float:
    if value is None:
        return 0.0
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(f) or math.isinf(f):
        return 0.0
    return f


async def _top_inbound_response(
    endpoint: str,
    relation: str,
    req: FollowersOrMutersRequest,
    signer: str | None,
    db: AsyncDBSession,
) -> FollowersOrMutersResponse:
    pubkey = validate_pubkey(req.pubkey, "pubkey")
    pov = validate_pubkey(req.pov, "pov") if req.pov else None
    limit = validate_positive_limit(req.limit) or DEFAULT_LIMIT

    algo_id, observer = resolve_algorithm(
        endpoint, req.algorithm, pov, forced_observer=signer
    )
    await ensure_pov_available(db, endpoint, algo_id, observer)

    async with neo4j_driver.session() as session:
        top = await get_top_inbound_by_influence(
            session, pubkey, observer, relation, limit
        )
        total = await get_inbound_count(session, pubkey, relation)

    results = [
        RankResult(pubkey=conn.pubkey, rank=_safe_rank(conn.influence)) for conn in top
    ]

    return FollowersOrMutersResponse(
        results=results,
        total=total,
        ttl=TTL_HINTS[endpoint],
    )


@router.post(
    "/followers",
    response_model=FollowersOrMutersResponse,
    summary="ORE-06: top-ranked followers of a pubkey",
    responses=ore_responses(),
)
async def followers(
    req: FollowersOrMutersRequest,
    signer: str | None = Depends(optional_nwt_signer),
    db: AsyncDBSession = Depends(get_db),
) -> FollowersOrMutersResponse:
    return await _top_inbound_response(
        endpoint="/followers",
        relation="FOLLOWS",
        req=req,
        signer=signer,
        db=db,
    )


@router.post(
    "/muters",
    response_model=FollowersOrMutersResponse,
    summary="ORE-07: top-ranked muters of a pubkey",
    responses=ore_responses(),
)
async def muters(
    req: FollowersOrMutersRequest,
    signer: str | None = Depends(optional_nwt_signer),
    db: AsyncDBSession = Depends(get_db),
) -> FollowersOrMutersResponse:
    return await _top_inbound_response(
        endpoint="/muters",
        relation="MUTES",
        req=req,
        signer=signer,
        db=db,
    )
