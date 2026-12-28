"""`/blocked`: which accounts our services don't show, for the UI to leave out
(`app/services/blocked_service.py`). Answers yes or no for the accounts asked
about, never why, and there is no list of them to read."""

from fastapi import APIRouter, Depends, HTTPException, Response

from app.routers.open_ranking.common import enforce_batch_size
from app.schemas.request_body_schemas import CheckBlockedBody
from app.schemas.request_response_schemas import (
    GetBlockedPrefixesResponse,
    GetBlockedStatusesResponse,
)
from app.schemas.schemas import BlockedPrefixesData, BlockedStatus, BlockedStatusesData
from app.services.blocked_service import PREFIX_LENGTH, blocked_prefixes, check_blocked
from app.services.compromised_service import parse_pubkey
from app.utils.rate_limiting.rate_limiting import RateLimitPolicy, rate_limit

# A client asks only about accounts whose prefix matches, a handful a page. Small
# and throttled so that finding the blocked accounts by asking about everyone is slow.
MAX_BLOCKED_CHECK = 50
rate_limit_check_blocked = rate_limit(
    RateLimitPolicy(key_prefix="blocked_check", limit=60, window_seconds=60)
)

router = APIRouter()


@router.get(
    path="/prefixes",
    summary="The starts of the blocked pubkeys",
    description=(
        "An account whose hex pubkey starts with none of these is not blocked. One "
        "that does probably isn't either: ask `POST /blocked`."
    ),
)
async def get_blocked_prefixes_endpoint(
    response: Response,
) -> GetBlockedPrefixesResponse:
    response.headers["Cache-Control"] = "public, max-age=60"
    return GetBlockedPrefixesResponse(
        data=BlockedPrefixesData(
            prefix_length=PREFIX_LENGTH, prefixes=await blocked_prefixes()
        )
    )


@router.post(
    path="",
    dependencies=[Depends(rate_limit_check_blocked)],
    summary="Whether each of a few accounts is blocked",
    description=(
        "One result per pubkey, in the order sent; at most 50, and 60 requests a "
        "minute."
    ),
)
async def check_blocked_endpoint(body: CheckBlockedBody) -> GetBlockedStatusesResponse:
    enforce_batch_size(len(body.pubkeys), MAX_BLOCKED_CHECK)
    try:
        pubkeys = [parse_pubkey(pk) for pk in body.pubkeys]
    except ValueError:
        raise HTTPException(status_code=422, detail="Not a pubkey (npub or hex).")
    results = [
        BlockedStatus(pubkey=pk, blocked=blocked)
        for pk, blocked in await check_blocked(pubkeys)
    ]
    return GetBlockedStatusesResponse(data=BlockedStatusesData(results=results))
