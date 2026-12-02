"""Asks the GrapeRank worker for a fresh graph snapshot every
`graph_snapshot_refresh_seconds` (0 turns it off). Runs on every instance,
independent of the scheduler; a Redis key lets one of them ask per interval."""

import asyncio

from app.core.config import settings
from app.core.loggr import loggr
from app.services.graph_snapshot import request_on_interval

logger = loggr.get_logger(__name__)


async def graph_snapshot_refresh_cronjob() -> None:
    interval = settings.graph_snapshot_refresh_seconds
    if interval <= 0:
        logger.info("Graph snapshot refresh off.")
        return
    while True:
        try:
            await request_on_interval(interval)
        except Exception as exc:
            logger.error(f"Graph snapshot refresh request failed: {exc}")
        await asyncio.sleep(min(60, interval))
