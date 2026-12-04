from fastapi import APIRouter

from app.core.config import settings


def include_mcp_routers(target: APIRouter) -> None:
    """Mount the Brainstorm MCP and its OAuth server only where it is turned on
    (ADR public-mcp/0001 D11): with MCP_ENABLED off, /mcp, /oauth/* and
    /.well-known/oauth-* don't exist."""
    if not settings.mcp_enabled:
        return
    from app.routers.mcp.oauth_router import router as oauth_router
    from app.routers.mcp.router import router as mcp_router

    target.include_router(router=oauth_router, tags=["mcp-oauth"])
    target.include_router(router=mcp_router, tags=["mcp"])
