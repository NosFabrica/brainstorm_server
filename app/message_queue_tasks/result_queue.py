"""Reliable consumption of the graperank result queues.

The worker stores each queue's part of a result under its own `result_key` and
queues a small envelope pointing at it. Each consumer moves its message into
`<queue>:processing` while handling it, so a consumer killed mid-handler gets the
message back on restart. The payload is deleted once its message is acked.

A server that is stopping takes no more messages (`stop_taking`): the server
replacing it has already done its recovery, so a message taken now and not
finished would wait for the next server start.

Assumes one consumer per queue: recovery requeues everything in `:processing`.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable

import orjson

from app.core.loggr import loggr
from app.message_queue_tasks.result_extras import check_declared_extras
from app.message_queue_tasks.result_names import name_by_pubkey

logger = loggr.get_logger(__name__)

MAX_ATTEMPTS = 3
ON_LOST_RETRY_SECONDS = (1, 5, 25)
ATTEMPTS_TTL_SECONDS = 7 * 24 * 60 * 60
# One GET would make Redis buffer the whole payload. Chunks keep each reply small.
READ_CHUNK_BYTES = 8 * 1024 * 1024

# Short, so a consumer waiting on an empty queue notices `stop_taking` soon.
TAKE_TIMEOUT_SECONDS = 5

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
    """Requeue interrupted messages at the head, ahead of newer runs."""
    recovered = 0
    while await redis_client.lmove(processing_list(queue), queue, "RIGHT", "LEFT"):
        recovered += 1
    if recovered:
        logger.warning(f"{queue}: requeued {recovered} interrupted message(s)")
    return recovered


async def handle_one(
    redis_client, queue: str, raw: str, handler: Handler, on_lost: OnLost
) -> None:
    message = orjson.loads(raw)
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
    await recover_in_flight(redis_client, queue)
    while not _stopping:
        raw = await redis_client.blmove(
            queue, processing_list(queue), TAKE_TIMEOUT_SECONDS
        )
        if raw is None:
            continue
        if _stopping:
            await _put_back(redis_client, queue, raw)
            return
        await handle_one(redis_client, queue, raw, handler, on_lost)


async def _put_back(redis_client, queue: str, raw) -> None:
    """Back to the head, in one transaction: never lost, never in both lists."""
    async with redis_client.pipeline(transaction=True) as pipe:
        pipe.lpush(queue, raw)
        pipe.lrem(processing_list(queue), 1, raw)
        await pipe.execute()
