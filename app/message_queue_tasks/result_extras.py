"""A result message is held to its algorithm's declaration as it arrives.

The worker's card messages name the extras each card carries and the algorithm
that scored them. One that lacks an extra its algorithm declares, or names
none, fails the stage here; the consumers read every count without a default.
"""

from typing import Any

from app.core.score_algorithms import DEFAULT_SCORE_ALGORITHM
from app.services.algorithm_descriptors import descriptor_for


class MissingExtras(ValueError):
    def __init__(self, algorithm: str, missing: list[str]):
        super().__init__(
            f"result from {algorithm} lacks declared extras: {', '.join(missing)}"
        )
        self.missing = missing


class MalformedColumns(ValueError):
    """A columns message without ids, Influence or hops, or with a column whose
    length is not the number of ids."""


CORE_COLUMNS = ("ids", "influence", "hops")


def check_declared_extras(result: dict[str, Any]) -> None:
    """Raises `MissingExtras`, `MalformedColumns`, or `UnknownScoreAlgorithm` for
    an algorithm the server has no declaration of. A message that carries no
    Scorecards (tier counts, a failure) is not checked."""
    columns = result.get("columns")
    if columns is None and "scorecardsById" not in result:
        return
    algorithm = result.get("algorithm") or DEFAULT_SCORE_ALGORITHM
    declared = descriptor_for(algorithm).extras
    sent = result.get("extras") or ()
    missing = [name for name in declared if name not in sent]
    if columns is not None:
        absent = [name for name in CORE_COLUMNS if name not in columns]
        if absent:
            raise MalformedColumns(f"columns message lacks {', '.join(absent)}")
        rows = len(columns["ids"])
        uneven = [name for name, column in columns.items() if len(column) != rows]
        if uneven:
            raise MalformedColumns(
                f"columns {', '.join(uneven)} do not have {rows} rows"
            )
        missing += [n for n in declared if n not in columns and n not in missing]
    if missing:
        raise MissingExtras(algorithm, missing)
