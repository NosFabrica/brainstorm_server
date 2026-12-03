"""POST /user/graperank refuses, with nothing recorded, an Observer that has no
User id or no follows; only a queued run spends a GRAPERANK_POLICY slot."""

from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.core.database import get_db


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.setattr(settings, "user_ids_enabled", True)
    state = {"ids": {}, "follows": 0, "ids_error": None, "follows_error": None}

    async def _ids_for(pubkeys, create=True):
        assert create is False
        if state["ids_error"]:
            raise state["ids_error"]
        return {pk: state["ids"][pk] for pk in pubkeys if pk in state["ids"]}

    async def _has_grapevine(pubkey):
        if state["follows_error"]:
            raise state["follows_error"]
        return state["follows"] > 0

    monkeypatch.setattr("app.services.graperank_readiness.ids_for", _ids_for)
    monkeypatch.setattr(
        "app.services.graperank_readiness.has_grapevine", _has_grapevine
    )
    return state


@pytest.fixture
def trigger(client, monkeypatch, graph):
    from app.api import app

    async def _gen():
        yield AsyncMock()

    app.dependency_overrides[get_db] = _gen
    monkeypatch.setattr(settings, "block_frequent_graperank_requests", True)
    quota = AsyncMock(return_value=None)
    monkeypatch.setattr("app.routers.user.router.enforce_manual_quota", quota)
    block = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "app.services.user_service.select_latest_blocking_manual_request_at_on_db",
        block,
    )
    create = AsyncMock(return_value=None)
    monkeypatch.setattr("app.routers.user.router.create_brainstorm_request", create)
    return {
        "post": lambda: client.post("/user/graperank"),
        "create": create,
        "quota": quota,
        "block": block,
    }


def _ready(graph, caller):
    graph["ids"][caller.pubkey] = 7
    graph["follows"] = 1


def test_no_user_id_is_409_with_nothing_recorded(trigger, graph, caller):
    graph["follows"] = 5

    response = trigger["post"]()

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "FOLLOWS_NOT_READY"
    assert response.json()["detail"]["message"]
    assert trigger["create"].await_count == 0
    assert trigger["quota"].await_count == 0
    assert trigger["block"].await_count == 0


def test_id_without_follows_is_409(trigger, graph, caller):
    graph["ids"][caller.pubkey] = 7

    response = trigger["post"]()

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "FOLLOWS_NOT_READY"
    assert trigger["create"].await_count == 0


def test_ids_off_skips_the_id_step(trigger, graph, monkeypatch):
    monkeypatch.setattr(settings, "user_ids_enabled", False)
    graph["ids_error"] = AssertionError("ids_for called with ids off")
    graph["follows"] = 1

    assert trigger["post"]().status_code == 200


def test_ids_off_still_needs_follows(trigger, graph, monkeypatch):
    monkeypatch.setattr(settings, "user_ids_enabled", False)

    assert trigger["post"]().status_code == 409


@pytest.mark.parametrize("failing", ["ids_error", "follows_error"])
def test_a_failing_readiness_check_lets_the_run_queue(
    trigger, graph, caller, failing
):
    graph["ids"][caller.pubkey] = 7
    graph[failing] = RuntimeError("store down")

    response = trigger["post"]()

    assert response.status_code == 200
    assert trigger["create"].await_count == 1


def test_id_and_follows_queue_a_run(trigger, graph, caller):
    _ready(graph, caller)

    response = trigger["post"]()

    assert response.status_code == 200
    assert trigger["create"].await_count == 1


def test_only_queued_runs_spend_the_calculation_budget(trigger, graph, caller):
    refused = [trigger["post"]().status_code for _ in range(4)]
    _ready(graph, caller)
    queued = [trigger["post"]().status_code for _ in range(4)]

    assert refused == [409] * 4
    assert queued == [200, 200, 200, 429]
    assert trigger["create"].await_count == 3


def test_a_blocked_trigger_spends_no_budget(trigger, graph, caller):
    from app.utils.datetimes import utc_now

    _ready(graph, caller)
    trigger["block"].return_value = utc_now()
    blocked = [trigger["post"]().status_code for _ in range(4)]
    trigger["block"].return_value = None
    queued = [trigger["post"]().status_code for _ in range(4)]

    assert blocked == [403] * 4
    assert queued == [200, 200, 200, 429]


def test_31st_call_in_10_minutes_is_429(trigger, graph, client):
    from app.utils.rate_limiting.rate_limiting import rate_limit_graperank_calls_per_ip

    client.app.dependency_overrides.pop(rate_limit_graperank_calls_per_ip, None)

    statuses = [trigger["post"]().status_code for _ in range(31)]

    assert statuses == [409] * 30 + [429]
    assert "Retry-After" in trigger["post"]().headers
