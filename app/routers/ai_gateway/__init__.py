"""The AI gateway (ADR ai-gateway/0001): the metered way to GetSoundAI's model,
with each reader's tokens counted and limited by their Policy. Off unless
AI_GATEWAY_ENABLED; see this package's CLAUDE.md."""

from fastapi import APIRouter, Depends

from app.core.config import settings

GATEWAY_PREFIX = "/ai"
USER_USAGE_PREFIX = "/user"
ADMIN_USAGE_PREFIX = "/admin/aiUsage"


def include_ai_gateway_routers(target: APIRouter) -> None:
    """Mount the gateway, the reader's usage and the admin's, only where the
    gateway is on. Call it before `/admin` and before the public `/user`
    router, so `/admin/aiUsage` is matched first and `/user/aiUsage` is never
    read as `/user/{pubkey}`."""
    if not settings.ai_gateway_enabled:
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
