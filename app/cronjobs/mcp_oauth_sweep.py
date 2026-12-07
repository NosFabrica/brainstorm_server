import asyncio

from app.core.config import settings
from app.core.database import db_session
from app.core.loggr import loggr
from app.services.mcp_oauth_service import SWEEP_INTERVAL, sweep

logger = loggr.get_logger(__name__)

INTERVAL_SECONDS = int(SWEEP_INTERVAL.total_seconds())


async def mcp_oauth_sweep_cronjob():
    """Forget MCP registrations no grant used within a day, and grants that
    ended or lapsed over 30 days ago (services/mcp_oauth_service.sweep). Two
    idempotent deletes, so no leader lock: two pods sweeping is harmless.
    Returns at once (logged, not fatal) where the MCP is off."""
    if not settings.mcp_enabled:
        logger.info("MCP OAuth sweep cronjob off: MCP_ENABLED is false")
        return
    logger.info("MCP OAuth sweep cronjob started!")
    while True:
        try:
            async with db_session() as db:
                clients, grants = await sweep(db)
            if clients or grants:
                logger.info(
                    f"MCP OAuth sweep removed {clients} client(s), {grants} grant(s)"
                )
        except Exception as e:
            logger.error("MCP OAuth sweep cronjob errored! " + str(e))
        await asyncio.sleep(INTERVAL_SECONDS)
