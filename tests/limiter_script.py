"""The rate limiter's Redis script, for the fake clients that stand in for Redis.
`tests/integration/test_rate_limit_script_integration.py` runs the real one."""


class RunsLimiterScript:
    """For a fake with `incr`, `expire` and `ttl`."""

    async def eval(self, _script: str, _keys: int, key: str, window: int) -> list[int]:
        count = await self.incr(key)
        left = await self.ttl(key)
        if left < 0:
            await self.expire(key, window)
            left = window
        return [count, left]
