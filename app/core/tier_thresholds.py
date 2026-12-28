"""Canonical tier bands and the tier classifier.

Each TIER_* constant is the LOWER bound of the tier it names. The bands are
fixed — no endpoint accepts overrides. Bucket names match the GR result
writer's `count_values` keys.

DEFAULT_VERIFIED_THRESHOLD is NOT the live verified line: that is per-
relationship and comes from the observer's saved preset (see
app.services.verified_cutoffs). It equals DEFAULT's seeded follower cutoff and
survives only as a fallback, for when a preset can't be read
(`FALLBACK_VERIFIED_CUTOFFS`).

The GrapeRank worker restates `classify_tier` to count a run's tiers
(`TierCounts.java`); keep them in step. How many trusted reporters flag an
account is the algorithm's declared rule (`core/score_algorithms.py`), not a
number written here.
"""

from app.core.score_algorithms import GRAPERANK_FLAGGED, ReporterRule

TIER_HIGH = 0.50
TIER_MEDIUM_HIGH = 0.20
TIER_MEDIUM = 0.07
DEFAULT_VERIFIED_THRESHOLD = 0.02

FLAGGED_TIER = "low_and_reported_by_2_or_more_trusted_pubkeys"

# In fallthrough order; also the `count_values` keys.
TIER_NAMES: tuple[str, ...] = (
    "high",
    "medium_high",
    "medium",
    "medium_low",
    "low",
    FLAGGED_TIER,
)


def classify_tier(
    influence: float | None,
    trusted_reporters: int,
    verified_line: float,
    flagged: ReporterRule | None = GRAPERANK_FLAGGED,
) -> str:
    """A subject's tier bucket.

    The paged reads restate this in SQL (`scorecard_repo._TIER_SQL`); keep the
    two in step.

    Fallthrough: bands apply only strictly above `verified_line`; at or below it,
    or with no influence (out of reach, or at or below the persist floor), a
    subject is `low`, or flagged with as many trusted reporters as `flagged`
    asks for (GrapeRank's rule: 2; None flags nobody).
    """
    if influence is not None and influence > verified_line:
        if influence >= TIER_HIGH:
            return "high"
        if influence >= TIER_MEDIUM_HIGH:
            return "medium_high"
        if influence >= TIER_MEDIUM:
            return "medium"
        return "medium_low"
    if flagged is not None and trusted_reporters >= flagged.at_least:
        return FLAGGED_TIER
    return "low"
