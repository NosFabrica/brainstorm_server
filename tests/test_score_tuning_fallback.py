"""Losing score tuning falls back, and getting it back restores.

An account that may no longer tune (flag switched off on its Policy, a lapsed
subscription back on the default Policy, moved by an admin) runs on `graperank`
with its last built-in preset, Default if it was on Custom. Nothing stored is
rewritten: with the flag back, the saved choices apply again."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import Settings, settings
from app.schemas.graperank_schemas import GrapeRankPresetTemplate as Preset
from app.services import brainstorm_request_service as service
from app.services import graperank_preset_service as presets
from app.services import score_tuning

PK = "a" * 64
WEIGHTS = {
    "rigor": 0.9,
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
DEFAULT_ROW = SimpleNamespace(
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


@pytest.fixture
def account(monkeypatch):
    state = SimpleNamespace(tuning=True, admin=False)
    monkeypatch.setattr(
        score_tuning,
        "get_scheduling_for_pubkey_on_db",
        AsyncMock(
            side_effect=lambda db, pk: SimpleNamespace(
                score_tuning_included=state.tuning
            )
        ),
    )
    monkeypatch.setattr(
        score_tuning, "get_whitelisted_pubkeys", lambda: {PK} if state.admin else set()
    )
    monkeypatch.setattr(
        presets,
        "get_graperank_custom_params_by_pubkey_on_db",
        AsyncMock(return_value=WEIGHTS),
    )
    monkeypatch.setattr(
        presets, "get_preset_on_db", AsyncMock(return_value=DEFAULT_ROW)
    )
    return state


def _resolve(preset):
    return asyncio.run(presets.resolve_preset_params(AsyncMock(), preset, PK))


def test_custom_weights_are_used_while_the_account_may_tune(account):
    effective, params = _resolve(Preset.CUSTOM)
    assert effective == Preset.CUSTOM and params.rigor == 0.9


def test_an_account_on_custom_that_lost_tuning_runs_on_default(account):
    account.tuning = False
    effective, params = _resolve(Preset.CUSTOM)
    assert effective == Preset.DEFAULT and params.rigor == 0.5


def test_getting_tuning_back_restores_the_saved_weights(account):
    account.tuning = False
    _resolve(Preset.CUSTOM)
    account.tuning = True
    effective, params = _resolve(Preset.CUSTOM)
    assert effective == Preset.CUSTOM and params.rigor == 0.9


def test_a_built_in_preset_is_kept_whether_or_not_the_account_may_tune(
    account, monkeypatch
):
    account.tuning = False
    asked = AsyncMock(side_effect=AssertionError("tuning is not asked for a built-in"))
    monkeypatch.setattr(presets, "may_tune", asked)
    effective, _ = _resolve(Preset.RESTRICTIVE)
    assert effective == Preset.RESTRICTIVE


def _effective(stored: str) -> str:
    return asyncio.run(score_tuning.effective_algorithm(AsyncMock(), PK, stored))


def test_a_chosen_algorithm_is_used_while_the_account_may_pick_it(account):
    account.admin = True
    assert _effective("graperank_jacobi") == "graperank_jacobi"


def test_a_chosen_algorithm_falls_back_when_tuning_is_lost(account):
    account.admin = True
    account.tuning = False
    assert _effective("graperank_jacobi") == "graperank"


def test_an_admin_only_algorithm_falls_back_when_the_account_stops_being_admin(
    account,
):
    account.admin = False
    assert _effective("graperank_jacobi") == "graperank"


def test_an_algorithm_the_server_no_longer_declares_falls_back(account):
    assert _effective("retired_algorithm") == "graperank"


def test_the_default_algorithm_needs_no_check(account, monkeypatch):
    monkeypatch.setattr(
        score_tuning,
        "may_tune",
        AsyncMock(side_effect=AssertionError("not asked for graperank")),
    )
    assert _effective("graperank") == "graperank"


def _runs_on(stored: str) -> str:
    return asyncio.run(score_tuning.run_algorithm(AsyncMock(), PK, stored))


def test_the_standard_scoring_is_graperank_unless_set():
    assert Settings.model_fields["standard_score_algorithm"].default == "graperank"


def test_an_account_on_graperank_is_scored_with_the_standard_algorithm(
    account, monkeypatch
):
    monkeypatch.setattr(settings, "standard_score_algorithm", "graperank")
    assert _runs_on("graperank") == "graperank"
    monkeypatch.setattr(settings, "standard_score_algorithm", "graperank_v2")
    assert _runs_on("graperank") == "graperank_v2"
    # What the account is on, and is shown, stays its choice.
    assert _effective("graperank") == "graperank"


def test_an_account_that_falls_back_is_scored_with_the_standard_algorithm(
    account, monkeypatch
):
    monkeypatch.setattr(settings, "standard_score_algorithm", "graperank_v2")
    assert _runs_on("graperank_jacobi") == "graperank_v2"
    assert _runs_on("retired_algorithm") == "graperank_v2"


def test_an_account_moved_to_another_algorithm_keeps_it(account, monkeypatch):
    account.admin = True
    monkeypatch.setattr(settings, "standard_score_algorithm", "graperank_v2")
    assert _runs_on("graperank_jacobi") == "graperank_jacobi"


def test_a_run_snapshots_the_algorithm_the_account_may_use_now(monkeypatch):
    create_row = AsyncMock(return_value=SimpleNamespace(private_id=1))
    for name, value in {
        "select_compromised_on_db": AsyncMock(return_value=None),
        "select_blocked_on_db": AsyncMock(return_value=None),
        "fetch_designated_pubkeys": AsyncMock(return_value=[]),
        "get_graperank_preset_by_pubkey_on_db": AsyncMock(return_value=None),
        "get_score_algorithm_by_pubkey_on_db": AsyncMock(
            return_value="graperank_jacobi"
        ),
        "run_algorithm": AsyncMock(return_value="graperank"),
        "resolve_preset_params": AsyncMock(
            return_value=(Preset.DEFAULT, SimpleNamespace(model_dump=lambda: {}))
        ),
        "create_brainstorm_request_on_db": create_row,
        "count_brainstorm_requests_with_priority_over_one_on_db": AsyncMock(
            return_value=0
        ),
        "brainstorm_request_db_obj_to_schema_converter": lambda **_: SimpleNamespace(
            private_id=1
        ),
        "update_last_time_triggered_graperank_on_db": AsyncMock(),
        "full_scores_wanted": AsyncMock(return_value=False),
        "enqueue_calc_request": AsyncMock(),
    }.items():
        monkeypatch.setattr(service, name, value)
    db = SimpleNamespace(commit=AsyncMock())

    asyncio.run(service.create_brainstorm_request(db, PK, PK, nsec_exists=True))

    assert create_row.await_args.kwargs["algorithm"] == "graperank"
    assert service.run_algorithm.await_args.args[1:] == (PK, "graperank_jacobi")
