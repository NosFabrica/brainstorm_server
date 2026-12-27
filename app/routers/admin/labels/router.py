"""`/admin/labels`: review what the labelling service found
(`app/services/label_service.py`)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi_pagination import Page
from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import get_db
from app.repos.label_repo import campaigns_statement, labels_statement
from app.schemas.label_schemas import (
    AccountLabelItem,
    CampaignDecisionBody,
    Label,
    LabelCampaignItem,
    LabelDecisionBody,
    LabelHistoryItem,
    LabelSummary,
    State,
)
from app.services.compromised_service import parse_pubkey
from app.services.label_service import (
    decide_campaign,
    decide_label,
    label_history,
    label_summary,
)

router = APIRouter()


@router.get(
    path="/summary",
    response_model=LabelSummary,
    summary="Admin: what waits for review, and whether labels have an effect yet",
)
async def get_label_summary_endpoint():
    return await label_summary()


@router.get(
    path="/campaigns",
    response_model=Page[LabelCampaignItem],
    summary="Admin: campaigns, largest first",
)
async def list_campaigns_endpoint(
    state: State | None = None, db: AsyncDBSession = Depends(dependency=get_db)
):
    return await apaginate(db, campaigns_statement(state))


@router.post(
    path="/campaigns/decision",
    response_model=LabelCampaignItem,
    summary="Admin: confirm or reject a campaign",
    description=(
        "Confirmed, every account in it gets its label, those that join later too. "
        "Rejected, the labels it gave are taken back. Labels an admin decided one by "
        "one stay as decided. Either can be changed later."
    ),
)
async def decide_campaign_endpoint(body: CampaignDecisionBody, request: Request):
    row = await decide_campaign(
        body.id, body.state, body.note, request.state.jwt_data.nostr_pubkey
    )
    if row is None:
        raise HTTPException(status_code=404, detail="There is no such campaign.")
    return row


@router.get(
    path="/accounts",
    response_model=Page[AccountLabelItem],
    summary="Admin: labelled accounts, scored ones first; appeals, oldest first",
)
async def list_labels_endpoint(
    state: State | None = None,
    label: Label | None = None,
    appealed: bool = False,
    db: AsyncDBSession = Depends(dependency=get_db),
):
    return await apaginate(db, labels_statement(state, label, appealed))


@router.post(
    path="/accounts/decision",
    response_model=AccountLabelItem,
    summary="Admin: confirm or reject one account's label",
    description="It overrules the service and any campaign, and answers an appeal.",
)
async def decide_label_endpoint(body: LabelDecisionBody, request: Request):
    row = await decide_label(
        body.pubkey,
        body.label,
        body.state,
        body.note,
        request.state.jwt_data.nostr_pubkey,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="The account has no such label.")
    return row


@router.get(
    path="/accounts/{pubkey}/history",
    response_model=list[LabelHistoryItem],
    summary="Admin: every change to an account's labels, newest first",
)
async def get_label_history_endpoint(pubkey: str):
    try:
        return await label_history(parse_pubkey(pubkey))
    except ValueError:
        raise HTTPException(status_code=422, detail="Not a pubkey (npub or hex).")
