from typing import Any, TypedDict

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


class GrapeRankResult(TypedDict, total=False):
    """One queue's message: `observer` and `success` on all of them, the rest per
    queue. A failed run sends only the results queue one, without an observer."""

    observer: str
    success: bool
    # results queue
    countValues: dict[str, dict[str, int]]
    rounds: int | None
    duration_seconds: float
    error: dict[str, Any] | None
    # publish queue: cards at or near the cutoff and up; scores queue: cards to store
    scorecards: dict[str, ScoreCard] | None
    publishCutoff: float
    changedScorePubkeys: list[str]
    # True = every score above the worker's persist floor, not only the changed ones.
    fullScores: bool
    # Stored scores now at or below the persist floor: cleared, never written.
    neo4jClearPubkeys: list[str]
