"""Scorecards for integration fixtures. Call inside the test's own loop."""

import pytest
from sqlalchemy import text

from app.core.config import settings
from app.core.scorecard_database import scorecard_session
from app.repos.scorecard_repo import set_observer_scores_on_db
from app.repos.user_id_repo import ids_for

needs_scorecard_db = pytest.mark.skipif(
    not settings.scorecard_db_url, reason="SCORECARD_DB_URL is not set"
)


async def seed_scorecard_rows(
    observer: str, rows: list[tuple[str, float, int, int | None]]
) -> dict[str, int]:
    """Give `observer` and every pubkey a User id, and `observer` these Scorecards:
    (pubkey, influence, hops, verified followers or None). Returns the ids."""
    ids = await ids_for([observer, *(row[0] for row in rows)])
    async with scorecard_session() as db:
        await set_observer_scores_on_db(
            db, ids[observer], [(ids[row[0]], *row[1:]) for row in rows]
        )
    return ids


async def seed_scorecards(
    observer: str, scores: dict[str, float | None]
) -> dict[str, int]:
    """As `seed_scorecard_rows`, at one hop with no verified followers; a pubkey
    with no Influence gets its id and no Scorecard."""
    ids = await ids_for([observer, *scores])
    await seed_scorecard_rows(
        observer, [(pk, inf, 1, 0) for pk, inf in scores.items() if inf is not None]
    )
    return ids


async def forget_scorecards(pubkeys: list[str]) -> None:
    """Remove the users' Scorecards (either side) and their ids."""
    async with scorecard_session() as db:
        await db.execute(
            text(
                "DELETE FROM scorecard s USING nostr_user u"
                " WHERE u.pubkey = ANY(:p) AND u.id IN (s.observer_id, s.observee_id)"
            ),
            {"p": pubkeys},
        )
        await db.execute(
            text("DELETE FROM nostr_user WHERE pubkey = ANY(:p)"), {"p": pubkeys}
        )
