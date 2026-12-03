import asyncio
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import get_db
from app.core.flash import FlashCredentialError, FlashUnavailable
from app.repos.brainstorm_nsec import update_assistant_kind0_published_at_on_db
from app.repos.brainstorm_request_repo import (
    select_latest_blocking_manual_request_at_on_db,
)
from app.routers.open_ranking.common import enforce_batch_size, validate_pubkey_list
from app.routers.user.dependencies import get_verified_cutoffs, resolve_observer
from app.schemas.request_body_schemas import (
    AssistantDictionaryBody,
    GetTrustSignalsBody,
    PublishAssistantAgentKeysBody,
    RefreshSubscriptionBody,
    SetAssistantTreasureMapBody,
    SubmitFollowListBody,
)
from app.schemas.request_response_schemas import (
    AssistantDictionaryResponse,
    ErrorDataSchema,
    ErrorResponseSchema,
    GetAssistantAgentKeysResponse,
    GetAssistantDutyMenuResponse,
    GetAssistantTreasureMapResponse,
    GetOwnLatestGraperankResponse,
    GetOwnUserDataResponse,
    GetSubscriptionResponse,
    GetTrustSignalsResponse,
    GetUserConnectionsResponse,
    GetUserDataResponse,
    GetUserHistoryResponse,
    GetUserOverviewResponse,
    GetUserStatsResponse,
    PublishAssistantAgentKeysResponse,
    PublishAssistantDutyMenuResponse,
    PublishAssistantProfileData,
    PublishAssistantProfileResponse,
    PublishAssistantTreasureMapResponse,
    RefreshSubscriptionResponse,
    SubmitFollowListResponse,
)
from app.schemas.schemas import FollowListIngestResult, OwnUserData, TrustSignalsData
from app.services.agent_keys_service import (
    publish_assistant_agent_keys,
    read_assistant_agent_keys,
)
from app.services.assistant_dictionary_service import (
    add_to_assistant_dictionary,
    withdraw_from_assistant_dictionary,
)
from app.services.assistant_profile_service import publish_assistant_kind0_for_user
from app.services.billing_service import apply_entitlement
from app.services.brainstorm_request_service import create_brainstorm_request
from app.services.duty_menu_service import (
    publish_assistant_duty_menu,
    read_assistant_duty_menu_offer,
)
from app.services.graperank_readiness import follows_ready
from app.services.manual_quota import enforce_manual_quota
from app.services.onboarding_service import ingest_follow_list
from app.services.self_map_service import (
    publish_assistant_treasure_map,
    read_assistant_treasure_map,
)
from app.services.session_service import revoke_sessions
from app.services.subscription_view_service import (
    read_refreshed_subscription_view,
    read_subscription_view,
)
from app.services.user_service import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ConnectionKind,
    get_own_latest_graperank,
    get_trust_signals,
    get_user_connections,
    get_user_graph_data,
    get_user_history_data,
    get_user_overview,
    get_user_stats,
)
from app.services.verified_cutoffs import VerifiedCutoffs, resolve_verified_cutoffs
from app.utils.api_validators import verify_token_optional
from app.utils.auth.auth_models import JWTData
from app.utils.datetimes import utc_now
from app.utils.rate_limiting.rate_limiting import (
    GRAPERANK_POLICY,
    rate_limit_follow_list_per_ip,
    rate_limit_graperank_calls_per_ip,
    resolve_client_ip,
    validate_agent_keys_allowed,
    validate_follow_list_allowed,
    validate_rate_limit,
    validate_subscription_refresh_allowed,
)

MAX_TRUST_SIGNALS_PUBKEYS = 500

router = APIRouter()

# Public endpoints (optional auth): looking up a user by pubkey is browsable
# anonymously. When authenticated, the caller's pubkey is used as the observer
# perspective; otherwise we fall back to the default observer.
public_router = APIRouter()


rate_limit_graperank = rate_limit_graperank_calls_per_ip

FOLLOWS_NOT_READY = "FOLLOWS_NOT_READY"


def _follows_not_ready() -> JSONResponse:
    message = "Your follows haven't reached the server yet."
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content=ErrorResponseSchema(
            code=FOLLOWS_NOT_READY,
            message=message,
            data=None,
            details=ErrorDataSchema(error_message=message),
        ).model_dump(),
    )


@router.get(
    path="/graperankResult",
    tags=[],
    dependencies=[],
    summary="Get own graperank result endpoint (latest result)",
)
async def get_own_latest_graperank_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetOwnLatestGraperankResponse:
    jwt_data: JWTData = request.state.jwt_data
    user_pubkey = jwt_data.nostr_pubkey

    result = await get_own_latest_graperank(db, user_pubkey)

    return GetOwnLatestGraperankResponse(data=result)


@router.post(
    path="/graperank",
    tags=[],
    dependencies=[Depends(rate_limit_graperank)],
    summary="Start a graperank calculation",
    response_model=GetOwnLatestGraperankResponse,
    responses={
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponseSchema,
            "description": "`code: FOLLOWS_NOT_READY`: the Observer has no User id "
            "or no follows yet. Nothing is recorded; retry shortly.",
        },
    },
)
async def create_graperank_calc_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetOwnLatestGraperankResponse | JSONResponse:
    jwt_data: JWTData = request.state.jwt_data
    user_pubkey = jwt_data.nostr_pubkey

    if not await follows_ready(user_pubkey):
        return _follows_not_ready()

    await enforce_manual_quota(db, user_pubkey)

    if settings.block_frequent_graperank_requests:
        latest_at = await select_latest_blocking_manual_request_at_on_db(
            db, user_pubkey
        )

        if latest_at and latest_at > utc_now() - timedelta(
            minutes=settings.block_frequent_graperank_requests_minutes
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="The last triggered Graperank was too recent",
            )

    await validate_rate_limit(resolve_client_ip(request), GRAPERANK_POLICY)

    result = await create_brainstorm_request(
        db=db,
        algorithm="graperank",
        parameters=user_pubkey,
        pubkey=user_pubkey,
        nsec_exists=True,
    )

    return GetOwnLatestGraperankResponse(data=result)


@router.post(
    path="/followList",
    tags=[],
    dependencies=[Depends(rate_limit_follow_list_per_ip)],
    summary="Ingest a freshly-signed follow list synchronously",
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponseSchema,
            "description": "Event is not a kind-3 follow list, or is unparseable.",
        },
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponseSchema,
            "description": "Event signature is invalid.",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponseSchema,
            "description": "Event author does not match the authenticated user, "
            "or the key is marked compromised.",
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponseSchema,
            "description": "Rate limit exceeded for the caller or its IP.",
        },
    },
)
async def submit_follow_list_endpoint(
    request: Request,
    body: SubmitFollowListBody,
) -> SubmitFollowListResponse:
    jwt_data: JWTData = request.state.jwt_data
    user_pubkey = jwt_data.nostr_pubkey
    await validate_follow_list_allowed(user_pubkey)

    follow_count = await ingest_follow_list(user_pubkey, body.signed_event.model_dump())

    return SubmitFollowListResponse(
        data=FollowListIngestResult(followCount=follow_count)
    )


@router.get(
    path="/history",
    tags=[],
    dependencies=[],
    summary="Get own user history (graperank trigger/calculation timestamps, ta_pubkey)",
)
async def get_own_user_history_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetUserHistoryResponse:
    jwt_data: JWTData = request.state.jwt_data
    history = await get_user_history_data(db, jwt_data.nostr_pubkey)
    return GetUserHistoryResponse(data=history)


@router.get(
    path="/self",
    tags=[],
    dependencies=[],
    summary=(
        "Get own user data endpoint. DEPRECATED: New callers should use "
        "/user/{pubkey}/overview, /user/history, /user/{pubkey}/stats, "
        "and /user/{pubkey}/connections instead."
    ),
    deprecated=True,
)
async def get_own_user_data_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetOwnUserDataResponse:
    jwt_data: JWTData = request.state.jwt_data
    user_pubkey = jwt_data.nostr_pubkey
    # Before the gather: `db` can't serve two awaits at once.
    cutoffs = await resolve_verified_cutoffs(db, user_pubkey)

    graph, history = await asyncio.gather(
        get_user_graph_data(user_pubkey, user_pubkey, reporter_cutoff=cutoffs.reporter),
        get_user_history_data(db, user_pubkey),
    )

    return GetOwnUserDataResponse(data=OwnUserData(graph=graph, history=history))


@router.post(
    path="/sessions/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out everywhere: every session token issued so far stops working",
)
async def revoke_own_sessions_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> None:
    jwt_data: JWTData = request.state.jwt_data
    await revoke_sessions(db, jwt_data.nostr_pubkey)


@router.get(
    path="/subscription",
    summary="The caller's subscription, as the UI displays it",
)
async def get_subscription_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetSubscriptionResponse:
    # Always mounted, billing configured or not: an instance without Flash
    # answers the free default rather than 404ing every page load.
    jwt_data: JWTData = request.state.jwt_data
    view = await read_subscription_view(db, jwt_data.nostr_pubkey)
    return GetSubscriptionResponse(data=view)


@router.post(
    path="/subscription/refresh",
    summary="Re-read the caller's subscription from Flash and apply it",
)
async def refresh_subscription_endpoint(
    request: Request,
    body: RefreshSubscriptionBody | None = None,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> RefreshSubscriptionResponse:
    # The guide's two return paths. Given the redirect's id we verify THAT
    # subscription; without one — a `pending` checkout, which Flash issues no id
    # for — we read by reference, its own instruction for that case.
    # `apply_entitlement` is what makes the id safe to take, and `verification`
    # is how the caller learns an id was refused rather than still confirming.
    jwt_data: JWTData = request.state.jwt_data
    pubkey = jwt_data.nostr_pubkey
    await validate_subscription_refresh_allowed(pubkey)

    subscription_id = body.subscription_id if body else None
    outcome = None
    if settings.flash_enabled:
        try:
            outcome = await apply_entitlement(
                db, external_ref=pubkey, subscription_id=subscription_id
            )
        except (FlashUnavailable, FlashCredentialError):
            # The caller wanted the current answer; an unreadable Flash means
            # the current answer is whatever we already hold.
            pass

    view = await read_refreshed_subscription_view(
        db, pubkey, outcome=outcome, id_given=subscription_id is not None
    )
    return RefreshSubscriptionResponse(data=view)


@router.post(
    path="/assistantProfile",
    tags=[],
    dependencies=[],
    summary="Publish a kind 0 metadata event for the user's brainstorm assistant",
)
async def publish_assistant_profile_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> PublishAssistantProfileResponse:
    jwt_data: JWTData = request.state.jwt_data
    user_pubkey = jwt_data.nostr_pubkey

    event_id, assistant_pubkey = await publish_assistant_kind0_for_user(db, user_pubkey)
    # A manual publish also satisfies the upload task's first-run kind-0 check.
    await update_assistant_kind0_published_at_on_db(db, pubkey=user_pubkey)

    return PublishAssistantProfileResponse(
        data=PublishAssistantProfileData(
            event_id=event_id,
            assistant_pubkey=assistant_pubkey,
        )
    )


# On the authenticated router, which `routers/router.py` mounts before
# `public_router`: otherwise `/{pubkey}` answers GET /user/assistantDutyMenu as
# a profile, a 200 with the wrong body — and the UI reads any 200 that isn't an
# offer as "not supported here".
@router.get(
    path="/assistantDutyMenu",
    tags=[],
    dependencies=[],
    summary="What the user's brainstorm assistant's Duty Menu (kind 39999) offers now",
)
async def get_assistant_duty_menu_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetAssistantDutyMenuResponse:
    jwt_data: JWTData = request.state.jwt_data
    offer = await read_assistant_duty_menu_offer(db, jwt_data.nostr_pubkey)
    return GetAssistantDutyMenuResponse(data=offer)


@router.post(
    path="/assistantDutyMenu",
    tags=[],
    dependencies=[],
    summary="Sign and publish the user's brainstorm assistant's Duty Menu (kind 39999)",
)
async def publish_assistant_duty_menu_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> PublishAssistantDutyMenuResponse:
    jwt_data: JWTData = request.state.jwt_data
    published = await publish_assistant_duty_menu(db, jwt_data.nostr_pubkey)
    return PublishAssistantDutyMenuResponse(data=published)


# On the authenticated router for the same reason as the Duty Menu's: the UI
# reads any 200 that isn't a check as "not on this server yet".
@router.get(
    path="/assistantTreasureMap",
    tags=[],
    dependencies=[],
    summary="What the user's brainstorm assistant's Treasure Map (its kind 10040) should list now",
)
async def get_assistant_treasure_map_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetAssistantTreasureMapResponse:
    jwt_data: JWTData = request.state.jwt_data
    check = await read_assistant_treasure_map(db, jwt_data.nostr_pubkey)
    return GetAssistantTreasureMapResponse(data=check)


@router.post(
    path="/assistantTreasureMap",
    tags=[],
    dependencies=[],
    summary="Turn the user's brainstorm assistant's Treasure Map on or off, and publish it",
)
async def publish_assistant_treasure_map_endpoint(
    request: Request,
    body: SetAssistantTreasureMapBody,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> PublishAssistantTreasureMapResponse:
    jwt_data: JWTData = request.state.jwt_data
    published = await publish_assistant_treasure_map(db, jwt_data.nostr_pubkey, body.on)
    return PublishAssistantTreasureMapResponse(data=published)


# On the authenticated router, as the Duty Menu's: on `public_router`,
# `/{pubkey}` would answer GET /user/assistantAgentKeys as a profile. Neither
# route takes a pubkey, an Assistant or an id: the Assistant is the token's.
@router.get(
    path="/assistantAgentKeys",
    tags=[],
    dependencies=[],
    summary="The user's brainstorm assistant's AI keys (kind 12000), encrypted to the user",
)
async def get_assistant_agent_keys_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetAssistantAgentKeysResponse:
    jwt_data: JWTData = request.state.jwt_data
    await validate_agent_keys_allowed(jwt_data.nostr_pubkey)
    keys = await read_assistant_agent_keys(db, jwt_data.nostr_pubkey)
    return GetAssistantAgentKeysResponse(data=keys)


@router.post(
    path="/assistantAgentKeys",
    tags=[],
    dependencies=[],
    summary="Replace and publish the user's brainstorm assistant's AI keys (kind 12000)",
)
async def publish_assistant_agent_keys_endpoint(
    request: Request,
    body: PublishAssistantAgentKeysBody,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> PublishAssistantAgentKeysResponse:
    jwt_data: JWTData = request.state.jwt_data
    await validate_agent_keys_allowed(jwt_data.nostr_pubkey)
    published = await publish_assistant_agent_keys(
        db,
        jwt_data.nostr_pubkey,
        body.ciphertext,
        body.previous_created_at,
        body.previous_id,
    )
    return PublishAssistantAgentKeysResponse(data=published)


# On the authenticated router for the same reason as the Duty Menu's: on
# `public_router`, `/{pubkey}` would answer these paths with a 405, which
# Brainstorm-UI reads as "not on this server yet".
@router.post(
    path="/assistantDictionary",
    tags=[],
    dependencies=[],
    summary="Have the user's brainstorm assistant copy community concepts into its Dictionary",
)
async def add_to_assistant_dictionary_endpoint(
    request: Request,
    body: AssistantDictionaryBody,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> AssistantDictionaryResponse:
    jwt_data: JWTData = request.state.jwt_data
    result = await add_to_assistant_dictionary(db, jwt_data.nostr_pubkey, body.concepts)
    return AssistantDictionaryResponse(data=result)


@router.post(
    path="/assistantDictionary/withdraw",
    tags=[],
    dependencies=[],
    summary="Have the user's brainstorm assistant withdraw concept copies from its Dictionary",
)
async def withdraw_from_assistant_dictionary_endpoint(
    request: Request,
    body: AssistantDictionaryBody,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> AssistantDictionaryResponse:
    jwt_data: JWTData = request.state.jwt_data
    result = await withdraw_from_assistant_dictionary(
        db, jwt_data.nostr_pubkey, body.concepts
    )
    return AssistantDictionaryResponse(data=result)


@public_router.post(
    path="/trustSignals",
    summary="Influence, verified and flagged for many pubkeys — /overview's verdicts in one call",
)
async def get_trust_signals_endpoint(
    body: GetTrustSignalsBody,
    jwt_data: Optional[JWTData] = Depends(verify_token_optional),
    cutoffs: VerifiedCutoffs = Depends(get_verified_cutoffs),
) -> GetTrustSignalsResponse:
    # 413 before per-item validation, as ORE-03 does.
    enforce_batch_size(len(body.pubkeys), MAX_TRUST_SIGNALS_PUBKEYS)
    pubkeys = validate_pubkey_list(body.pubkeys, "pubkeys")
    results = await get_trust_signals(
        pubkeys=pubkeys,
        observer=resolve_observer(jwt_data),
        verified_line=cutoffs.verified_line,
        reporter_cutoff=cutoffs.reporter,
    )
    return GetTrustSignalsResponse(data=TrustSignalsData(results=results))


@public_router.get(
    path="/{pubkey}/overview",
    summary="Lightweight overview: influence + relationship counts + flagged_by_observer",
)
async def get_user_overview_endpoint(
    pubkey: str,
    jwt_data: Optional[JWTData] = Depends(verify_token_optional),
    cutoffs: VerifiedCutoffs = Depends(get_verified_cutoffs),
) -> GetUserOverviewResponse:
    result = await get_user_overview(
        pubkey=pubkey,
        observer=resolve_observer(jwt_data),
        verified_line=cutoffs.verified_line,
        reporter_cutoff=cutoffs.reporter,
    )
    return GetUserOverviewResponse(data=result)


@public_router.get(
    path="/{pubkey}/stats",
    summary="Per-section stats: total + verified + tier counts for all 6 relationships",
)
async def get_user_stats_endpoint(
    pubkey: str,
    jwt_data: Optional[JWTData] = Depends(verify_token_optional),
    cutoffs: VerifiedCutoffs = Depends(get_verified_cutoffs),
) -> GetUserStatsResponse:
    result = await get_user_stats(
        pubkey=pubkey,
        observer=resolve_observer(jwt_data),
        cutoffs=cutoffs,
    )
    return GetUserStatsResponse(data=result)


@public_router.get(
    path="/{pubkey}/connections",
    summary="Paginated connection list for a given kind",
)
async def get_user_connections_endpoint(
    pubkey: str,
    kind: ConnectionKind = Query(..., description="Which relationship list to fetch"),
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    cursor: str | None = Query(default=None),
    jwt_data: Optional[JWTData] = Depends(verify_token_optional),
    order: str = Query(default="desc", pattern="^(asc|desc)$"),
    tier: str | None = Query(
        default=None,
        pattern=(
            "^(high|medium_high|medium|medium_low"
            "|low|low_and_reported_by_2_or_more_trusted_pubkeys)$"
        ),
    ),
    verified_only: bool = Query(
        default=False,
        description=(
            "Keep only subjects verified for this `kind` under the observer's "
            "saved preset. Ignored for kind=flagged."
        ),
    ),
    with_total: bool = Query(
        default=False,
        description="Include the filtered total (extra graph scan); off by default",
    ),
    cutoffs: VerifiedCutoffs = Depends(get_verified_cutoffs),
) -> GetUserConnectionsResponse:
    result = await get_user_connections(
        pubkey=pubkey,
        observer=resolve_observer(jwt_data),
        cutoffs=cutoffs,
        kind=kind,
        limit=limit,
        cursor=cursor,
        order=order,
        tier=tier,
        verified_only=verified_only,
        with_total=with_total,
    )
    return GetUserConnectionsResponse(data=result)


@public_router.get(
    path="/{pubkey}",
    tags=[],
    dependencies=[],
    summary="Get user by pubkey data endpoint",
)
async def get_user_by_pubkey_data_endpoint(
    pubkey: str,
    jwt_data: Optional[JWTData] = Depends(verify_token_optional),
    cutoffs: VerifiedCutoffs = Depends(get_verified_cutoffs),
) -> GetUserDataResponse:
    result = await get_user_graph_data(
        pubkey, resolve_observer(jwt_data), reporter_cutoff=cutoffs.reporter
    )

    return GetUserDataResponse(data=result)
