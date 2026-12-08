"""`ingest:hold` stops every ingest consumer until an operator deletes it;
nothing here ever sets or clears it."""

HOLD_KEY = "ingest:hold"


async def may_ingest(redis_client) -> bool:
    return await redis_client.get(HOLD_KEY) is None
