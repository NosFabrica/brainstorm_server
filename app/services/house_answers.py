"""The House view's finished answers, held for up to a minute.

Everyone who isn't signed in reads through the House Observer, so one profile
opened by many visitors is one answer. Only answers through the House are held:
every other Observer's are worked out each time, so nobody is served another
person's view. The key still names the Observer, when its Scorecards were
written and the cutoffs, so a new run or an edited preset is a new answer.

Follows and mutes may show up to `MAX_AGE_SECONDS` late here. Reports, and what a
user themself publishes, drop the answers they touch when this process ingests
them. Whether a key is marked compromised is never part of a held answer.
"""

from collections.abc import Awaitable, Callable, Hashable, Iterable
from typing import Any, TypeVar

from app.core.shared_cache import SharedCache
from app.neo4j_db.query_timeout import neo4j_query_timeout
from app.repos.graph_members import SHARED_READ_TIMEOUT_SECONDS
from app.repos.scorecard_repo import observer_written_at
from app.utils.observer import default_observer_pubkey

T = TypeVar("T")

MAX_AGE_SECONDS = 60.0
# From this age an answer is still served, and worked out again behind it.
REFRESH_AFTER_SECONDS = 30.0
# Counted in rows, about 600 bytes each: some 25 MB of full pages.
MAX_ROWS = 40_000


def _rows(answer: Any) -> int:
    """One for the answer, and one for each row of a page."""
    items = getattr(answer, "items", None)
    return 1 + (len(items) if isinstance(items, list) else 0)


_answers = SharedCache(
    max_age=MAX_AGE_SECONDS,
    refresh_after=REFRESH_AFTER_SECONDS,
    max_weight=MAX_ROWS,
    weigh=_rows,
)


async def answer_for(
    observer: str,
    subject: str,
    question: tuple[Hashable, ...],
    work_out: Callable[[], Awaitable[T]],
) -> T:
    """`work_out()`, or the held answer when `observer` is the House. `question`
    must name everything else the answer depends on. The answer is shared:
    don't change it."""
    if observer != default_observer_pubkey():
        return await work_out()

    async def limited() -> T:
        with neo4j_query_timeout(SHARED_READ_TIMEOUT_SECONDS):
            return await work_out()

    written_at = await observer_written_at(observer)
    return await _answers.get((subject, observer, written_at, question), limited)


def forget_subjects(pubkeys: Iterable[str]) -> None:
    for pubkey in set(pubkeys):
        _answers.forget(pubkey)


def clear() -> None:
    """Forget everything, for tests."""
    _answers.clear()
