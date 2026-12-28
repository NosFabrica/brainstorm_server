"""What the server knows about each score algorithm, under the name the worker
registers it by (`AlgorithmRegistry` there). The pipeline reads a declaration;
it never assumes GrapeRank's shape.

Presets and custom params are still stored in GrapeRank's own tables, which
`graperank_jacobi` and `graperank_v2` share: they take the same params.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel

from app.core.score_algorithms import (
    DEFAULT_SCORE_ALGORITHM,
    GRAPERANK_ALERTS,
    GRAPERANK_FLAGGED,
    ReporterRule,
)
from app.schemas.graperank_schemas import BuiltinPresetTemplate, GrapeRankPresetParams


class UnknownScoreAlgorithm(LookupError):
    def __init__(self, name: str):
        super().__init__(f"No score algorithm is named {name}")
        self.name = name


@dataclass(frozen=True)
class AlgorithmDescriptor:
    name: str
    # As people see it when choosing one.
    label: str
    explanation: str
    # Offered to admin accounts only, not to everyone who may tune.
    admins_only: bool
    params_model: type[BaseModel]
    builtin_presets: tuple[str, ...]
    honours_designations: bool
    # An account at or below the verified line is flagged with this many trusted
    # reporters; None: the algorithm flags nobody.
    flagged: ReporterRule | None
    # A followed account raises a network alert with this many; None: no alerts.
    alerts: ReporterRule | None
    # The counts on each Scorecard beyond Influence and hops, as the worker names
    # them; a result message must carry every one.
    extras: tuple[str, ...]
    # The extras the Scorecard database stores.
    persisted_extras: tuple[str, ...]
    # extra -> the TA tag it is published as.
    published_tags: Mapping[str, str]
    # (follower, muter, reporter) verified cutoffs for a run's params.
    cutoffs: Callable[[Any], tuple[float, float, float]]

    def parse_params(self, raw: Mapping[str, Any]) -> BaseModel:
        """`raw` against the algorithm's params as they are now; raises
        pydantic's ValidationError."""
        return self.params_model(**raw)


def _graperank_cutoffs(params: GrapeRankPresetParams) -> tuple[float, float, float]:
    return (
        params.verifiedFollowersInfluenceCutoff,
        params.verifiedMutersInfluenceCutoff,
        params.verifiedReportersInfluenceCutoff,
    )


GRAPERANK = AlgorithmDescriptor(
    name=DEFAULT_SCORE_ALGORITHM,
    label="GrapeRank",
    explanation=(
        "Brainstorm's standard scoring: follows raise an account, mutes and "
        "reports lower it, weighted by how much you trust who made them."
    ),
    admins_only=False,
    params_model=GrapeRankPresetParams,
    builtin_presets=tuple(t.value for t in BuiltinPresetTemplate),
    honours_designations=True,
    flagged=GRAPERANK_FLAGGED,
    alerts=GRAPERANK_ALERTS,
    extras=("trusted_followers", "trusted_reporters", "trusted_muters"),
    persisted_extras=("trusted_followers",),
    published_tags=MappingProxyType(
        {
            "trusted_followers": "followers",
            "trusted_reporters": "reporters",
            "trusted_muters": "muters",
        }
    ),
    cutoffs=_graperank_cutoffs,
)

# GrapeRank with synchronous rounds: the worker's rule differs, what it reads,
# takes and returns does not.
GRAPERANK_JACOBI = replace(
    GRAPERANK,
    name="graperank_jacobi",
    label="GrapeRank (synchronous)",
    explanation=(
        "The same rules as GrapeRank, with every score in a round worked out "
        "from the round before. Under evaluation."
    ),
    admins_only=True,
)

# The same again, with each account's Influence held to the trust that reaches it
# from the Observer.
GRAPERANK_V2 = replace(
    GRAPERANK,
    name="graperank_v2",
    label="GrapeRank v2",
    explanation=(
        "The same rules as GrapeRank, but no account can score higher than the "
        "trust that reaches it from you, so fake accounts can't lift each other."
    ),
    admins_only=True,
)

_DESCRIPTORS: dict[str, AlgorithmDescriptor] = {
    d.name: d for d in (GRAPERANK, GRAPERANK_JACOBI, GRAPERANK_V2)
}


def descriptor_for(name: str) -> AlgorithmDescriptor:
    descriptor = _DESCRIPTORS.get(name)
    if descriptor is None:
        raise UnknownScoreAlgorithm(name)
    return descriptor


def registered_algorithms() -> tuple[str, ...]:
    return tuple(_DESCRIPTORS)


def all_descriptors() -> tuple[AlgorithmDescriptor, ...]:
    return tuple(_DESCRIPTORS.values())
