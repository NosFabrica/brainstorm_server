"""The score algorithms a run can name. The worker registers each under the
same name (brainstorm_graperank_algorithm, `AlgorithmRegistry`)."""

from dataclasses import dataclass

# What an Observer is on unless moved. What its runs are scored with is
# `settings.standard_score_algorithm` (`score_tuning.run_algorithm`).
DEFAULT_SCORE_ALGORITHM = "graperank"


@dataclass(frozen=True)
class ReporterRule:
    """How many trusted reporters an account needs for a rule to apply:
    `at_least`, plus one more for every `followers_per_extra` trusted followers
    it has (None: the same at any size)."""

    at_least: int
    followers_per_extra: int | None = None

    def needed(self, trusted_followers: int = 0) -> int:
        if self.followers_per_extra is None:
            return self.at_least
        return self.at_least + trusted_followers // self.followers_per_extra


# GrapeRank's two rules; an algorithm declares its own, or none
# (`services/algorithm_descriptors.py`). The tier classifier, the paged reads,
# the graph queries and network alerts take their numbers from these.
GRAPERANK_FLAGGED = ReporterRule(at_least=2)
GRAPERANK_ALERTS = ReporterRule(at_least=5, followers_per_extra=500)
