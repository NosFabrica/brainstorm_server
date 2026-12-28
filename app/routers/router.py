import hashlib

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import get_db
from app.routers.admin.billing.dev import router as billing_dev_router
from app.routers.admin.billing.router import router as billing_admin_router
from app.routers.admin.billing.router import verify_billing_access
from app.routers.admin.router import router as admin_router
from app.routers.ai_gateway import include_ai_gateway_routers
from app.routers.auth_challenge.router import router as auth_challenge_router
from app.routers.billing.router import router as billing_public_router
from app.routers.blocked.router import router as blocked_router
from app.routers.compromised.router import router as compromised_router
from app.routers.graperank.router import router as graperank_router
from app.routers.graph.router import router as graph_router
from app.routers.internal_labels.router import router as internal_labels_router
from app.routers.labels.router import router as labels_router
from app.routers.mcp import include_mcp_routers
from app.routers.network_alerts.router import router as network_alerts_router
from app.routers.nip05.router import router as nip05_router
from app.routers.open_ranking.router import router as open_ranking_router
from app.routers.passkey_vault.router import (
    public_router as passkey_vault_public_router,
)
from app.routers.passkey_vault.router import router as passkey_vault_router
from app.routers.score_algorithm.router import router as score_algorithm_router
from app.routers.setup.router import router as setup_router
from app.routers.shorturl.router import router as shorturl_router
from app.routers.support.router import router as support_router
from app.routers.user.router import public_router as public_user_router
from app.routers.user.router import router as user_router
from app.routers.webhooks.flash import router as flash_webhook_router
from app.schemas.request_response_schemas import (
    GetWhitelistedPubkeysOfObserverResponse,
    WhitelistedPubkeys,
)
from app.services.user_service import (
    get_whitelisted_pubkeys_of_observer,
    whitelist_updated_at,
)
from app.utils.api_validators import verify_token
from app.utils.constants import DEPLOY_ENVIRONMENT_LOCAL

router = APIRouter()


def include_billing_routers(target: APIRouter) -> None:
    """Mount the payment surface only where payments are configured.

    Registration rather than per-handler guards: an unmounted path 404s for
    free, there is one decision instead of one per endpoint, and the
    unauthenticated webhook receiver does not *exist* on the self-hosted and
    one-click deployments that have no Flash account — rather than existing and
    rejecting.
    """
    if not settings.flash_enabled:
        return
    target.include_router(
        router=flash_webhook_router,
        prefix="/webhooks",
        tags=["webhooks"],
    )
    if settings.deploy_environment == DEPLOY_ENVIRONMENT_LOCAL:
        # The dev fake's control surface: seed the fake Flash, emit signed
        # synthetic webhooks at our own receiver. LOCAL only, by construction.
        target.include_router(
            router=billing_dev_router,
            prefix="/admin/billing/dev",
            dependencies=[Depends(verify_token), Depends(verify_billing_access)],
            tags=["admin-billing"],
        )
    # Deliberately NOT under admin_router: that applies verify_admin_access,
    # which would mean nobody could hold billing access without also holding
    # general administration — the opposite of the separation this exists for.
    # Registered before admin_router so the more specific prefix is matched
    # first; admin's sub-routers all use fixed prefixes, so neither shadows the
    # other either way.
    target.include_router(
        router=billing_admin_router,
        prefix="/admin/billing",
        dependencies=[Depends(verify_token), Depends(verify_billing_access)],
        tags=["admin-billing"],
    )


include_billing_routers(router)

# The AI gateway (ADR ai-gateway/0001): /ai/v1 (the metered way to SoundAI),
# /user/aiUsage and /admin/aiUsage, only where AI_GATEWAY_ENABLED, and
# /user/ai/v1 (a signed-in reader's own calls, ADR ai-gateway/0002) where
# AI_GATEWAY_READERS_ENABLED too. Before admin_router, like /admin/billing, and
# before public_user_router, whose /{pubkey} would otherwise answer
# /user/aiUsage.
include_ai_gateway_routers(router)

# Always mounted: an instance with no billing answers an empty plans list, which
# is how the UI knows to hide the pricing surface.
router.include_router(
    router=billing_public_router,
    prefix="/billing",
    tags=["billing"],
)

# Open Ranking provider (OREs 01/02/03/05/06/07). Mounted at root because the
# protocol mandates exact paths (e.g. /.well-known/open-ranking.json,
# /stats/pubkey, /rank/pubkeys, ...). Authentication is currently optional;
# ORE-A (NWT) wiring lives in a follow-up phase.
router.include_router(
    router=open_ranking_router,
    tags=["open-ranking"],
)

# The Brainstorm MCP and its OAuth server (ADR public-mcp/0001): /mcp, /oauth/*
# and /.well-known/oauth-*, root-mounted because the specs fix the paths. Only
# where MCP_ENABLED is on.
include_mcp_routers(router)

# NIP-05 verification. Root-mounted — the spec fixes the path.
router.include_router(router=nip05_router, tags=["nip05"])

# Follow-graph queries (issue #43). Mounted at root so the path is exactly
# /shortestPath, decoupled from the /user resource domain.
router.include_router(
    router=graph_router,
    tags=["graph"],
)

# Network Alerts panel. Mounted at root alongside /shortestPath — an
# observer-parameterized question about the graph, not a /user sub-resource.
router.include_router(
    router=network_alerts_router,
    tags=["network-alerts"],
)

# Public: whether our services show an account, for the UI to leave it out.
router.include_router(
    router=blocked_router,
    prefix="/blocked",
    tags=["blocked"],
)

# The labelling service's own surface, by its key.
router.include_router(
    router=internal_labels_router,
    prefix="/internal/labels",
    include_in_schema=False,
)

# Public: what an account is labelled, once LABELS_PUBLIC, for the UI to warn.
router.include_router(
    router=labels_router,
    prefix="/labels",
    tags=["labels"],
)

# Public: whether an account's key is marked compromised, for the UI to flag it.
router.include_router(
    router=compromised_router,
    prefix="/compromised",
    tags=["compromised"],
)

ADMIN_ROUTER_PREFIX = "/admin"

router.include_router(
    router=admin_router,
    prefix=ADMIN_ROUTER_PREFIX,
    tags=["admin"],
)

AUTH_CHALLENGE_ROUTER_PREFIX = "/authChallenge"

router.include_router(
    router=auth_challenge_router,
    prefix=AUTH_CHALLENGE_ROUTER_PREFIX,
    tags=["auth_challenge"],
)

SETUP_ROUTER_PREFIX = "/setup"

router.include_router(
    router=setup_router,
    prefix=SETUP_ROUTER_PREFIX,
    tags=["setup"],
)

SHORTURL_ROUTER_PREFIX = "/shorturl"

router.include_router(
    router=shorturl_router,
    prefix=SHORTURL_ROUTER_PREFIX,
    tags=["shorturl"],
)

PASSKEY_VAULT_ROUTER_PREFIX = "/passkeyVault"

# The public half first: its fixed /challenge path must not be read as a
# credential hash by the owner's routes (the hash pattern refuses it anyway).
router.include_router(
    router=passkey_vault_public_router,
    prefix=PASSKEY_VAULT_ROUTER_PREFIX,
    tags=["passkey_vault"],
)

router.include_router(
    dependencies=[Depends(verify_token)],
    router=passkey_vault_router,
    prefix=PASSKEY_VAULT_ROUTER_PREFIX,
    tags=["passkey_vault"],
)

USER_ROUTER_PREFIX = "/user"

router.include_router(
    dependencies=[Depends(verify_token)],
    router=user_router,
    prefix=USER_ROUTER_PREFIX,
    tags=["user"],
)

# Must precede public_user_router: its "/{pubkey}" catch-all would otherwise
# answer GET /user/support as a profile lookup — a 200 with the wrong body.
router.include_router(
    dependencies=[Depends(verify_token)],
    router=support_router,
    prefix=f"{USER_ROUTER_PREFIX}/support",
    tags=["support"],
)

# Public, optional-auth /user/{pubkey}* lookups. Must be included AFTER the
# authenticated user_router so its static routes (e.g. /user/self) match before
# the "/{pubkey}" single-segment catch-all defined here.
router.include_router(
    router=public_user_router,
    prefix=USER_ROUTER_PREFIX,
    tags=["user"],
)

SCORE_ALGORITHM_ROUTER_PREFIX = "/user/score-algorithm"

router.include_router(
    dependencies=[Depends(verify_token)],
    router=score_algorithm_router,
    prefix=SCORE_ALGORITHM_ROUTER_PREFIX,
    tags=["user"],
)

GRAPERANK_ROUTER_PREFIX = "/user/graperank"

router.include_router(
    dependencies=[Depends(verify_token)],
    router=graperank_router,
    prefix=GRAPERANK_ROUTER_PREFIX,
    tags=["user"],
)


@router.get(
    path="/whitelisted/{observer_pubkey}",
    tags=[],
    dependencies=[],
    summary="Get all the trusted pubkeys given the view of an observer",
    # The OpenAPI shape stays the envelope; the union annotation below exists
    # for the type checker (the 304 path returns a bare Response).
    response_model=GetWhitelistedPubkeysOfObserverResponse,
)
async def get_whitelisted_pubkeys_of_observer_endpoint(
    request: Request,
    observer_pubkey: str,
    response: Response,
    # Lower bound == the graperank cutoff: the whitelist table only stores
    # above-cutoff observees, so the endpoint offers *more* selectivity, never
    # less. Asking below the cutoff is meaningless here.
    threshold: float = Query(default=0.02, ge=0.02, le=1.0),
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GetWhitelistedPubkeysOfObserverResponse | Response:
    # Cheap meta-read (no scores detoast) → ETag. Lets an unchanged whitelist
    # short-circuit to 304 before we scan/serialize the ~99k-key blob.
    updated_at = await whitelist_updated_at(db, observer_pubkey)
    if updated_at is None:
        return GetWhitelistedPubkeysOfObserverResponse(
            data=WhitelistedPubkeys(
                observerPubkey=observer_pubkey, numPubkeys=0, pubkeys=[]
            )
        )

    etag = _whitelist_etag(observer_pubkey, threshold, updated_at.isoformat())
    if request.headers.get("if-none-match") == etag:
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": "private, no-cache"},
        )

    result = await get_whitelisted_pubkeys_of_observer(db, observer_pubkey, threshold)

    result_formated = WhitelistedPubkeys(
        observerPubkey=observer_pubkey, numPubkeys=len(result), pubkeys=result
    )

    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "private, no-cache"
    return GetWhitelistedPubkeysOfObserverResponse(data=result_formated)


def _whitelist_etag(observer_pubkey: str, threshold: float, updated_at: str) -> str:
    digest = hashlib.sha1(
        f"{observer_pubkey}:{threshold}:{updated_at}".encode()
    ).hexdigest()
    return f'"{digest}"'
