"""The rate limiter's script on a real Redis (the unit tests fake it)."""

import asyncio
import secrets

import pytest
from fastapi import HTTPException

from app.core.redis_db import get_redis_client
from app.utils.rate_limiting import rate_limiting

pytestmark = pytest.mark.integration


def test_the_script_counts_expires_refuses_and_mends(monkeypatch):
    async def body():
        client = get_redis_client()
        monkeypatch.setattr(rate_limiting, "redis_client", client)
        key = f"rate_limit:test:{secrets.token_hex(8)}"
        try:
            # All at once: exactly the limit gets through.
            answers = await asyncio.gather(
                *(rate_limiting._enforce_window(key, 3, 60) for _ in range(8)),
                return_exceptions=True,
            )
            refused = [a for a in answers if isinstance(a, HTTPException)]
            assert answers.count(None) == 3 and len(refused) == 5
            assert 58 <= int(refused[0].headers["Retry-After"]) <= 60

            await client.expire(key, 30)
            with pytest.raises(HTTPException):
                await rate_limiting._enforce_window(key, 3, 60)
            assert 28 <= await client.ttl(key) <= 30  # a hit doesn't extend it

            await client.persist(key)
            with pytest.raises(HTTPException):
                await rate_limiting._enforce_window(key, 3, 60)
            assert 58 <= await client.ttl(key) <= 60
        finally:
            await client.delete(key)
            await client.aclose()

    asyncio.run(body())
