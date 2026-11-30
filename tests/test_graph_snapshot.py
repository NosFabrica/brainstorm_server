"""The server asks the GrapeRank worker for a fresh graph snapshot: on an
interval, and when a person or an admin asks for a run. An admin may name the
graph a run reads (`worker_graph`), for benches."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.core.database import get_db
from app.cronjobs.graph_snapshot_refresh import graph_snapshot_refresh_cronjob
from app.routers.admin.router import verify_admin_access
from app.services.graph_snapshot import (
    REFRESH_TICK_KEY,
    WANTED_KEY,
    request_on_interval,
)
from app.services.scheduler_lanes import enqueue_calc_request

OBSERVER = "a" * 64


class _FakeRedis:
    def __init__(self):
        self.values = {}
        self.pushed = []

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def rpush(self, lane, message):
        self.pushed.append(message)


def test_one_request_per_interval():
    redis = _FakeRedis()
    assert asyncio.run(request_on_interval(300, redis)) is True
    assert WANTED_KEY in redis.values
    del redis.values[WANTED_KEY]
    assert asyncio.run(request_on_interval(300, redis)) is False
    assert WANTED_KEY not in redis.values
    del redis.values[REFRESH_TICK_KEY]  # the interval passed
    assert asyncio.run(request_on_interval(300, redis)) is True


def test_the_refresh_is_off_at_zero(monkeypatch):
    monkeypatch.setattr(settings, "graph_snapshot_refresh_seconds", 0)
    asked = AsyncMock()
    monkeypatch.setattr("app.cronjobs.graph_snapshot_refresh.request_on_interval", asked)
    asyncio.run(graph_snapshot_refresh_cronjob())
    asked.assert_not_awaited()


def _enqueue(monkeypatch, trigger_source, worker_graph=None, redis=None):
    monkeypatch.setattr(settings, "scheduler_enabled", False)
    monkeypatch.setattr(
        "app.services.scheduler_lanes.select_compromised_pubkeys_on_db",
        AsyncMock(return_value=set()),
    )
    monkeypatch.setattr(
        "app.services.scheduler_lanes.get_scheduling_for_pubkey_on_db",
        AsyncMock(return_value=None),
    )
    redis = redis or _FakeRedis()
    monkeypatch.setattr("app.services.scheduler_lanes.redis_client", redis)
    instance = SimpleNamespace(
        model_dump=lambda mode=None: {"private_id": 7, "parameters": OBSERVER},
        model_dump_json=lambda: json.dumps({"private_id": 7, "parameters": OBSERVER}),
    )
    asyncio.run(
        enqueue_calc_request(
            AsyncMock(), instance, OBSERVER, trigger_source, None, worker_graph
        )
    )
    return redis


@pytest.mark.parametrize("source", ["manual", "admin"])
def test_a_run_someone_asked_for_asks_for_a_fresh_snapshot(monkeypatch, source):
    assert WANTED_KEY in _enqueue(monkeypatch, source).values


@pytest.mark.parametrize("source", ["scheduled", "periodic"])
def test_scheduled_and_periodic_runs_do_not(monkeypatch, source):
    assert WANTED_KEY not in _enqueue(monkeypatch, source).values


def test_a_failed_request_still_queues_the_run(monkeypatch):
    class _Failing(_FakeRedis):
        async def set(self, *args, **kwargs):
            raise ConnectionError("redis busy")

    redis = _enqueue(monkeypatch, "manual", redis=_Failing())
    assert len(redis.pushed) == 1


def test_worker_graph_rides_on_the_message_only_when_named(monkeypatch):
    named = _enqueue(monkeypatch, "admin", worker_graph="snapshot")
    assert json.loads(named.pushed[0])["worker_graph"] == "snapshot"
    plain = _enqueue(monkeypatch, "admin")
    assert "worker_graph" not in json.loads(plain.pushed[0])


@pytest.fixture
def admin_client(client):
    async def _fake_get_db():
        yield AsyncMock()

    from app.api import app

    app.dependency_overrides[verify_admin_access] = lambda: None
    app.dependency_overrides[get_db] = _fake_get_db
    yield client


def _nsec_row():
    from datetime import datetime

    from nostr_sdk import Keys

    return SimpleNamespace(
        pubkey=OBSERVER,
        nsec=Keys.generate().secret_key().to_hex(),
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )


def _trigger(admin_client, monkeypatch, query=""):
    create = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "app.routers.brainstorm_pubkey.router.select_brainstorm_nsec_by_pubkey_on_db",
        AsyncMock(return_value=_nsec_row()),
    )
    monkeypatch.setattr(
        "app.routers.brainstorm_pubkey.router.create_brainstorm_request", create
    )
    response = admin_client.post(
        f"/admin/brainstormPubkey/{OBSERVER}/trigger_graperank{query}"
    )
    return response, create


def test_an_admin_names_the_graph(admin_client, monkeypatch):
    response, create = _trigger(admin_client, monkeypatch, "?worker_graph=neo4j")
    assert response.status_code == 200
    assert create.await_args.kwargs["worker_graph"] == "neo4j"


def test_without_a_name_the_worker_chooses(admin_client, monkeypatch):
    response, create = _trigger(admin_client, monkeypatch)
    assert response.status_code == 200
    assert create.await_args.kwargs["worker_graph"] is None


def test_an_unknown_graph_is_refused(admin_client, monkeypatch):
    response, create = _trigger(admin_client, monkeypatch, "?worker_graph=redis")
    assert response.status_code == 422
    create.assert_not_awaited()
