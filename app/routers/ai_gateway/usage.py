"""What a reader has spent through the AI gateway: their own (`/user/aiUsage`)
and anyone's, for admins (`/admin/aiUsage/{pubkey}`). ADR ai-gateway/0001 D7."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi_pagination import Params
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import get_db
from app.schemas.request_response_schemas import GetAiUsageResponse
from app.schemas.schemas import AdminAiUsageView
from app.services import ai_quota
from app.utils.auth.auth_models import JWTData

USAGE_UNAVAILABLE_REASON = "ai-usage-unavailable"

user_router = APIRouter()
admin_router = APIRouter()


def unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="AI usage can't be read right now; try again shortly.",
        headers={"X-Reason": USAGE_UNAVAILABLE_REASON},
    )


@user_router.get(
    "/aiUsage",
    response_model=GetAiUsageResponse,
    summary="Your SoundAI tokens used in your plan's window, and its limit",
)
async def get_own_ai_usage(
    request: Request, db: AsyncDBSession = Depends(get_db)
) -> GetAiUsageResponse:
    jwt_data: JWTData = request.state.jwt_data
    try:
        summary = await ai_quota.usage_summary(db, jwt_data.nostr_pubkey)
    except ai_quota.AiUsageUnavailable:
        raise unavailable()
    return GetAiUsageResponse(data=summary)


_PUBKEY = re.compile(r"^[0-9a-f]{64}$")


@admin_router.get(
    "/{pubkey}",
    # Raw, as the admin surface answers (routers guide, response wrapper).
    response_model=AdminAiUsageView,
    summary="Admin: a reader's SoundAI usage and their calls, newest first",
)
async def get_ai_usage_of(
    pubkey: str = Path(pattern=_PUBKEY.pattern),
    params: Params = Depends(),
    db: AsyncDBSession = Depends(get_db),
) -> AdminAiUsageView:
    try:
        return await ai_quota.admin_usage_view(db, pubkey, params)
    except ai_quota.AiUsageUnavailable:
        raise unavailable()
