"""`ingest:hold`: an operator's stop for every ingest consumer."""
import asyncio
import json
from unittest.mock import AsyncMock

from app.message_queue_tasks import ingest_gate
from app.message_queue_tasks import message_queue_consumer as consumer

QUEUE = consumer.STRFRY_EVENTS_QUEUE_NAME


class _Redis:
    def __init__(self):
        self.kv, self.lists = {}, {}

    async def get(self, key):
        return self.kv.get(key)

    async def set(self, key, value, ex=None):
        self.kv[key] = value

    async def delete(self, key):
        self.kv.pop(key, None)

    async def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    async def lpush(self, key, value):
        self.lists.setdefault(key, []).insert(0, value)

    async def blpop(self, key, timeout):
        items = self.lists.get(key)
        return (key, items.pop(0)) if items else None


def test_the_hold_stops_ingest_and_lifts_when_deleted(monkeypatch):
    processed = AsyncMock()
    monkeypatch.setattr(consumer, "process_strfry_event", processed)
    monkeypatch.setattr(consumer.neo4j_driver, "session", _NoSession)
    redis = _Redis()

    async def go():
        await redis.set(ingest_gate.HOLD_KEY, "1")
        await redis.rpush(QUEUE, json.dumps({"kind": 3}))
        assert not await ingest_gate.may_ingest(redis)
        assert not await consumer.ingest_next_event(redis, 0)
        assert processed.await_count == 0 and len(redis.lists[QUEUE]) == 1

        await redis.delete(ingest_gate.HOLD_KEY)
        assert await consumer.ingest_next_event(redis, 0)
        assert processed.await_args.args[1] == {"kind": 3}

    asyncio.run(go())


def test_a_hold_set_while_waiting_on_the_queue_puts_the_event_back(monkeypatch):
    processed = AsyncMock()
    monkeypatch.setattr(consumer, "process_strfry_event", processed)
    redis = _Redis()

    async def blpop(key, timeout):
        redis.kv[ingest_gate.HOLD_KEY] = "1"
        return key, json.dumps({"kind": 3})

    redis.blpop = blpop

    async def go():
        assert not await consumer.ingest_next_event(redis, 0)
        assert processed.await_count == 0
        assert redis.lists[QUEUE] == [json.dumps({"kind": 3})]

    asyncio.run(go())


class _NoSession:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False
