from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi_pagination import Page
from fastapi_pagination.ext.sqlalchemy import apaginate
from nostr_sdk import Keys
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import get_db
from app.core.flash import FlashCredentialError, FlashUnavailable
from app.core.loggr import loggr
from app.db_models import TriggerSource
from app.repos.brainstorm_nsec import (
    brainstorm_nsec_exists_by_pubkey_on_db,
    clear_graperank_custom_params_by_pubkey_on_db,
    get_graperank_custom_params_by_pubkey_on_db,
    get_graperank_preset_by_pubkey_on_db,
    get_scheduling_for_pubkey_on_db,
    set_graperank_preset_by_pubkey_on_db,
)
from app.repos.brainstorm_request_repo import (
    build_recent_active_pubkeys_stmt,
    build_recent_brainstorm_requests_stmt,
)
from app.repos.scheduling_repo import (
    get_default_scheduling_on_db,
    get_scheduling_on_db,
    scheduling_exists_on_db,
)
from app.schemas.admin_sort import SortOrder, UsersSort
from app.schemas.graperank_schemas import GrapeRankPresetTemplate
from app.schemas.request_body_schemas import SetUserSchedulingBody
from app.schemas.request_response_schemas import (
    BrainstormRequestResponse,
    GetAdminLoginClientsResponse,
    GetRelayAuditResponse,
)
from app.schemas.schemas import (
    AdminLoginClient,
    AdminUserDetail,
    AdminUserListItem,
    BrainstormRequestInstance,
    RelayAudit,
)
from app.services import entitlement_service
from app.services.billing_service import apply_entitlement
from app.services.brainstorm_request_service import (
    brainstorm_request_db_obj_to_schema_converter,
    create_brainstorm_request,
)
from app.services.graperank_preset_service import normalize_preset
from app.services.login_client_service import list_login_clients
from app.services.publish_drift import RESYNC_TARGETS, ResyncTarget
from app.services.relay_audit_service import audit_observer_relay
from app.services.session_service import revoke_sessions

logger = loggr.get_logger(__name__)

router = APIRouter()


def _row_to_user_item(row, default_scheduling_name: str) -> AdminUserListItem:
    d = dict(row._mapping)
    nsec = d.pop("nsec", None)
    ta_pubkey = Keys.parse(secret_key=nsec).public_key().to_hex() if nsec else None
    # NULL scheduling_id = the user is on the default policy; show its name.
    if d.get("scheduling_name") is None:
        d["scheduling_name"] = default_scheduling_name
    return AdminUserListItem(ta_pubkey=ta_pubkey, **d)


@router.get(
    path="",
    response_model=Page[AdminUserListItem],
    summary="Admin: users active in last N days (paginated)",
)
async def get_recent_users_endpoint(
    search: Optional[str] = None,
    sort: UsersSort = UsersSort.last_triggered,
    order: SortOrder = SortOrder.desc,
    days: int = Query(30, ge=1),
    db: AsyncDBSession = Depends(dependency=get_db),
):
    stmt = build_recent_active_pubkeys_stmt(
        days=days, search=search, sort=sort, order=order
    )
    default = await get_default_scheduling_on_db(db)
    default_name = default.name if default else ""
    return await apaginate(
        db,
        stmt,
        transformer=lambda rows: [_row_to_user_item(r, default_name) for r in rows],
    )


@router.get(
    path="/{pubkey}",
    response_model=AdminUserDetail,
    summary="Admin: per-user detail (effective scheduling policy, ...)",
)
async def get_user_detail_endpoint(
    pubkey: str,
    db: AsyncDBSession = Depends(dependency=get_db),
):
    scheduling = await get_scheduling_for_pubkey_on_db(db, pubkey)
    return AdminUserDetail(
        pubkey=pubkey,
        scheduling_id=scheduling.id if scheduling else None,
        scheduling_name=scheduling.name if scheduling else "",
    )


@router.put(
    path="/{pubkey}/scheduling",
    response_model=AdminUserDetail,
    summary="Admin: assign a user to a scheduling policy",
)
async def set_user_scheduling_endpoint(
    pubkey: str,
    body: SetUserSchedulingBody,
    db: AsyncDBSession = Depends(dependency=get_db),
):
    if not await scheduling_exists_on_db(db, body.scheduling_id):
        raise HTTPException(
            status_code=422,
            detail=f"Unknown scheduling policy id {body.scheduling_id}",
        )
    await entitlement_service.admin_assign(db, pubkey, body.scheduling_id)
    scheduling = await get_scheduling_on_db(db, body.scheduling_id)
    return AdminUserDetail(
        pubkey=pubkey,
        scheduling_id=body.scheduling_id,
        scheduling_name=scheduling.name if scheduling else "",
    )


@router.delete(
    path="/{pubkey}/scheduling/override",
    response_model=AdminUserDetail,
    summary="Admin: drop the override and return a user to the default policy",
)
async def clear_user_scheduling_override_endpoint(
    pubkey: str,
    db: AsyncDBSession = Depends(dependency=get_db),
):
    """Undo an admin assignment rather than replace it with another one.

    Assigning always records `admin`. Billing keeps that source even when it
    grants, and refuses to revoke against it — so a comped user who later stops
    paying keeps the tier forever, and moving them to the free policy does not
    stick while they are still paying. Setting a policy cannot say "no opinion".

    Hands them straight back to billing rather than leaving the gap: clearing
    alone would drop a paying subscriber to the default policy until the next
    sweep, up to six hours later. The re-read is best-effort — an unreachable
    Flash leaves the release standing and the sweep settles it.

    Returns the policy in effect afterwards, which is the paid one again if they
    are paying and the default if they are not.
    """
    await entitlement_service.admin_release(db, pubkey)
    if settings.flash_enabled:
        try:
            await apply_entitlement(db, external_ref=pubkey, subscription_id=None)
        except (FlashUnavailable, FlashCredentialError):
            logger.warning(
                "Released %s but could not re-read Flash; the sweep will settle it",
                pubkey,
            )
    scheduling = await get_scheduling_for_pubkey_on_db(db, pubkey)
    return AdminUserDetail(
        pubkey=pubkey,
        scheduling_id=scheduling.id if scheduling else None,
        scheduling_name=scheduling.name if scheduling else "",
    )


@router.post(
    path="/{pubkey}/sessions/revoke",
    status_code=204,
    summary="Admin: revoke every session token issued to a user so far",
)
async def revoke_user_sessions_endpoint(
    pubkey: str,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> None:
    if await revoke_sessions(db, pubkey) is None:
        raise HTTPException(status_code=404, detail="Unknown user")


@router.get(
    path="/{pubkey}/clients",
    response_model=GetAdminLoginClientsResponse,
    summary="Admin: the clients a user logged in from, most recent first",
)
async def get_user_login_clients_endpoint(
    pubkey: str,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetAdminLoginClientsResponse:
    rows = await list_login_clients(db, pubkey)
    return GetAdminLoginClientsResponse(
        data=[AdminLoginClient.model_validate(r) for r in rows]
    )


@router.get(
    path="/{pubkey}/history",
    response_model=Page[BrainstormRequestInstance],
    summary="Admin: graperank request history for a pubkey (all time unless days set)",
)
async def get_user_history_endpoint(
    pubkey: str,
    status: Optional[str] = None,
    algorithm: Optional[str] = None,
    days: Optional[int] = Query(None, ge=1),
    db: AsyncDBSession = Depends(dependency=get_db),
):
    stmt = build_recent_brainstorm_requests_stmt(
        pubkey=pubkey, status=status, algorithm=algorithm, days=days
    )
    return await apaginate(
        db,
        stmt,
        transformer=lambda rows: [
            brainstorm_request_db_obj_to_schema_converter(r, is_admin=True)
            for r in rows
        ],
    )


class ScoreSettingsReset(BaseModel):
    pubkey: str
    preset_before: str
    had_custom_weights: bool
    preset: str


@router.post(
    path="/{pubkey}/score-settings/reset",
    response_model=ScoreSettingsReset,
    summary="Admin: put an account back on the Default preset and remove its custom weights",
)
async def reset_score_settings_endpoint(
    pubkey: str,
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> ScoreSettingsReset:
    """For troubleshooting misconfigured weights. The account's algorithm is
    left alone, and nothing here lets an admin write someone's weights."""
    if not await brainstorm_nsec_exists_by_pubkey_on_db(db, pubkey):
        raise HTTPException(status_code=404, detail="No such account")
    before = normalize_preset(await get_graperank_preset_by_pubkey_on_db(db, pubkey))
    had_custom = (
        await get_graperank_custom_params_by_pubkey_on_db(db, pubkey)
    ) is not None
    await set_graperank_preset_by_pubkey_on_db(
        db, pubkey, GrapeRankPresetTemplate.DEFAULT.value
    )
    await clear_graperank_custom_params_by_pubkey_on_db(db, pubkey)
    logger.info(
        "score settings reset by admin %s for %s (was %s, custom weights: %s)",
        request.state.jwt_data.nostr_pubkey,
        pubkey,
        before.value,
        had_custom,
    )
    return ScoreSettingsReset(
        pubkey=pubkey,
        preset_before=before.value,
        had_custom_weights=had_custom,
        preset=GrapeRankPresetTemplate.DEFAULT.value,
    )


@router.post(
    path="/{pubkey}/resync",
    response_model=BrainstormRequestResponse,
    summary="Admin: force a full re-assert (resync) of one observer's published state",
)
async def resync_observer_endpoint(
    pubkey: str,
    target: ResyncTarget = Query("both"),
    db: AsyncDBSession = Depends(dependency=get_db),
) -> BrainstormRequestResponse:
    force = RESYNC_TARGETS[target]
    # One single-observer recompute, never a fan-out; the consumers read the
    # flags off the row and re-assert the full state on each targeted sink.
    result = await create_brainstorm_request(
        db=db,
        parameters=pubkey,
        pubkey=pubkey,
        force_full_relay=force.relay,
        force_full_neo4j=force.neo4j,
        trigger_source=TriggerSource.ADMIN.value,
    )
    return BrainstormRequestResponse(data=result)


@router.get(
    path="/{pubkey}/relay-audit",
    response_model=GetRelayAuditResponse,
    summary="Admin: relay audit — does the TA relay hold every TA the observer's scores call for?",
)
async def relay_audit_endpoint(
    pubkey: str,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetRelayAuditResponse:
    # Exact, a few seconds per observer. needs_resync → POST /{pubkey}/resync.
    check = await audit_observer_relay(db, pubkey)
    return GetRelayAuditResponse(
        data=RelayAudit(
            observer=check.observer,
            signer=check.signer,
            expected=check.expected,
            published=check.published,
            baseline_drift=check.baseline_drift,
            on_relay=check.on_relay,
            missing=check.missing,
            orphans=check.orphans,
            exact=check.exact,
            needs_resync=check.needs_resync,
        )
    )
