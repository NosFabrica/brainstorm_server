"""Choosing a score algorithm: an account that may tune picks from the ones it
is offered. `graperank_jacobi` and `graperank_v2` are offered to
admin accounts only."""

import asyncio
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from app.core.database import get_db
from app.services import algorithm_descriptors as descriptors
from app.services import score_tuning
from app.services.algorithm_descriptors import descriptor_for

ROUTER = "app.routers.score_algorithm.router"


@pytest.fixture
def api(client, monkeypatch, caller):
    from app.api import app

    async def _fake_get_db():
        yield AsyncMock()

    app.dependency_overrides[get_db] = _fake_get_db
    calls = SimpleNamespace(
        client=client,
        set_algorithm=AsyncMock(),
        set_preset=AsyncMock(),
        clear_custom=AsyncMock(),
        current=AsyncMock(return_value="graperank"),
    )
    for name, value in {
        "set_score_algorithm_by_pubkey_on_db": calls.set_algorithm,
        "set_graperank_preset_by_pubkey_on_db": calls.set_preset,
        "clear_graperank_custom_params_by_pubkey_on_db": calls.clear_custom,
        "get_score_algorithm_by_pubkey_on_db": calls.current,
    }.items():
        monkeypatch.setattr(f"{ROUTER}.{name}", value)

    def allow(allowed: bool) -> None:
        monkeypatch.setattr(
            score_tuning,
            "get_scheduling_for_pubkey_on_db",
            AsyncMock(return_value=SimpleNamespace(score_tuning_included=allowed)),
        )

    def admin(is_admin: bool) -> None:
        monkeypatch.setattr(
            score_tuning,
            "get_whitelisted_pubkeys",
            lambda: {caller.pubkey} if is_admin else set(),
        )

    calls.allow, calls.admin = allow, admin
    allow(True)
    admin(False)
    return calls


def _code(response) -> str:
    return response.json()["detail"]["code"]


def test_each_algorithm_says_who_it_is_offered_to_and_explains_itself():
    assert descriptor_for("graperank").admins_only is False
    assert descriptor_for("graperank_jacobi").admins_only is True
    assert descriptor_for("graperank_v2").admins_only is True
    for name in ("graperank", "graperank_jacobi", "graperank_v2"):
        described = descriptor_for(name)
        assert described.label and len(described.explanation) > 20


def test_an_account_that_may_tune_is_offered_graperank_only(api, caller):
    offered = asyncio.run(score_tuning.algorithms_offered(AsyncMock(), caller.pubkey))
    assert [d.name for d in offered] == ["graperank"]


def test_an_admin_that_may_tune_is_also_offered_the_admin_only_ones(api, caller):
    api.admin(True)
    offered = asyncio.run(score_tuning.algorithms_offered(AsyncMock(), caller.pubkey))
    assert [d.name for d in offered] == [
        "graperank",
        "graperank_jacobi",
        "graperank_v2",
    ]


def test_who_is_an_admin_does_not_depend_on_the_apps_startup(monkeypatch):
    from app.core import admin_whitelist
    from app.core.config import settings

    admin = "d" * 64
    monkeypatch.setattr(admin_whitelist, "_whitelisted_pubkeys", set())
    monkeypatch.setattr(settings, "admin_whitelisted_pubkeys", admin)

    # A script that queues runs must see the same admins as the server does, or
    # it queues an admin-only algorithm as `graperank` and the result is dropped.
    assert admin_whitelist.get_whitelisted_pubkeys() == {admin}
    assert score_tuning.is_offered(descriptor_for("graperank_jacobi"), admin)


def test_an_admin_without_score_tuning_is_offered_nothing(api, caller):
    api.admin(True)
    api.allow(False)
    assert (
        asyncio.run(score_tuning.algorithms_offered(AsyncMock(), caller.pubkey)) == []
    )


def test_an_admin_switches_to_an_admin_only_algorithm(api, caller):
    api.admin(True)

    response = api.client.put(
        "/user/score-algorithm", json={"algorithm": "graperank_jacobi"}
    )

    assert response.status_code == 200
    assert response.json()["data"] == {"algorithm": "graperank_jacobi"}
    assert api.set_algorithm.await_args.args[1:] == (caller.pubkey, "graperank_jacobi")
    # Same params: the preset and the custom weights carry over.
    api.set_preset.assert_not_awaited()
    api.clear_custom.assert_not_awaited()


def test_switching_is_refused_without_score_tuning(api):
    api.allow(False)

    response = api.client.put("/user/score-algorithm", json={"algorithm": "graperank"})

    assert response.status_code == 403
    assert _code(response) == "SCORE_TUNING_NOT_INCLUDED"
    api.set_algorithm.assert_not_awaited()


def test_an_algorithm_the_account_is_not_offered_is_refused(api):
    response = api.client.put(
        "/user/score-algorithm", json={"algorithm": "graperank_jacobi"}
    )

    assert response.status_code == 403
    assert _code(response) == "ALGORITHM_NOT_OFFERED"
    api.set_algorithm.assert_not_awaited()


def test_an_algorithm_the_server_does_not_know_is_refused(api):
    response = api.client.put("/user/score-algorithm", json={"algorithm": "pagerank"})

    assert response.status_code == 404
    assert _code(response) == "UNKNOWN_ALGORITHM"
    api.set_algorithm.assert_not_awaited()


def test_switching_to_an_algorithm_with_other_params_resets_the_preset(
    api, monkeypatch, caller
):
    class OtherParams(BaseModel):
        depth: int = 3

    other = dataclasses.replace(
        descriptor_for("graperank"),
        name="by_distance",
        params_model=OtherParams,
        admins_only=False,
    )
    monkeypatch.setitem(descriptors._DESCRIPTORS, "by_distance", other)

    response = api.client.put(
        "/user/score-algorithm", json={"algorithm": "by_distance"}
    )

    assert response.status_code == 200
    assert api.set_preset.await_args.args[1:] == (caller.pubkey, "DEFAULT")
    api.clear_custom.assert_awaited_once()
