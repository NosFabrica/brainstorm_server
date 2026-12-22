"""What the server knows about each score algorithm, under the name the worker
registers it by (`AlgorithmRegistry` there). The pipeline reads a declaration;
it never assumes GrapeRank's shape.

Presets and custom params are still stored in GrapeRank's own tables, which
`graperank_jacobi` shares: it takes the same params.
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
    params_model: type[BaseModel]
    builtin_presets: tuple[str, ...]
    honours_compromised_keys: bool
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
    params_model=GrapeRankPresetParams,
    builtin_presets=tuple(t.value for t in BuiltinPresetTemplate),
    honours_compromised_keys=True,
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
GRAPERANK_JACOBI = replace(GRAPERANK, name="graperank_jacobi")

_DESCRIPTORS: dict[str, AlgorithmDescriptor] = {
    d.name: d for d in (GRAPERANK, GRAPERANK_JACOBI)
}


def descriptor_for(name: str) -> AlgorithmDescriptor:
    descriptor = _DESCRIPTORS.get(name)
    if descriptor is None:
        raise UnknownScoreAlgorithm(name)
    return descriptor


def registered_algorithms() -> tuple[str, ...]:
    return tuple(_DESCRIPTORS)
