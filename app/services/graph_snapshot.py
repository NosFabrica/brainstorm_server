"""The GrapeRank worker reads the graph from a snapshot it rebuilds when asked
(brainstorm_graperank_algorithm, `SnapshotBuilder`). The server asks on an
interval, and at once after a `/user/followList` write so a new Observer's follows
needn't wait for the tick. A run does not wait for a build, so asking per run would
only add Neo4j load. The key names are the worker's."""

import time

from app.core.loggr import loggr
from app.core.redis_db import redis_client

logger = loggr.get_logger(__name__)

WANTED_KEY = "graph:snapshot:wanted"
# Held for one interval: whichever server instance sets it asks this time.
REFRESH_TICK_KEY = "graph:snapshot:refresh_tick"


async def request_graph_snapshot(redis=None) -> None:
    await (redis or redis_client).set(WANTED_KEY, str(int(time.time() * 1000)))


async def request_on_interval(interval_seconds: int, redis=None) -> bool:
    """At most one request per interval across server instances. True when it asked."""
    redis = redis or redis_client
    if await redis.set(REFRESH_TICK_KEY, "1", nx=True, ex=interval_seconds):
        await request_graph_snapshot(redis)
        return True
    return False
