"""Score tuning: a Policy flag, off by default, that lets an account choose its
algorithm and edit its weights. Admins get no bypass: they go through a Policy
like anyone else."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.database import get_db
from app.routers.admin.router import verify_admin_access
from app.schemas.request_body_schemas import CreateSchedulingBody
from app.services import graperank_preset_service as presets
from app.services import score_tuning

PK = "a" * 64


def _policy(score_tuning_included=False, **over):
    row = dict(
        id=1,
        name="Weekly",
        schedule_interval_seconds=604800,
        priority=0,
        enabled=True,
        is_default=True,
        manual_quota_limit=20,
        manual_quota_window_seconds=604800,
        is_public=False,
        support_included=False,
        score_tuning_included=score_tuning_included,
        ai_token_limit=None,
        ai_token_window_seconds=2592000,
    )
    row.update(over)
    return SimpleNamespace(**row)


@pytest.fixture
def admin_client(client):
    from app.api import app

    async def _fake_get_db():
        yield AsyncMock()

    app.dependency_overrides[verify_admin_access] = lambda: None
    app.dependency_overrides[get_db] = _fake_get_db
    yield client


def _on_policy(monkeypatch, policy):
    monkeypatch.setattr(
        score_tuning, "get_scheduling_for_pubkey_on_db", AsyncMock(return_value=policy)
    )


def test_a_new_policy_does_not_include_score_tuning():
    body = CreateSchedulingBody(name="Internal", schedule_interval_seconds=86400)
    assert body.score_tuning_included is False


def test_an_operator_can_create_a_policy_with_score_tuning(admin_client, monkeypatch):
    create = AsyncMock(return_value=_policy(id=6, score_tuning_included=True))
    monkeypatch.setattr(
        "app.routers.admin.scheduling.router.create_scheduling_on_db", create
    )

    response = admin_client.post(
        "/admin/scheduling",
        json={
            "name": "Tuning test",
            "schedule_interval_seconds": 86400,
            "score_tuning_included": True,
        },
    )

    assert response.status_code == 201
    assert create.await_args.kwargs["score_tuning_included"] is True
    assert response.json()["score_tuning_included"] is True


@pytest.mark.parametrize("included", [True, False])
def test_score_tuning_can_be_turned_on_and_off_on_a_policy(
    admin_client, monkeypatch, included
):
    update = AsyncMock(return_value=_policy(id=2, score_tuning_included=included))
    monkeypatch.setattr(
        "app.routers.admin.scheduling.router.scheduling_exists_on_db",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.routers.admin.scheduling.router.update_scheduling_on_db", update
    )

    response = admin_client.patch(
        "/admin/scheduling/2", json={"score_tuning_included": included}
    )

    assert response.status_code == 200
    assert update.await_args.kwargs == {"score_tuning_included": included}
    assert response.json()["score_tuning_included"] is included


def test_an_account_may_tune_only_when_its_policy_says_so(monkeypatch):
    _on_policy(monkeypatch, _policy(score_tuning_included=True))
    assert asyncio.run(score_tuning.may_tune(AsyncMock(), PK)) is True

    _on_policy(monkeypatch, _policy(score_tuning_included=False))
    assert asyncio.run(score_tuning.may_tune(AsyncMock(), PK)) is False


def test_an_account_with_no_policy_at_all_may_not_tune(monkeypatch):
    _on_policy(monkeypatch, None)
    assert asyncio.run(score_tuning.may_tune(AsyncMock(), PK)) is False


def test_an_admin_gets_no_bypass(monkeypatch):
    monkeypatch.setattr(
        "app.core.admin_whitelist.get_whitelisted_pubkeys", lambda: {PK}
    )
    _on_policy(monkeypatch, _policy(score_tuning_included=False))
    assert asyncio.run(score_tuning.may_tune(AsyncMock(), PK)) is False


def test_the_presets_read_says_whether_the_account_may_tune(monkeypatch):
    row = SimpleNamespace(
        id="DEFAULT",
        rigor=0.5,
        attenuation_factor=0.85,
        follow_rating=1.0,
        follow_confidence=0.03,
        mute_rating=-0.1,
        mute_confidence=0.5,
        report_rating=-0.1,
        report_confidence=0.5,
        follow_confidence_of_observer=0.5,
        verified_followers_influence_cutoff=0.02,
        verified_reporters_influence_cutoff=0.1,
        verified_muters_influence_cutoff=0.01,
    )
    rows = [
        SimpleNamespace(**{**vars(row), "id": name})
        for name in ("DEFAULT", "PERMISSIVE", "RESTRICTIVE")
    ]
    monkeypatch.setattr(presets, "get_all_presets_on_db", AsyncMock(return_value=rows))
    monkeypatch.setattr(
        presets,
        "get_graperank_custom_params_by_pubkey_on_db",
        AsyncMock(return_value=None),
    )

    monkeypatch.setattr(
        presets,
        "get_score_algorithm_by_pubkey_on_db",
        AsyncMock(return_value="graperank"),
    )

    monkeypatch.setattr(presets, "algorithms_offered", AsyncMock(return_value=[]))

    for allowed in (True, False):
        monkeypatch.setattr(presets, "may_tune", AsyncMock(return_value=allowed))
        data = asyncio.run(presets.list_graperank_presets(AsyncMock(), PK))
        assert data.canTune is allowed
        assert [p.id.value for p in data.presets] == [
            "DEFAULT",
            "PERMISSIVE",
            "RESTRICTIVE",
        ]
