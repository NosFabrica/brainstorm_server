"""Sign and publish one run's TAs in a child process.

Signing holds the GIL, so a full publish in the server's own process slows every
request for as long as it lasts. The child is this module run as a script: it
imports no settings and opens no database, and gets everything it needs on
stdin, the nsec and the relay sign-in key included. Neither is ever in its
arguments, its environment or a log line.

stdin, one JSON value a line: `{"url", "nsec", "connections"}` (and `"auth"`, the
relay sign-in, when there is one), then batches of `TaInput`s as
arrays, then batches of `{"deletes": [...]}`, then `{"end": true}`. The child signs
each batch as it reads it and reads at most `_READ_AHEAD` bytes further, so a slow
relay holds the parent's writes back and neither side holds the signed events.
stdin then stays open: EOF tells the child its parent is gone, and it exits. On
Linux the kernel ends it with its parent too, whatever it has read by then.
stdout: one JSON object, the result.
"""

import asyncio
import ctypes
import json
import os
import signal
import sys
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Any, NamedTuple

from nostr_sdk import Keys  # type: ignore

try:
    from uvloop import run as _run  # what uvicorn runs the server on
except ImportError:  # no uvloop for this platform
    from asyncio import run as _run

from app.message_queue_tasks.loop_probe import LoopProbe
from app.message_queue_tasks.relay_publisher import (
    RUN_CONNECT_PATIENCE_S,
    PublishAuth,
    PublishConfig,
    PublishStats,
    publish_events,
)
from app.message_queue_tasks.ta_signing import SignedEvent, TaInput, sign_publish_events

_ROOT = Path(__file__).resolve().parents[2]
_MODULE = "app.message_queue_tasks.publish_process"
# TaInputs per line: ~1ms to encode, ~100KB. Also deletions per line, a whole
# number of deletion events (`DELETION_COORDS_PER_EVENT`).
FEED_BATCH = 1000
_READ_AHEAD = 2 * 1024 * 1024


class PublishProcessDied(Exception):
    """The child ended without reporting a result."""


class ChildPublish(NamedTuple):
    stats: PublishStats
    sign_cpu: float
    rss_peak_mb: float | None


# --- the server's side ------------------------------------------------------


def _line(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode() + b"\n"


async def _feed(
    stdin: asyncio.StreamWriter,
    url: str,
    inputs: list[TaInput],
    deletion_observees: list[str],
    nsec: str,
    connections: int,
    auth: PublishAuth | None,
) -> None:
    try:
        header: dict[str, Any] = {"url": url, "nsec": nsec, "connections": connections}
        if auth:
            header["auth"] = {
                "secret_key": auth.secret_key,
                "relay_url": auth.relay_url,
            }
        stdin.write(_line(header))
        for start in range(0, len(inputs), FEED_BATCH):
            stdin.write(_line(inputs[start : start + FEED_BATCH]))
            await stdin.drain()
        for start in range(0, len(deletion_observees), FEED_BATCH):
            batch = deletion_observees[start : start + FEED_BATCH]
            stdin.write(_line({"deletes": batch}))
            await stdin.drain()
        stdin.write(_line({"end": True}))
        await stdin.drain()
    except Exception:
        # The child must not wait for lines that will not come.
        stdin.close()
        raise


async def publish_in_child(
    url: str,
    inputs: list[TaInput],
    deletion_observees: list[str],
    nsec: str,
    connections: int = PublishConfig.connections,
    auth: PublishAuth | None = None,
) -> ChildPublish:
    """`publish_events(url, sign_publish_events(...))` in a child process. Raises
    `PublishProcessDied` if the child ends without a result, and `RuntimeError`
    with its error if it failed. The child never outlives this call: a
    cancellation kills it."""
    # Its own session, so a Ctrl-C in a terminal reaches only the server.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        _MODULE,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        cwd=_ROOT,
        start_new_session=True,
    )
    assert process.stdin and process.stdout
    feed = asyncio.create_task(
        _feed(process.stdin, url, inputs, deletion_observees, nsec, connections, auth)
    )
    try:
        raw = await process.stdout.read()
    finally:
        try:
            process.kill()
        except ProcessLookupError:
            pass  # already ended
        feed.cancel()
        await asyncio.gather(feed, return_exceptions=True)
        await process.wait()
    try:
        result = json.loads(raw)
    except ValueError:
        raise PublishProcessDied(
            f"publish process ended without a result (exit {process.returncode})"
        ) from None
    if "error" in result:
        raise RuntimeError(f"publish process: {result['error']}")
    stats = PublishStats(
        **{**result["stats"], "rejected": Counter(result["stats"]["rejected"])}
    )
    return ChildPublish(stats, result["sign_cpu"], result["rss_peak_mb"])


# --- the child's side -------------------------------------------------------


async def _signed_events(
    stdin: asyncio.StreamReader, keys: Keys, sign_timing: dict[str, float]
) -> AsyncIterator[SignedEvent]:
    while True:
        line = await stdin.readline()
        if not line.endswith(b"\n"):
            raise EOFError("the server is gone")
        message = json.loads(line)
        inputs: list[TaInput] = []
        deletes: list[str] = []
        if isinstance(message, list):
            inputs = [TaInput(*row) for row in message]
        elif "deletes" in message:
            deletes = message["deletes"]
        else:
            return
        async for event in sign_publish_events(inputs, deletes, keys, sign_timing):
            yield event


def _die_with_parent() -> None:
    """The kernel kills this process when the thread that started it ends, for a
    server that is killed and can't do it. Before it has read anything, so a server
    gone by now left it at most a pipe's worth, then EOF."""
    if sys.platform == "linux":
        PR_SET_PDEATHSIG = 1
        ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGKILL)


async def _exit_with_parent(stdin: asyncio.StreamReader) -> None:
    await stdin.read()
    os._exit(1)


async def _run_child() -> dict[str, Any]:
    stdin = asyncio.StreamReader(limit=_READ_AHEAD // 2)  # it pauses at twice this
    await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(stdin), sys.stdin
    )
    header = json.loads(await stdin.readline())
    try:
        keys = Keys.parse(secret_key=header.pop("nsec"))
    except Exception:
        # Not the parser's own words: they could quote the key.
        return {"error": "the Assistant's key doesn't parse"}
    auth = header.pop("auth", None)
    if auth:
        try:
            Keys.parse(secret_key=auth["secret_key"])
        except Exception:
            return {"error": "the relay sign-in key doesn't parse"}
    sign_timing: dict[str, float] = {}
    watch: list[asyncio.Task] = []

    async def events() -> AsyncIterator[SignedEvent]:
        async for event in _signed_events(stdin, keys, sign_timing):
            yield event
        # Only now is stdin free to be watched for the parent's end.
        watch.append(asyncio.create_task(_exit_with_parent(stdin)))

    async with LoopProbe(interval_s=0.05, rss_every=1) as probe:
        stats = await publish_events(
            header["url"],
            events(),
            PublishConfig(
                connections=header["connections"],
                connect_patience_s=RUN_CONNECT_PATIENCE_S,
                auth=PublishAuth(**auth) if auth else None,
            ),
        )
    return {
        # A plain dict: `asdict` rebuilds a Counter from its pairs, counting those.
        "stats": {**asdict(stats), "rejected": dict(stats.rejected)},
        "sign_cpu": sign_timing.get("sign_cpu", 0.0),
        "rss_peak_mb": probe.rss_peak_mb,
    }


def main() -> None:
    _die_with_parent()
    # stdout is the result's alone: log lines, which the loggers send there, go
    # to stderr, the server's own.
    result_fd = os.dup(1)
    os.dup2(2, 1)
    try:
        result = _line(_run(_run_child()))
    except Exception as e:
        result = _line({"error": f"{type(e).__name__}: {e}"})
    with os.fdopen(result_fd, "wb") as out:
        out.write(result)


if __name__ == "__main__":
    main()
