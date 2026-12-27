"""`/labels`: what readers are told an account is, and how it asks for a review
(`app/services/label_service.py`). With LABELS_PUBLIC off it answers 404, which tells a client
to stop asking.
"""

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.config import settings
from app.routers.open_ranking.common import enforce_batch_size
from app.schemas.label_schemas import (
    AppealBody,
    AppealData,
    AppealResponse,
    CheckLabelsBody,
    GetLabelStatusesResponse,
    LabelStatusesData,
)
from app.services.compromised_service import parse_pubkey
from app.services.label_service import appeal, check_labels
from app.utils.api_validators import verify_token
from app.utils.rate_limiting.rate_limiting import RateLimitPolicy, rate_limit

MAX_LABELS_CHECK = 100
rate_limit_check_labels = rate_limit(
    RateLimitPolicy(key_prefix="labels_check", limit=240, window_seconds=60)
)
rate_limit_appeal = rate_limit(
    RateLimitPolicy(key_prefix="labels_appeal", limit=5, window_seconds=3600)
)

router = APIRouter()


@router.post(
    path="",
    dependencies=[Depends(rate_limit_check_labels)],
    summary="Whether readers should be warned about each of these accounts",
    description=(
        "One result per pubkey, in the order sent; at most 100. `label` is `scam`, "
        "`impersonation` (with `copies`, the account it copies, if known) or null; "
        "`bot` says the account is automated, which is no warning."
    ),
)
async def check_labels_endpoint(body: CheckLabelsBody) -> GetLabelStatusesResponse:
    if not settings.labels_public:
        raise HTTPException(status_code=404, detail="Not Found")
    enforce_batch_size(len(body.pubkeys), MAX_LABELS_CHECK)
    try:
        pubkeys = [parse_pubkey(pk) for pk in body.pubkeys]
    except ValueError:
        raise HTTPException(status_code=422, detail="Not a pubkey (npub or hex).")
    return GetLabelStatusesResponse(
        data=LabelStatusesData(results=await check_labels(pubkeys))
    )


@router.post(
    path="/appeal",
    dependencies=[Depends(verify_token), Depends(rate_limit_appeal)],
    summary="Ask for a review of your own account's label",
    description="404 when your account has none. The label stands until it is reviewed.",
)
async def appeal_endpoint(body: AppealBody, request: Request) -> AppealResponse:
    if not await appeal(request.state.jwt_data.nostr_pubkey, body.text):
        raise HTTPException(status_code=404, detail="Your account has no label.")
    return AppealResponse(data=AppealData(appealed=True))
