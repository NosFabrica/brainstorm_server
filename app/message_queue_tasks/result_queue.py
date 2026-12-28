"""Reliable consumption of the graperank result queues.

The worker stores each queue's part of a result under its own `result_key` and
queues a small envelope pointing at it. Each consumer moves its message into
`<queue>:processing` while handling it and holds a lease on it, renewed until it
is done. A message there without a lease belongs to a consumer that was killed:
the next look requeues it. The payload is deleted once its message is acked.

A queue is worked through in order, one message at a time: a consumer that finds
another server's message in hand waits for it. On a rolling deploy the old server
finishes its run while the new one already serves; handled by both, the run would
go out twice, and the slower one would find its payload gone and mark it failed.

A server that is stopping takes no more messages (`stop_taking`).
"""

import asyncio
import time
from collections.abc import Awaitable, Callable

import orjson

from app.core.loggr import loggr
from app.message_queue_tasks.result_extras import check_declared_extras
from app.message_queue_tasks.result_names import name_by_pubkey
from app.services.leader_lock import INSTANCE_ID, release_leader

logger = loggr.get_logger(__name__)

MAX_ATTEMPTS = 3
ON_LOST_RETRY_SECONDS = (1, 5, 25)
ATTEMPTS_TTL_SECONDS = 7 * 24 * 60 * 60
# One GET would make Redis buffer the whole payload. Chunks keep each reply small.
READ_CHUNK_BYTES = 8 * 1024 * 1024

# Short, so a consumer waiting on an empty queue notices `stop_taking` soon.
TAKE_TIMEOUT_SECONDS = 5

# How long a killed consumer's message waits; several renewals fit, so one that
# Redis was too slow for loses nothing.
LEASE_TTL_SECONDS = 60
LEASE_RENEW_SECONDS = 15
# Between looks at a message another server has in hand.
HELD_POLL_SECONDS = 1

# Claims a taken message, and keeps it: also after the lease expired or Redis
# evicted it, if nobody has requeued the message meanwhile. 0 once somebody has.
# KEYS: processing list, lease. ARGV: message, holder, ttl ms.
_HOLD = """
local holder = redis.call('GET', KEYS[2])
if holder and holder ~= ARGV[2] then return 0 end
if not redis.call('LPOS', KEYS[1], ARGV[1]) then return 0 end
redis.call('SET', KEYS[2], ARGV[2], 'PX', ARGV[3])
return 1
"""
# KEYS: processing list, queue, lease. ARGV: message, holder. The holder's own
# lease doesn't protect it: a consumer looks only when it has nothing in hand.
_REQUEUE = """
local holder = redis.call('GET', KEYS[3])
if holder and holder ~= ARGV[2] then return 0 end
if redis.call('LREM', KEYS[1], 1, ARGV[1]) == 0 then return 0 end
redis.call('DEL', KEYS[3])
redis.call('LPUSH', KEYS[2], ARGV[1])
return 1
"""

Handler = Callable[[dict], Awaitable[None]]
OnLost = Callable[[dict, str], Awaitable[None]]


_stopping = False


def stop_taking() -> None:
    global _stopping
    _stopping = True


def is_stopping() -> bool:
    return _stopping


def processing_list(queue: str) -> str:
    return f"{queue}:processing"


def _attempts_key(queue: str, message: dict) -> str:
    return f"{queue}:attempts:{message.get('result_key') or message['private_id']}"


def _lease_key(queue: str, message: dict) -> str:
    return f"{queue}:lease:{message.get('result_key') or message['private_id']}"


async def _hold(redis_client, queue: str, raw, lease: str) -> bool:
    """Take or renew the lease on `raw`; False when it is no longer ours."""
    return bool(
        await redis_client.eval(
            _HOLD,
            2,
            processing_list(queue),
            lease,
            raw,
            INSTANCE_ID,
            LEASE_TTL_SECONDS * 1000,
        )
    )


async def _keep_holding(redis_client, queue: str, raw, lease: str) -> None:
    while True:
        await asyncio.sleep(LEASE_RENEW_SECONDS)
        try:
            await _hold(redis_client, queue, raw, lease)
        except Exception as e:
            logger.warning(f"{lease} not renewed: {e!r}")


async def read_payload(redis_client, key: str) -> bytearray | None:
    size = await redis_client.strlen(key)
    if not size:
        return None
    buf = bytearray()
    while len(buf) < size:
        # NEVER_DECODE: a chunk boundary can split a multi-byte character
        chunk = await redis_client.execute_command(
            "GETRANGE",
            key,
            len(buf),
            len(buf) + READ_CHUNK_BYTES - 1,
            NEVER_DECODE=True,
        )
        if not chunk:
            return None  # expired mid-read
        buf.extend(chunk)
    return buf


async def recover_in_flight(redis_client, queue: str) -> int:
    """Requeue the messages nobody holds at the head, ahead of newer runs."""
    recovered = 0
    for raw in reversed(await redis_client.lrange(processing_list(queue), 0, -1)):
        recovered += await redis_client.eval(
            _REQUEUE,
            3,
            processing_list(queue),
            queue,
            _lease_key(queue, orjson.loads(raw)),
            raw,
            INSTANCE_ID,
        )
    if recovered:
        logger.warning(f"{queue}: requeued {recovered} interrupted message(s)")
    return recovered


async def handle_one(
    redis_client, queue: str, raw: str, handler: Handler, on_lost: OnLost
) -> None:
    message = orjson.loads(raw)
    lease = _lease_key(queue, message)
    if not await _hold(redis_client, queue, raw, lease):
        return  # requeued by a consumer that looked between the take and now
    keeper = asyncio.create_task(_keep_holding(redis_client, queue, raw, lease))
    try:
        await _handle_held(redis_client, queue, raw, message, lease, handler, on_lost)
    finally:
        # However it ended: one that a stopping server didn't finish is requeued
        # at the next look, not a TTL later.
        keeper.cancel()
        await release_leader(redis_client, INSTANCE_ID, key=lease)


async def _handle_held(
    redis_client,
    queue: str,
    raw: str,
    message: dict,
    lease: str,
    handler: Handler,
    on_lost: OnLost,
) -> None:
    key = message.get("result_key")
    attempts_key = _attempts_key(queue, message)
    try:
        attempts = await redis_client.incr(attempts_key)
        await redis_client.expire(attempts_key, ATTEMPTS_TTL_SECONDS)
        if attempts > MAX_ATTEMPTS:
            reason = f"gave up after {MAX_ATTEMPTS} interrupted attempts"
            logger.error(f"{queue}: run={message['private_id']} {reason}")
            await on_lost(message, reason)
        elif key is None:
            # inline payload: failure results
            await handler(message)
        else:
            started = time.perf_counter()
            blob = await read_payload(redis_client, key)
            if blob is None:
                reason = f"result payload {key} missing (evicted or expired)"
                logger.error(f"{queue}: run={message['private_id']} {reason}")
                await on_lost(message, reason)
            else:
                size_mb = len(blob) / 1e6
                read = time.perf_counter()
                message["result"] = orjson.loads(blob)["result"]
                del blob
                parsed = time.perf_counter()
                check_declared_extras(message["result"])
                await name_by_pubkey(message["result"])
                named = time.perf_counter()
                await handler(message)
                done = time.perf_counter()
                logger.info(
                    f"{queue}: run={message['private_id']} payload={size_mb:.1f}MB "
                    f"read={read - started:.2f}s parse={parsed - read:.2f}s "
                    f"names={named - parsed:.2f}s handler={done - named:.2f}s"
                )
    except Exception as e:
        # No retry: a handler exception would fail the same way again. Close the
        # stage instead, or the run stays in-pipeline and holds scheduler admission.
        logger.error(e)
        await _close_stage(queue, message, on_lost, f"handler failed: {e}")

    if not await _hold(redis_client, queue, raw, lease):
        # Stalled past the TTL: another server has it now, payload included.
        logger.error(f"{queue}: run={message['private_id']} lease lost, not acked")
        return
    # Ack before delete: once acked the message is never redelivered.
    await redis_client.lrem(processing_list(queue), 1, raw)
    await redis_client.delete(attempts_key)
    if key is not None:
        await redis_client.delete(key)


async def _close_stage(queue: str, message: dict, on_lost: OnLost, reason: str) -> None:
    """`on_lost`, tried again: what broke the handler, Postgres restarting say,
    may break it too, and a stage left open holds the run in the pipeline until
    the stale sweep. Then acked all the same: handled again at some later start,
    an old result would overwrite a newer one."""
    for delay in (*ON_LOST_RETRY_SECONDS, None):
        try:
            await on_lost(message, reason)
            return
        except Exception as e:
            logger.error(
                f"{queue}: run={message.get('private_id')} on_lost failed: {e}"
            )
        if delay is not None:
            await asyncio.sleep(delay)


async def consume_result_queue(
    redis_client, queue: str, handler: Handler, on_lost: OnLost
) -> None:
    waiting = False
    while not _stopping:
        await recover_in_flight(redis_client, queue)
        if await redis_client.llen(processing_list(queue)):
            if not waiting:
                logger.info(f"{queue}: another server has a message in hand; waiting")
                waiting = True
            await asyncio.sleep(HELD_POLL_SECONDS)
            continue
        waiting = False
        raw = await redis_client.blmove(
            queue, processing_list(queue), TAKE_TIMEOUT_SECONDS
        )
        if raw is None:
            continue
        if _stopping:
            # To the head again. Whoever looks first does it: never lost, never twice.
            await recover_in_flight(redis_client, queue)
            return
        await handle_one(redis_client, queue, raw, handler, on_lost)
