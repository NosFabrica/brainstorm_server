from typing import Any, NotRequired, TypedDict

# Plain dicts at runtime (parsed with orjson, no validation pass): we consume only
# what our own worker produces. These describe the shape for type checkers.


class ScoreCard(TypedDict, total=False):
    observer: str
    observee: str
    context: str
    averageScore: float
    input: float
    confidence: float
    influence: float
    verified: bool | None
    hops: int
    trusted_followers: int
    trusted_reporters: int
    trusted_muters: int  # absent from workers that predate it; read with .get


class RunSummary(TypedDict):
    """`run:summary`. A run that failed without a result sends only this one,
    without an observer or counts."""

    observer: str | None
    success: bool
    error: dict[str, Any] | None
    rounds: int | None
    duration_seconds: float
    countValues: dict[str, dict[str, int]] | None
    # The algorithm that scored the run and its revision; absent from a worker
    # that predates them.
    algorithm: NotRequired[str]
    revision: NotRequired[int]


class RunAssertions(TypedDict):
    """`run:assertions`: the cards at or near the cutoff and up."""

    observer: str
    success: bool
    publishCutoff: float
    scorecards: dict[str, ScoreCard]
    changedScorePubkeys: list[str]


class RunScorecards(TypedDict):
    """`run:scorecards`: the cards to store."""

    observer: str
    success: bool
    # True = every score above the worker's persist floor, not only the changed ones.
    fullScores: bool
    scorecards: dict[str, ScoreCard]
    # Stored scores now at or below the persist floor: cleared, never written.
    clearPubkeys: list[str]
