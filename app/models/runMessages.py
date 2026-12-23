from typing import Any, NotRequired, TypedDict

# Plain dicts at runtime (parsed with orjson, no validation pass): we consume only
# what our own worker produces. These describe the shape for type checkers.


class ScoreCard(TypedDict, total=False):
    """Hops, Influence and the extras the run's algorithm declares
    (`services/algorithm_descriptors.py`); `observer`/`observee` are added as the
    message is read (`result_names`). An older worker also sent its working
    values, which nothing read."""

    observer: str
    observee: str
    influence: float
    hops: int
    trusted_followers: int
    trusted_reporters: int
    trusted_muters: int


class ScoredBy(TypedDict, total=False):
    """On both card messages: what scored them and the extras each card carries.
    Checked on arrival (`result_extras.check_declared_extras`); absent from a
    worker that predates them."""

    algorithm: str
    revision: int
    extras: list[str]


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


class RunAssertions(ScoredBy):
    """`run:assertions`: the cards at or near the cutoff and up."""

    observer: str
    success: bool
    publishCutoff: float
    scorecards: dict[str, ScoreCard]
    changedScorePubkeys: list[str]


class RunScorecards(ScoredBy):
    """`run:scorecards`: the scores to store, by User id, one array per field."""

    observer: str
    success: bool
    # True = every score above the worker's persist floor, not only the changed ones.
    fullScores: bool
    # `ids`, `influence`, `hops` and one array per extra, all the same length.
    columns: dict[str, list[Any]]
    # Stored scores now at or below the persist floor: cleared, never written.
    clearIds: list[int]
    # Stored scores for users the run no longer scores, and how fresh its graph
    # was (epoch millis): cleared only when that is no older than the last write.
    unreachedIds: NotRequired[list[int]]
    graphAsOf: NotRequired[int]
