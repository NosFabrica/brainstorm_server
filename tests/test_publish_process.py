"""The child process a large TA publish runs in: real processes, a relay in the
test. What must hold is that a child which dies, or is cancelled, never leaves
a run recorded as published, and that the nsec stays in memory."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
import websockets
from nostr_sdk import Event, Keys

from app.message_queue_tasks import publish_process
from app.message_queue_tasks.publish_process import (
    FEED_BATCH,
    PublishProcessDied,
    publish_in_child,
)
from app.message_queue_tasks.relay_publisher import PublishAuth, PublishConfig
from app.message_queue_tasks.ta_signing import DELETION_COORDS_PER_EVENT, TaInput

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT = 30


def _inputs(n: int) -> list[TaInput]:
    return [TaInput(f"{i:064x}", i % 101, i, 0, 0, 1) for i in range(n)]


class _Relay:
    def __init__(self, answer: bool = True):
        self.answer = answer
        self.events: list[dict] = []
        self.got_one = asyncio.Event()

    async def __call__(self, ws):
        async for raw in ws:
            event = json.loads(raw)[1]
            self.events.append(event)
            self.got_one.set()
            if self.answer:
                await ws.send(json.dumps(["OK", event["id"], True, ""]))


@pytest.fixture
def spawned(monkeypatch):
    """The child processes the code started, with the arguments it used."""
    started: list = []
    real = asyncio.create_subprocess_exec

    async def spy(*args, **kwargs):
        process = await real(*args, **kwargs)
        started.append((process, args, kwargs))
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    return started


async def _all_in_flight(relay):
    """The child has sent all it may without an answer, and read what it will."""
    most = PublishConfig.connections * PublishConfig.max_in_flight
    while len(relay.events) < most:
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.5)


def _with_relay(relay_answers: bool, body):
    async def run():
        relay = _Relay(relay_answers)
        async with websockets.serve(relay, "localhost", 0, compression=None) as server:
            port = server.sockets[0].getsockname()[1]
            return await asyncio.wait_for(
                body(relay, f"ws://localhost:{port}"), TIMEOUT
            )

    return asyncio.run(run())


def test_everything_is_signed_sent_and_counted(spawned):
    keys = Keys.generate()
    n = 2 * FEED_BATCH + 7

    async def body(relay, url):
        child = await publish_in_child(
            url, _inputs(n), ["gone"], keys.secret_key().to_hex()
        )
        return relay.events, child

    events, child = _with_relay(True, body)

    assert child.stats.n_events == child.stats.n_acked == n + 1
    assert not child.stats.aborted and child.stats.n_failed == 0
    assert child.stats.t_acked > 0 and child.sign_cpu > 0
    tas = [e for e in events if e["kind"] == 30382]
    assert {e["tags"][0][1] for e in tas} == {i.observee for i in _inputs(n)}
    deletion = next(e for e in events if e["kind"] == 5)
    assert deletion["tags"][0][1].endswith(":gone")
    for event in (tas[0], tas[-1], deletion):
        assert Event.from_json(json.dumps(event)).verify()
        assert event["pubkey"] == keys.public_key().to_hex()


def test_a_relay_that_rejects_some_is_counted_by_reason():
    """The reasons cross from the child as JSON: one that couldn't lost the whole
    result, and the server sent everything again."""

    async def run():
        refused: set[str] = set()

        async def relay(ws):
            async for raw in ws:
                event = json.loads(raw)[1]
                observee = event["tags"][0][1]
                ok = observee not in {i.observee for i in _inputs(3)}
                if not ok:
                    refused.add(observee)
                reason = "" if ok else "blocked: not here"
                await ws.send(json.dumps(["OK", event["id"], ok, reason]))

        async with websockets.serve(relay, "localhost", 0, compression=None) as server:
            port = server.sockets[0].getsockname()[1]
            child = await asyncio.wait_for(
                publish_in_child(
                    f"ws://localhost:{port}",
                    _inputs(10),
                    [],
                    Keys.generate().secret_key().to_hex(),
                ),
                TIMEOUT,
            )
        return refused, child.stats

    refused, stats = asyncio.run(run())
    assert len(refused) == 3
    assert (stats.n_events, stats.n_acked, stats.n_failed) == (10, 7, 3)
    assert set(stats.rejected) == {"blocked"} and stats.rejected["blocked"] >= 3


def test_the_nsec_is_in_neither_the_arguments_nor_the_environment(spawned):
    keys = Keys.generate()
    secrets = (keys.secret_key().to_hex(), keys.secret_key().to_bech32())

    async def body(relay, url):
        publish = asyncio.create_task(publish_in_child(url, _inputs(1), [], secrets[0]))
        await relay.got_one.wait()
        proc = Path(f"/proc/{spawned[0][0].pid}")
        seen = repr(spawned[0][1:])
        if proc.exists():
            seen += (proc / "cmdline").read_text() + (proc / "environ").read_text()
        publish.cancel()
        await asyncio.gather(publish, return_exceptions=True)
        return seen

    seen = _with_relay(False, body)
    assert not any(secret in seen for secret in secrets)


def test_a_child_killed_mid_publish_is_reported_dead(spawned):
    async def body(relay, url):
        publish = asyncio.create_task(
            # More than the pipe holds, so the parent is still feeding it.
            publish_in_child(url, _inputs(20 * FEED_BATCH), [], "11" * 32)
        )
        await relay.got_one.wait()
        spawned[0][0].kill()
        with pytest.raises(PublishProcessDied, match="without a result"):
            await publish

    _with_relay(False, body)


def test_cancelling_the_publish_ends_the_child(spawned):
    async def body(relay, url):
        publish = asyncio.create_task(
            publish_in_child(url, _inputs(20 * FEED_BATCH), [], "11" * 32)
        )
        await relay.got_one.wait()
        publish.cancel()
        with pytest.raises(asyncio.CancelledError):
            await publish
        assert spawned[0][0].returncode is not None

    _with_relay(False, body)


def test_input_that_cannot_be_encoded_does_not_leave_the_child_waiting(spawned):
    async def body(relay, url):
        with pytest.raises(RuntimeError, match="the server is gone"):
            await publish_in_child(url, [{1, 2}], [], "11" * 32)  # type: ignore

    _with_relay(True, body)


def test_a_key_that_does_not_parse_is_not_quoted():
    async def body(relay, url):
        with pytest.raises(RuntimeError) as error:
            await publish_in_child(url, _inputs(1), [], "not-a-key")
        assert "not-a-key" not in str(error.value)

    _with_relay(True, body)


@pytest.mark.parametrize("fed", ["part", "all"])
def test_a_child_whose_server_is_gone_exits(fed):
    """Fed part of its input, or all of it and waiting on a silent relay."""

    async def body(relay, url):
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            publish_process._MODULE,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=ROOT,
        )
        child.stdin.write(
            publish_process._line({"url": url, "nsec": "11" * 32, "connections": 4})
        )
        child.stdin.write(publish_process._line(_inputs(1)))
        if fed == "all":
            child.stdin.write(publish_process._line({"end": True}))
        await child.stdin.drain()
        await relay.got_one.wait()
        child.stdin.close()
        await asyncio.wait_for(child.wait(), 10)

    _with_relay(False, body)


def test_a_child_whose_server_was_killed_does_not_go_on():
    """With input left to sign: it must not publish beside the server that takes
    the run up again, where its late TAs would replace newer ones."""
    server = (
        "import asyncio, sys\n"
        "from app.message_queue_tasks import publish_process as p\n"
        "real = asyncio.create_subprocess_exec\n"
        "async def spy(*a, **k):\n"
        "    child = await real(*a, **k); print(child.pid, flush=True); return child\n"
        "asyncio.create_subprocess_exec = spy\n"
        "inputs = [p.TaInput(f'{i:064x}', 1, 1, 0, 0, 1) for i in range(20_000)]\n"
        "asyncio.run(p.publish_in_child(sys.argv[1], inputs, [], '11' * 32))\n"
    )

    async def body(relay, url):
        parent = await asyncio.create_subprocess_exec(
            sys.executable, "-c", server, url, stdout=subprocess.PIPE, cwd=ROOT
        )
        child = Path(f"/proc/{int(await parent.stdout.readline())}/stat")
        await _all_in_flight(relay)
        parent.kill()
        await parent.wait()
        async with asyncio.timeout(5):
            # Gone, or a zombie where nothing reaps orphans.
            while child.exists() and child.read_text().rsplit(") ")[1][0] != "Z":
                await asyncio.sleep(0.05)

    _with_relay(False, body)


def test_the_server_is_held_back_by_a_slow_relay():
    """The child reads no further ahead than it signs."""

    async def body(relay, url):
        n = 100 * FEED_BATCH
        publish = asyncio.create_task(publish_in_child(url, _inputs(n), [], "11" * 32))
        await _all_in_flight(relay)
        feeding = [t for t in asyncio.all_tasks() if "_feed" in repr(t.get_coro())]
        publish.cancel()
        await asyncio.gather(publish, return_exceptions=True)
        return feeding

    feeding = _with_relay(False, body)
    assert len(feeding) == 1


def test_many_deletions_are_each_sent_once(spawned):
    n = 2 * FEED_BATCH + 7
    gone = [f"{i:064x}" for i in range(n)]

    async def body(relay, url):
        child = await publish_in_child(url, _inputs(1), gone, "11" * 32)
        return relay.events, child

    events, child = _with_relay(True, body)
    coordinates = [
        tag[1] for e in events if e["kind"] == 5 for tag in e["tags"] if tag[0] == "a"
    ]
    assert sorted(c.rsplit(":", 1)[1] for c in coordinates) == gone
    assert child.stats.n_acked == 1 + -(-n // DELETION_COORDS_PER_EVENT)


def _publish_split(url, monkeypatch, n):
    from app.message_queue_tasks import upload_nostr_events as upload

    monkeypatch.setattr(upload.settings, "nostr_upload_ta_events_relay", url)
    monkeypatch.setattr(upload, "_process_count", lambda _n: 2)
    keys = Keys.generate()
    return upload._publish(
        _inputs(n), ["gone"], keys, keys.secret_key().to_hex(), {}, {}
    )


def test_two_children_publish_everything_though_one_is_killed(spawned, monkeypatch):
    n = 4 * FEED_BATCH

    async def body(relay, url):
        publish = asyncio.create_task(_publish_split(url, monkeypatch, n))
        await relay.got_one.wait()
        spawned[0][0].kill()
        return relay.events, await publish

    events, stats = _with_relay(True, body)

    assert stats.n_events == stats.n_acked == n + 1
    assert {e["tags"][0][1] for e in events if e["kind"] == 30382} == {
        i.observee for i in _inputs(n)
    }
    assert [e["kind"] for e in events].count(5) == 1 and events[-1]["kind"] == 5
    assert all(process.returncode is not None for process, *_ in spawned)


def test_cancelling_a_split_publish_ends_every_child(spawned, monkeypatch):
    async def body(relay, url):
        publish = asyncio.create_task(_publish_split(url, monkeypatch, 40 * FEED_BATCH))
        await relay.got_one.wait()
        publish.cancel()
        with pytest.raises(asyncio.CancelledError):
            await publish
        assert len(spawned) == 2
        assert all(process.returncode is not None for process, *_ in spawned)

    _with_relay(False, body)


def test_the_child_loads_no_settings_and_no_database():
    code = (
        "import sys, app.message_queue_tasks.publish_process;"
        "print([m for m in sys.modules if m.startswith('app.') or m == 'sqlalchemy'])"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env={}, capture_output=True, text=True
    )
    assert loaded.returncode == 0, loaded.stderr
    assert "ta_signing" in loaded.stdout
    for module in ("app.core.config", "app.core.database", "app.api", "sqlalchemy"):
        assert f"'{module}'" not in loaded.stdout


def test_the_child_signs_in_with_the_key_it_is_handed(spawned):
    """And that key, like the nsec, is in neither its arguments nor its environment."""
    auth_keys = Keys.generate()
    auth = PublishAuth(auth_keys.secret_key().to_hex(), "wss://scores.example")
    auths: list[dict] = []
    events: list[dict] = []

    async def relay(ws):
        await ws.send(json.dumps(["AUTH", "a-challenge"]))
        signed_in = False
        async for raw in ws:
            msg = json.loads(raw)
            if msg[0] == "AUTH":
                auths.append(msg[1])
                signed_in = True
                await ws.send(json.dumps(["OK", msg[1]["id"], True, ""]))
            elif signed_in:
                events.append(msg[1])
                await ws.send(json.dumps(["OK", msg[1]["id"], True, ""]))

    async def run():
        async with websockets.serve(relay, "localhost", 0, compression=None) as server:
            port = server.sockets[0].getsockname()[1]
            return await asyncio.wait_for(
                publish_in_child(
                    f"ws://localhost:{port}", _inputs(40), [], "11" * 32, auth=auth
                ),
                TIMEOUT,
            )

    result = asyncio.run(run())

    assert result.stats.n_acked == 40 and len(events) == 40
    assert auths and all(a["pubkey"] == auth_keys.public_key().to_hex() for a in auths)
    _, args, kwargs = spawned[0]
    assert auth.secret_key not in " ".join(map(str, args))
    assert auth.secret_key not in json.dumps(kwargs.get("env") or {})
