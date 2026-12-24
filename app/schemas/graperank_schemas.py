from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class GrapeRankPresetTemplate(str, Enum):
    DEFAULT = "DEFAULT"
    PERMISSIVE = "PERMISSIVE"
    RESTRICTIVE = "RESTRICTIVE"
    CUSTOM = "CUSTOM"


# Built-in presets — each has a row in graperank_preset, seeded by migration,
# admin-editable. Excludes CUSTOM (per-user, separate endpoint).
class BuiltinPresetTemplate(str, Enum):
    DEFAULT = "DEFAULT"
    PERMISSIVE = "PERMISSIVE"
    RESTRICTIVE = "RESTRICTIVE"


def _weight(title: str, description: str, low: float) -> float:
    """A param as people see it: its label, a one-line explanation and its range.
    The UI draws its editor from the model's JSON Schema, so these are the texts."""
    return Field(title=title, description=description, ge=low, le=1.0)


class GrapeRankPresetParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rigor: float = _weight(
        "Rigor",
        "How much evidence it takes to be confident in a score. Higher asks for "
        "more trusted raters before an account's score counts.",
        0.0,
    )
    attenuationFactor: float = _weight(
        "Trust kept per step",
        "How much trust is kept at each step away from you. 1 keeps all of it; "
        "lower makes accounts further from you count for less.",
        0.0,
    )
    followRating: float = _weight(
        "Follow: rating",
        "The rating a follow gives the followed account. 1 is full approval.",
        -1.0,
    )
    followConfidence: float = _weight(
        "Follow: weight",
        "How much one follow counts. Low on purpose: following is cheap, so it "
        "takes many trusted followers to add up.",
        0.0,
    )
    muteRating: float = _weight(
        "Mute: rating",
        "The rating a mute gives the muted account. Below 0 pulls its score down.",
        -1.0,
    )
    muteConfidence: float = _weight(
        "Mute: weight",
        "How confident you are that any given mute means what you think it means.",
        0.0,
    )
    reportRating: float = _weight(
        "Report: rating",
        "The rating a report gives the reported account. Below 0 pulls its score "
        "down.",
        -1.0,
    )
    reportConfidence: float = _weight(
        "Report: weight",
        "How confident you are that any given report means what you think it means.",
        0.0,
    )
    followConfidenceOfObserver: float = _weight(
        "Your own follows: weight",
        "How much your own follows count. Higher than anyone else's: you chose "
        "these accounts yourself.",
        0.0,
    )
    verifiedFollowersInfluenceCutoff: float = _weight(
        "Verified follower: cutoff",
        "The Influence an account must be above to count as verified, and for its "
        "follow to count as a verified follower.",
        0.0,
    )
    verifiedReportersInfluenceCutoff: float = _weight(
        "Verified reporter: cutoff",
        "The Influence an account must be above for its report to count as a "
        "verified report.",
        0.0,
    )
    verifiedMutersInfluenceCutoff: float = _weight(
        "Verified muter: cutoff",
        "The Influence an account must be above for its mute to count as a "
        "verified mute.",
        0.0,
    )
