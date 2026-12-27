"""`/admin/blocked`: accounts our services don't show, held at rank 0
(`app/services/blocked_service.py`)."""

from fastapi import APIRouter, HTTPException, Request, Response

from app.schemas.request_body_schemas import BlockedPubkeyBody
from app.schemas.schemas import BlockedPubkeyItem
from app.services.blocked_service import (
    add_blocked,
    get_blocked,
    list_blocked,
    remove_blocked,
)
from app.services.compromised_service import parse_pubkey, zero_now

router = APIRouter()


def _hex(pubkey: str) -> str:
    try:
        return parse_pubkey(pubkey)
    except ValueError:
        raise HTTPException(status_code=422, detail="Not a pubkey (npub or hex).")


@router.get(
    path="",
    response_model=list[BlockedPubkeyItem],
    summary="Admin: list blocked accounts",
)
async def list_blocked_endpoint():
    return await list_blocked()


@router.put(
    path="/{pubkey}",
    response_model=BlockedPubkeyItem,
    summary="Admin: block an account and zero its scores",
    description=(
        "Records the account (npub or hex), with `case_ref`, our own case number, if "
        "there is one. Never put an event id, a link or what the account did in it. "
        "Then starts zeroing its scores and answers at once, as "
        "`PUT /admin/compromised/{pubkey}` does: GET shows the outcome in "
        "`last_zero_report`, and the server retries one that doesn't succeed. "
        "Idempotent: calling again zeroes again."
    ),
)
async def put_blocked_endpoint(pubkey: str, body: BlockedPubkeyBody, request: Request):
    hex_pubkey = _hex(pubkey)
    row = await add_blocked(
        hex_pubkey, body.case_ref, request.state.jwt_data.nostr_pubkey
    )
    await zero_now(hex_pubkey, wait_seconds=0)
    return await get_blocked(hex_pubkey) or row


@router.delete(
    path="/{pubkey}",
    status_code=204,
    summary="Admin: unblock an account",
    description=(
        "It is shown again. Its rank-0 Trusted Assertions stay until each Observer "
        "re-asserts the account (its next run where the score changed, or its next "
        "full sync)."
    ),
)
async def delete_blocked_endpoint(pubkey: str, request: Request):
    if not await remove_blocked(_hex(pubkey), request.state.jwt_data.nostr_pubkey):
        raise HTTPException(status_code=404, detail="That account is not blocked.")
    return Response(status_code=204)
