"""The AI gateway (ADR ai-gateway/0001): the metered way to GetSoundAI's model,
with each reader's tokens counted and limited by their Policy. Off unless
AI_GATEWAY_ENABLED; see this package's CLAUDE.md."""

from fastapi import APIRouter, Depends, HTTPException

from app.core.config import settings

GATEWAY_PREFIX = "/ai"
READER_PREFIX = "/user/ai"
USER_USAGE_PREFIX = "/user"
ADMIN_USAGE_PREFIX = "/admin/aiUsage"

# Off, `/user/aiUsage` would otherwise be answered by the public
# `/user/{pubkey}` lookup as a profile, with a 200: it is a 404 instead.
_off_router = APIRouter()


@_off_router.get(USER_USAGE_PREFIX + "/aiUsage", include_in_schema=False)
async def _no_ai_usage() -> None:
    raise HTTPException(status_code=404, detail="Not Found")


def include_ai_gateway_routers(target: APIRouter) -> None:
    """Mount the gateway, the reader's usage and the admin's, only where the
    gateway is on, and the signed-in readers' routes where those are on too.
    Call it before `/admin` and before the public `/user` router, so
    `/admin/aiUsage` is matched first and `/user/aiUsage` and `/user/ai/v1/...`
    are never read as `/user/{pubkey}`."""
    if not settings.ai_gateway_enabled:
        target.include_router(_off_router)
        return
    from app.routers.admin.router import verify_admin_access
    from app.routers.ai_gateway.auth import verify_ai_caller
    from app.routers.ai_gateway.router import router
    from app.routers.ai_gateway.usage import admin_router, user_router
    from app.utils.api_validators import verify_token

    target.include_router(
        router=router,
        prefix=GATEWAY_PREFIX,
        tags=["ai-gateway"],
        dependencies=[Depends(verify_ai_caller)],
    )
    if settings.ai_gateway_readers_enabled:
        from app.routers.ai_gateway.reader import reader_router, verify_reader_session

        # Its own sign-in check, not verify_token's get_db session, which
        # would stay open until a streamed answer ends (ADR ai-gateway/0002 D1).
        target.include_router(
            router=reader_router,
            prefix=READER_PREFIX,
            tags=["ai-gateway"],
            dependencies=[Depends(verify_reader_session)],
        )
    target.include_router(
        router=user_router,
        prefix=USER_USAGE_PREFIX,
        tags=["user"],
        dependencies=[Depends(verify_token)],
    )
    target.include_router(
        router=admin_router,
        prefix=ADMIN_USAGE_PREFIX,
        tags=["admin"],
        dependencies=[Depends(verify_token), Depends(verify_admin_access)],
    )
