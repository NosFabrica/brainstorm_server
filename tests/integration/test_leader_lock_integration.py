"""The leader lock's release against real Redis: the script it runs there."""

import asyncio
from uuid import uuid4

import pytest

from app.core.redis_db import get_redis_client
from app.services.leader_lock import acquire_or_renew_leader, release_leader

pytestmark = pytest.mark.integration


def test_only_the_holder_releases_the_lock():
    async def run():
        redis, key = get_redis_client(), f"test:lock:{uuid4()}"
        try:
            assert await acquire_or_renew_leader(redis, "a", 60_000, key=key)
            await release_leader(redis, "b", key=key)
            assert await redis.get(key) == "a"
            await release_leader(redis, "a", key=key)
            assert await redis.get(key) is None
        finally:
            await redis.delete(key)
            await redis.aclose()

    asyncio.run(run())
