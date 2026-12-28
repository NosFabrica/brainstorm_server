"""The server's declaration of each score algorithm, under the worker's name.

A declaration is checked, not trusted: what `graperank` declares is held here
against the code that acts on it (the tier classifier, the TA tags, the params
model and built-in presets).
"""

import dataclasses
from typing import get_args

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from app.core.config import Settings
from app.core.score_algorithms import DEFAULT_SCORE_ALGORITHM, ReporterRule
from app.core.tier_thresholds import FLAGGED_TIER, classify_tier
from app.repos import scorecard_repo, user_repo
from app.repos.scorecard_repo import Members
from app.schemas.graperank_schemas import BuiltinPresetTemplate, GrapeRankPresetParams
from app.services import algorithm_descriptors as descriptors
from app.services.algorithm_descriptors import (
    UnknownScoreAlgorithm,
    descriptor_for,
    registered_algorithms,
)
from app.services.network_alerts_service import reporter_threshold_for
from app.services.verified_cutoffs import VerifiedCutoffs, build_cutoffs_from_params

PARAMS = {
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


def test_the_default_algorithm_is_declared():
    assert DEFAULT_SCORE_ALGORITHM in registered_algorithms()
    assert descriptor_for(DEFAULT_SCORE_ALGORITHM).name == "graperank"


def test_the_standard_scoring_can_be_any_declared_algorithm():
    names = Settings.model_fields["standard_score_algorithm"].annotation
    assert get_args(names) == registered_algorithms()


@pytest.mark.parametrize("name", ["graperank_jacobi", "graperank_v2"])
def test_graperanks_variants_are_declared_as_graperank_is(name):
    variant = descriptor_for(name)
    # Each differs in how the worker computes, and in who is offered it.
    assert variant == dataclasses.replace(
        descriptor_for("graperank"),
        name=name,
        label=variant.label,
        explanation=variant.explanation,
        admins_only=True,
    )


def test_an_algorithm_the_server_does_not_know_is_refused_by_name():
    with pytest.raises(UnknownScoreAlgorithm, match="unknown_one"):
        descriptor_for("unknown_one")


def test_graperank_honours_designations():
    assert descriptor_for("graperank").honours_designations is True


def test_graperanks_presets_and_params_are_todays():
    graperank = descriptor_for("graperank")
    assert graperank.builtin_presets == tuple(t.value for t in BuiltinPresetTemplate)
    assert graperank.parse_params(PARAMS) == GrapeRankPresetParams(**PARAMS)


def test_params_missing_a_field_are_refused():
    incomplete = {k: v for k, v in PARAMS.items() if k != "rigor"}
    with pytest.raises(ValidationError, match="rigor"):
        descriptor_for("graperank").parse_params(incomplete)


def test_a_param_added_with_a_default_leaves_stored_params_valid():
    class NextParams(GrapeRankPresetParams):
        model_config = ConfigDict(frozen=True, extra="forbid")
        addedLater: float = 0.25

    grown = dataclasses.replace(descriptor_for("graperank"), params_model=NextParams)
    parsed = grown.parse_params(PARAMS)
    assert isinstance(parsed, BaseModel)
    assert parsed.model_dump() == {**PARAMS, "addedLater": 0.25}


def test_the_declared_flagged_rule_is_what_the_tier_classifier_applies():
    flagged = descriptor_for("graperank").flagged
    assert flagged == ReporterRule(at_least=2)
    assert classify_tier(None, flagged.at_least, 0.02) == FLAGGED_TIER
    assert classify_tier(None, flagged.at_least - 1, 0.02) == "low"


def test_an_algorithm_that_declares_no_flagged_rule_flags_nobody():
    assert classify_tier(None, 50, 0.02, flagged=None) == "low"
    assert classify_tier(0.01, 50, 0.02, flagged=None) == "low"


def test_another_flagged_rule_is_applied_as_declared():
    assert classify_tier(None, 3, 0.02, flagged=ReporterRule(at_least=4)) == "low"
    assert (
        classify_tier(None, 4, 0.02, flagged=ReporterRule(at_least=4)) == FLAGGED_TIER
    )


def test_the_paged_reads_and_the_flagged_count_use_the_declared_flagged_rule():
    needed = descriptor_for("graperank").flagged.at_least
    assert f"WHEN reporters >= {needed} THEN" in scorecard_repo._TIER_SQL
    live = {1: needed - 1, 2: needed}
    candidates = user_repo._flaggable([Members([1, 2, 3], [], live)])
    assert candidates.ids == [2]


def test_the_declared_alert_rule_is_what_network_alerts_apply():
    alerts = descriptor_for("graperank").alerts
    assert alerts == ReporterRule(at_least=5, followers_per_extra=500)
    assert user_repo.MIN_ALERT_REPORTERS == alerts.at_least
    for followers in (0, 499, 500, 2999, 3000):
        # An account alerts above the service's threshold: one more is needed.
        assert alerts.needed(followers) == reporter_threshold_for(followers) + 1
    assert alerts.needed(3000) == 11


def test_a_rule_without_an_allowance_needs_the_same_at_any_size():
    assert ReporterRule(at_least=2).needed(10_000) == 2


def test_the_verified_cutoffs_come_from_the_runs_algorithm():
    params = GrapeRankPresetParams(**PARAMS)
    assert build_cutoffs_from_params(params) == VerifiedCutoffs(
        follower=0.02, muter=0.01, reporter=0.1
    )
    with pytest.raises(UnknownScoreAlgorithm):
        build_cutoffs_from_params(params, algorithm="unknown_one")


def test_cutoffs_follow_the_algorithms_own_rule(monkeypatch):
    flat = dataclasses.replace(
        descriptor_for("graperank"),
        name="flat",
        cutoffs=lambda _params: (0.3, 0.3, 0.3),
    )
    monkeypatch.setitem(descriptors._DESCRIPTORS, "flat", flat)
    assert build_cutoffs_from_params(
        GrapeRankPresetParams(**PARAMS), algorithm="flat"
    ) == VerifiedCutoffs(follower=0.3, muter=0.3, reporter=0.3)
