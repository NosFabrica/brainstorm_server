"""The server's declaration of each score algorithm, under the worker's name.

A declaration is checked, not trusted: what `graperank` declares is held here
against the code that acts on it (the tier classifier, the TA tags, the params
model and built-in presets).
"""

import dataclasses

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from app.core.score_algorithms import DEFAULT_SCORE_ALGORITHM
from app.core.tier_thresholds import FLAGGED_TIER, classify_tier
from app.message_queue_tasks.ta_signing import TA_METRIC_TAGS
from app.schemas.graperank_schemas import BuiltinPresetTemplate, GrapeRankPresetParams
from app.services import algorithm_descriptors as descriptors
from app.services.algorithm_descriptors import (
    UnknownScoreAlgorithm,
    descriptor_for,
    registered_algorithms,
)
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


def test_graperank_jacobi_is_declared_as_graperank_is():
    graperank = descriptor_for("graperank")
    jacobi = descriptor_for("graperank_jacobi")
    assert jacobi == dataclasses.replace(graperank, name="graperank_jacobi")


def test_an_algorithm_the_server_does_not_know_is_refused_by_name():
    with pytest.raises(UnknownScoreAlgorithm, match="graperank_v2"):
        descriptor_for("graperank_v2")


def test_graperank_honours_compromised_keys_and_designations():
    graperank = descriptor_for("graperank")
    assert graperank.honours_compromised_keys is True
    assert graperank.honours_designations is True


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


def test_the_declared_flagged_basis_is_what_the_tier_classifier_applies():
    basis = descriptor_for("graperank").flagged_basis
    assert basis is not None and basis.signal == "trusted_reporters"
    assert classify_tier(None, basis.at_least, 0.02) == FLAGGED_TIER
    assert classify_tier(None, basis.at_least - 1, 0.02) == "low"


def test_the_declared_published_tags_are_the_ones_a_ta_carries():
    # `rank` and `hops` are every algorithm's; the rest are graperank's extras.
    extras = tuple(t for t in TA_METRIC_TAGS if t not in ("rank", "hops"))
    assert descriptor_for("graperank").published_tags == extras


def test_the_verified_cutoffs_come_from_the_runs_algorithm():
    params = GrapeRankPresetParams(**PARAMS)
    assert build_cutoffs_from_params(params) == VerifiedCutoffs(
        follower=0.02, muter=0.01, reporter=0.1
    )
    with pytest.raises(UnknownScoreAlgorithm):
        build_cutoffs_from_params(params, algorithm="graperank_v2")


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
