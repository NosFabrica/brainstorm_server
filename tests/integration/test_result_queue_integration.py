"""Result-queue lifecycle against a real Redis: each queue has its own
stored payload, deleted once handled, redelivered when a consumer dies."""

import asyncio
import json
import uuid
from contextlib import contextmanager

import pytest

from app.core.redis_db import get_redis_client
from app.message_queue_tasks import result_queue
from app.message_queue_tasks.result_queue import (
    MAX_ATTEMPTS,
    consume_result_queue,
    handle_one,
    processing_list,
    read_payload,
    recover_in_flight,
)

pytestmark = pytest.mark.integration

RESULT = {"scorecards": None, "duration_seconds": 1.0, "success": True}


def with_redis(test):
    """Run an async test body with a fresh client and a key prefix it cleans up."""

    def run():
        async def body():
            client = get_redis_client()
            prefix = f"test:rq:{uuid.uuid4().hex}"
            try:
                await test(client, prefix)
            finally:
                keys = [k async for k in client.scan_iter(f"{prefix}*", count=100_000)]
                if keys:
                    await client.delete(*keys)
                await client.aclose()

        asyncio.run(body())

    run.__name__ = (
        test.__name__
    )  # not functools.wraps: pytest would read test's args as fixtures
    return run


async def _publish(client, prefix, queue, private_id=7):
    """What the Java worker's ResultPayload.publish writes: one queue's part of a run."""
    key = f"{prefix}:result:{private_id}:{uuid.uuid4().hex}"
    await client.set(key, json.dumps({"result": RESULT}))
    envelope = json.dumps({"private_id": private_id, "result_key": key})
    await client.rpush(queue, envelope)
    return key, envelope


async def _take(client, queue):
    return await client.lmove(queue, processing_list(queue), "LEFT", "RIGHT")


class Recorder:
    def __init__(self, raises=False):
        self.handled, self.lost, self.raises = [], [], raises

    async def handler(self, message):
        self.handled.append(message)
        if self.raises:
            raise RuntimeError("boom")

    async def on_lost(self, message, reason):
        self.lost.append(reason)


@with_redis
async def test_a_queues_payload_is_deleted_once_handled(client, prefix):
    a, b = f"{prefix}:a", f"{prefix}:b"
    key_a, _ = await _publish(client, prefix, a)
    key_b, _ = await _publish(client, prefix, b)
    rec = Recorder()

    await handle_one(client, a, await _take(client, a), *_fns(rec))

    assert rec.handled[-1]["result"] == RESULT
    assert await client.exists(key_a) == 0
    assert await client.exists(key_b) == 1  # the other queue's own payload
    assert await client.llen(processing_list(a)) == 0


@with_redis
async def test_handler_exception_still_acks_and_releases(client, prefix):
    q = f"{prefix}:q"
    key, _ = await _publish(client, prefix, q)

    rec = Recorder(raises=True)
    await handle_one(client, q, await _take(client, q), *_fns(rec))

    assert rec.lost and "boom" in rec.lost[0]
    assert await client.exists(key) == 0
    assert await client.llen(processing_list(q)) == 0


@with_redis
async def test_missing_payload_fails_loudly_without_calling_handler(client, prefix):
    q = f"{prefix}:q"
    key, _ = await _publish(client, prefix, q)
    await client.delete(key)
    rec = Recorder()

    await handle_one(client, q, await _take(client, q), *_fns(rec))

    assert rec.handled == []
    assert "missing" in rec.lost[0]


@with_redis
async def test_interrupted_message_is_requeued_ahead_of_newer_runs(client, prefix):
    q = f"{prefix}:q"
    _, first = await _publish(client, prefix, q, private_id=1)
    await _take(client, q)  # consumer dies holding it
    _, second = await _publish(client, prefix, q, private_id=2)

    assert await recover_in_flight(client, q) == 1
    assert await client.lrange(q, 0, -1) == [first, second]
    assert await client.llen(processing_list(q)) == 0


@with_redis
async def test_gives_up_after_repeated_interruptions(client, prefix):
    q = f"{prefix}:q"
    key, _ = await _publish(client, prefix, q)
    raw = await _take(client, q)
    await client.set(f"{q}:attempts:{key}", MAX_ATTEMPTS)  # died MAX times
    rec = Recorder()

    await handle_one(client, q, raw, *_fns(rec))

    assert rec.handled == []
    assert "gave up" in rec.lost[0]
    assert await client.exists(key) == 0


@with_redis
async def test_inline_payload_still_processes(client, prefix):
    q = f"{prefix}:q"
    raw = json.dumps({"private_id": 9, "result": RESULT})
    await client.rpush(q, raw)
    rec = Recorder()

    await handle_one(client, q, await _take(client, q), *_fns(rec))

    assert rec.handled[0]["result"] == RESULT
    assert await client.llen(processing_list(q)) == 0
    assert await client.exists(f"{q}:attempts:9") == 0


@with_redis
async def test_chunked_read_survives_multibyte_split(client, prefix):
    key = f"{prefix}:blob"
    value = ("é" * 7 + "x") * 50  # 2-byte chars straddle 5-byte chunk boundaries
    await client.set(key, value)
    original = result_queue.READ_CHUNK_BYTES
    result_queue.READ_CHUNK_BYTES = 5
    try:
        assert (await read_payload(client, key)).decode() == value
    finally:
        result_queue.READ_CHUNK_BYTES = original
    assert await read_payload(client, f"{prefix}:absent") is None


@contextmanager
def _another_server():
    """What runs in the block runs as a second server."""
    own = result_queue.INSTANCE_ID
    result_queue.INSTANCE_ID = "another"
    try:
        yield
    finally:
        result_queue.INSTANCE_ID = own


def _in_hand(client, queue, raw):
    """A handler under way on `raw`, and the event that lets it finish."""
    started, finish, rec = asyncio.Event(), asyncio.Event(), Recorder()

    async def handler(message):
        started.set()
        await finish.wait()
        await rec.handler(message)

    task = asyncio.create_task(handle_one(client, queue, raw, handler, rec.on_lost))
    return task, started, finish, rec


@with_redis
async def test_a_starting_server_leaves_a_message_another_has_in_hand(client, prefix):
    """A rolling deploy: the old server is mid-publish when the new one starts."""
    q = f"{prefix}:q"
    key, _ = await _publish(client, prefix, q)
    raw = await _take(client, q)
    task, started, finish, rec = _in_hand(client, q, raw)
    await started.wait()

    with _another_server():
        assert await recover_in_flight(client, q) == 0
    assert await client.llen(q) == 0

    finish.set()
    await task
    assert len(rec.handled) == 1 and rec.lost == []
    assert await client.exists(key) == 0
    assert [k async for k in client.scan_iter(f"{prefix}*")] == []  # nor a lease


@with_redis
async def test_a_consumer_waits_for_the_other_servers_message(client, prefix):
    q = f"{prefix}:q"
    key, raw = await _publish(client, prefix, q, private_id=1)
    await _take(client, q)
    with _another_server():
        assert await result_queue._hold(client, q, raw, f"{q}:lease:{key}")
    await _publish(client, prefix, q, private_id=2)
    rec = Recorder()

    poll, result_queue.HELD_POLL_SECONDS = result_queue.HELD_POLL_SECONDS, 0.01
    consumer = asyncio.create_task(consume_result_queue(client, q, *_fns(rec)))
    try:
        await asyncio.sleep(0.2)
        assert rec.handled == []  # run 2 may be the same Observer's
        await client.lrem(processing_list(q), 1, raw)  # the other server is done
        async with asyncio.timeout(5):
            while not rec.handled:
                await asyncio.sleep(0.01)
    finally:
        result_queue.HELD_POLL_SECONDS = poll
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    assert [m["private_id"] for m in rec.handled] == [2]


@with_redis
async def test_a_message_whose_server_died_is_requeued_when_its_lease_runs_out(
    client, prefix
):
    q = f"{prefix}:q"
    key, raw = await _publish(client, prefix, q)
    await _take(client, q)
    with _another_server():
        assert await result_queue._hold(client, q, raw, f"{q}:lease:{key}")
    assert await recover_in_flight(client, q) == 0
    assert 0 < await client.pttl(f"{q}:lease:{key}") <= 60_000

    await client.pexpire(f"{q}:lease:{key}", 1)
    await asyncio.sleep(0.01)

    assert await recover_in_flight(client, q) == 1


@with_redis
async def test_a_cut_off_handler_leaves_its_message_to_be_taken_at_once(client, prefix):
    q = f"{prefix}:q"
    await _publish(client, prefix, q)
    raw = await _take(client, q)
    task, started, _, _ = _in_hand(client, q, raw)
    await started.wait()

    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    with _another_server():
        assert await recover_in_flight(client, q) == 1


@with_redis
async def test_a_lease_is_renewed_while_the_handler_runs(client, prefix):
    q = f"{prefix}:q"
    key, _ = await _publish(client, prefix, q)
    raw = await _take(client, q)
    every, result_queue.LEASE_RENEW_SECONDS = result_queue.LEASE_RENEW_SECONDS, 0.01
    try:
        task, started, finish, _ = _in_hand(client, q, raw)
        await started.wait()
        await client.delete(f"{q}:lease:{key}")  # evicted: Redis runs allkeys-lru
        await asyncio.sleep(0.1)
        assert await client.pttl(f"{q}:lease:{key}") > 50_000
        finish.set()
        await task
    finally:
        result_queue.LEASE_RENEW_SECONDS = every


@with_redis
async def test_a_stalled_server_does_not_ack_what_another_has_taken(client, prefix):
    q = f"{prefix}:q"
    key, _ = await _publish(client, prefix, q)
    raw = await _take(client, q)
    task, started, finish, _ = _in_hand(client, q, raw)
    await started.wait()
    await client.delete(f"{q}:lease:{key}")
    with _another_server():
        assert await recover_in_flight(client, q) == 1
        assert await _take(client, q) == raw
        assert await result_queue._hold(client, q, raw, f"{q}:lease:{key}")

    finish.set()
    await task

    assert await client.exists(key) == 1  # the other's payload
    assert await client.lrange(processing_list(q), 0, -1) == [raw]
    assert await client.get(f"{q}:lease:{key}") == "another"


def _fns(rec):
    return rec.handler, rec.on_lost
