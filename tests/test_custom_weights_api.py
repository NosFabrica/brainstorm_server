"""Custom weights over the API: saved, read and deleted by an account whose
Policy includes score tuning, with everything a client needs to draw an editor
(the defaults, and each param's label, explanation and range)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.database import get_db
from app.schemas.graperank_schemas import GrapeRankPresetParams
from app.services import graperank_preset_service as presets
from app.services.algorithm_descriptors import descriptor_for

ROUTER = "app.routers.graperank.router"

WEIGHTS = {
    "rigor": 0.5,
    "attenuationFactor": 0.85,
    "followRating": 1.0,
    "followConfidence": 0.03,
    "muteRating": -0.1,
    "muteConfidence": 0.5,
    "reportRating": -0.1,
    "reportConfidence": 0.5,
    "followConfidenceOfObserver": 0.5,
    "verifiedFollowersInfluenceCutoff": 0.02,
    "verifiedReportersInfluenceCutoff": 0.1,
    "verifiedMutersInfluenceCutoff": 0.01,
}


@pytest.fixture
def api(client, monkeypatch):
    from app.api import app

    async def _fake_get_db():
        yield AsyncMock()

    app.dependency_overrides[get_db] = _fake_get_db
    calls = SimpleNamespace(
        save=AsyncMock(),
        clear=AsyncMock(),
        set_preset=AsyncMock(),
        stored_preset=AsyncMock(return_value="DEFAULT"),
        stored_custom=AsyncMock(return_value=None),
        algorithm=AsyncMock(return_value="graperank"),
    )
    for name, value in {
        "set_graperank_custom_params_by_pubkey_on_db": calls.save,
        "clear_graperank_custom_params_by_pubkey_on_db": calls.clear,
        "set_graperank_preset_by_pubkey_on_db": calls.set_preset,
        "get_graperank_preset_by_pubkey_on_db": calls.stored_preset,
        "get_graperank_custom_params_by_pubkey_on_db": calls.stored_custom,
        "get_score_algorithm_by_pubkey_on_db": calls.algorithm,
    }.items():
        monkeypatch.setattr(f"{ROUTER}.{name}", value)
    calls.client = client
    calls.allow = lambda allowed: monkeypatch.setattr(
        "app.services.score_tuning.get_scheduling_for_pubkey_on_db",
        AsyncMock(return_value=SimpleNamespace(score_tuning_included=allowed)),
    )
    calls.allow(True)
    return calls


def _refused(response) -> bool:
    return (
        response.status_code == 403
        and response.json()["detail"]["code"] == "SCORE_TUNING_NOT_INCLUDED"
    )


def test_an_account_that_may_tune_saves_its_weights(api, caller):
    response = api.client.put("/user/graperank/preset/custom", json=WEIGHTS)

    assert response.status_code == 204
    assert api.save.await_args.args[1:] == (caller.pubkey, WEIGHTS)


def test_saving_is_refused_without_score_tuning_even_for_an_admin(
    api, monkeypatch, caller
):
    monkeypatch.setattr(
        "app.core.admin_whitelist.get_whitelisted_pubkeys", lambda: {caller.pubkey}
    )
    api.allow(False)

    assert _refused(api.client.put("/user/graperank/preset/custom", json=WEIGHTS))
    api.save.assert_not_awaited()


@pytest.mark.parametrize(
    "bad, field",
    [
        ({**WEIGHTS, "rigor": 1.5}, "rigor"),
        ({k: v for k, v in WEIGHTS.items() if k != "muteRating"}, "muteRating"),
        ({**WEIGHTS, "extra": 1}, "extra"),
    ],
)
def test_a_missing_out_of_range_or_unknown_weight_names_the_field(api, bad, field):
    response = api.client.put("/user/graperank/preset/custom", json=bad)

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [["body", field]]
    api.save.assert_not_awaited()


def test_deleting_the_custom_set_moves_an_account_on_custom_to_default(api, caller):
    api.stored_preset.return_value = "CUSTOM"

    response = api.client.delete("/user/graperank/preset/custom")

    assert response.status_code == 204
    assert api.clear.await_args.args[1] == caller.pubkey
    assert api.set_preset.await_args.args[1:] == (caller.pubkey, "DEFAULT")


def test_deleting_leaves_a_built_in_preset_selected(api):
    api.stored_preset.return_value = "RESTRICTIVE"

    assert api.client.delete("/user/graperank/preset/custom").status_code == 204
    api.clear.assert_awaited_once()
    api.set_preset.assert_not_awaited()


def test_deleting_is_refused_without_score_tuning(api):
    api.allow(False)

    assert _refused(api.client.delete("/user/graperank/preset/custom"))
    api.clear.assert_not_awaited()


def test_selecting_custom_is_refused_without_score_tuning(api):
    api.allow(False)
    api.stored_custom.return_value = WEIGHTS

    assert _refused(api.client.put("/user/graperank/preset", json={"preset": "CUSTOM"}))
    api.set_preset.assert_not_awaited()


def test_selecting_a_built_in_preset_needs_no_score_tuning(api):
    api.allow(False)

    response = api.client.put("/user/graperank/preset", json={"preset": "RESTRICTIVE"})

    assert response.status_code == 200
    api.set_preset.assert_awaited_once()


def test_the_preset_read_says_custom_only_while_the_account_may_tune(api):
    api.stored_preset.return_value = "CUSTOM"

    assert api.client.get("/user/graperank/preset").json()["data"] == {
        "preset": "CUSTOM"
    }
    api.allow(False)
    assert api.client.get("/user/graperank/preset").json()["data"] == {
        "preset": "DEFAULT"
    }


def test_every_weight_has_a_label_an_explanation_and_its_range():
    schema = GrapeRankPresetParams.model_json_schema()
    for name, field in GrapeRankPresetParams.model_fields.items():
        described = schema["properties"][name]
        assert described["title"] and described["title"] != name, name
        assert len(described["description"]) > 20, name
        assert described["minimum"] == field.metadata[0].ge, name
        assert described["maximum"] == field.metadata[1].le, name
    assert set(schema["required"]) == set(GrapeRankPresetParams.model_fields)


def test_the_presets_read_carries_the_defaults_and_the_schema(monkeypatch):
    import asyncio

    columns = {
        "rigor": 0.5,
        "attenuation_factor": 0.85,
        "follow_rating": 1.0,
        "follow_confidence": 0.03,
        "mute_rating": -0.1,
        "mute_confidence": 0.5,
        "report_rating": -0.1,
        "report_confidence": 0.5,
        "follow_confidence_of_observer": 0.5,
        "verified_followers_influence_cutoff": 0.02,
        "verified_reporters_influence_cutoff": 0.1,
        "verified_muters_influence_cutoff": 0.01,
    }
    rows = [
        SimpleNamespace(id=name, **{**columns, "rigor": rigor})
        for name, rigor in (("DEFAULT", 0.5), ("PERMISSIVE", 0.3), ("RESTRICTIVE", 0.7))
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
    monkeypatch.setattr(presets, "may_tune", AsyncMock(return_value=True))
    monkeypatch.setattr(
        presets,
        "algorithms_offered",
        AsyncMock(return_value=[descriptor_for("graperank")]),
    )

    data = asyncio.run(presets.list_graperank_presets(AsyncMock(), "a" * 64))

    assert data.algorithm == "graperank"
    assert [a["name"] for a in data.algorithms] == ["graperank"]
    assert set(data.algorithms[0]) == {"name", "label", "explanation"}
    assert data.defaults == WEIGHTS
    assert data.paramsSchema == GrapeRankPresetParams.model_json_schema()
