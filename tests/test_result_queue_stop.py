"""A stopping server takes no more results, and finishes the one it has."""

import asyncio

import orjson
import pytest

from app.message_queue_tasks import result_queue
from app.message_queue_tasks.result_queue import (
    consume_result_queue,
    processing_list,
    stop_taking,
)

RAW = orjson.dumps({"private_id": 7, "result": {"success": True}})


class FakeRedis:
    """Lists and counters only, as far as the result queue uses them."""

    def __init__(self, queue: str, messages: list[bytes]):
        self.lists = {queue: list(messages), processing_list(queue): []}
        self.on_take = None

    async def lmove(self, src, dst, where_from, where_to):
        return None

    async def blmove(self, src, dst, timeout):
        if not self.lists[src]:
            await asyncio.sleep(0)
            return None
        raw = self.lists[src].pop(0)
        self.lists[dst].append(raw)
        if self.on_take:
            self.on_take()
        return raw

    async def incr(self, key):
        return 1

    async def expire(self, key, seconds):
        return True

    async def lrem(self, name, count, value):
        self.lists[name].remove(value)

    async def delete(self, *keys):
        return 0

    def pipeline(self, transaction=True):
        return _Pipeline(self)


class _Pipeline:
    def __init__(self, redis: FakeRedis):
        self.redis = redis
        self.ops: list = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def lpush(self, name, value):
        self.ops.append(lambda: self.redis.lists[name].insert(0, value))

    def lrem(self, name, count, value):
        self.ops.append(lambda: self.redis.lists[name].remove(value))

    async def execute(self):
        for op in self.ops:
            op()


@pytest.fixture(autouse=True)
def taking_again(monkeypatch):
    monkeypatch.setattr(result_queue, "_stopping", False)


def _consume(redis, handler):
    async def never_lost(message, reason):
        raise AssertionError(reason)

    asyncio.run(consume_result_queue(redis, "q", handler, never_lost))


def test_a_stopping_server_takes_nothing():
    redis = FakeRedis("q", [RAW])
    handled: list[int] = []

    async def handler(message):
        handled.append(message["private_id"])

    stop_taking()
    _consume(redis, handler)

    assert handled == []
    assert redis.lists["q"] == [RAW]


def test_a_result_taken_as_the_stop_arrives_goes_back_to_the_head():
    later = orjson.dumps({"private_id": 8, "result": {"success": True}})
    redis = FakeRedis("q", [RAW, later])
    redis.on_take = stop_taking
    handled: list[int] = []

    async def handler(message):
        handled.append(message["private_id"])

    _consume(redis, handler)

    assert handled == []
    assert redis.lists["q"] == [RAW, later]
    assert redis.lists[processing_list("q")] == []


def test_a_result_in_hand_is_finished_before_the_consumer_ends():
    redis = FakeRedis("q", [RAW])
    handled: list[int] = []

    async def handler(message):
        stop_taking()
        await asyncio.sleep(0)
        handled.append(message["private_id"])

    _consume(redis, handler)

    assert handled == [7]
    assert redis.lists["q"] == []
    assert redis.lists[processing_list("q")] == []
