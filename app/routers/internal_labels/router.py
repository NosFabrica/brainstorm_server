"""`/internal/labels`: the labelling service sends what it finds and reads what was
decided (`app/services/label_service.py`). `Authorization: Bearer <LABEL_SERVICE_KEY>`;
without a key configured there is nothing here."""

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.config import settings
from app.schemas.label_schemas import (
    AccountFindingsBody,
    CampaignFindingsBody,
    CampaignStates,
)
from app.services.label_service import (
    decided_campaigns,
    record_accounts,
    record_campaigns,
)


async def verify_label_service(request: Request) -> None:
    key = settings.label_service_key
    if not key:
        raise HTTPException(status_code=404, detail="Not Found")
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        given.encode("utf-8", "surrogateescape"), key.encode()
    ):
        raise HTTPException(status_code=401, detail="The service's key is required.")


router = APIRouter(dependencies=[Depends(verify_label_service)])


@router.get(path="/campaigns")
async def get_decided_campaigns_endpoint() -> CampaignStates:
    return CampaignStates(campaigns=await decided_campaigns())


@router.post(path="/campaigns")
async def post_campaigns_endpoint(body: CampaignFindingsBody) -> dict[str, int]:
    return {"new": await record_campaigns(body.campaigns)}


@router.post(path="/accounts")
async def post_accounts_endpoint(body: AccountFindingsBody) -> dict[str, int]:
    return {"changed": await record_accounts(body.accounts)}
