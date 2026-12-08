"""Login gives the account its User id, against a real Scorecard database.

Needs ``SCORECARD_DB_URL``; see ``test_user_ids_integration``.
"""

import asyncio

import pytest
from nostr_sdk import Keys
from sqlalchemy import text

from app.core import scorecard_database
from app.core.config import settings
from app.core.scorecard_database import dispose_scorecard_engine, scorecard_session
from tests.integration.test_user_ids_integration import migrated  # noqa: F401
from tests.test_login_rate_limit import _login, observers, redis  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not settings.scorecard_db_url, reason="SCORECARD_DB_URL is not set"
    ),
]


def _drop_login_engine() -> None:
    # The login's pooled connection belongs to the TestClient's loop, closed by now.
    scorecard_database._engine = None


def _rows(pubkey: str) -> list[int]:
    _drop_login_engine()

    async def _go():
        try:
            async with scorecard_session() as db:
                rows = await db.execute(
                    text("SELECT id FROM nostr_user WHERE pubkey = :p"), {"p": pubkey}
                )
                return list(rows.scalars())
        finally:
            await dispose_scorecard_engine()

    return asyncio.run(_go())


def _forget(pubkey: str) -> None:
    _drop_login_engine()

    async def _go():
        try:
            async with scorecard_session() as db:
                await db.execute(
                    text("DELETE FROM nostr_user WHERE pubkey = :p"), {"p": pubkey}
                )
        finally:
            await dispose_scorecard_engine()

    asyncio.run(_go())


@pytest.mark.usefixtures("redis", "observers")
def test_login_makes_the_id_once_and_keeps_it(client, monkeypatch):
    monkeypatch.setattr(settings, "user_ids_enabled", True)
    keys = Keys.generate()
    pubkey = keys.public_key().to_hex()
    try:
        assert _login(client, keys).status_code == 200
        first = _rows(pubkey)
        assert len(first) == 1

        assert _login(client, keys).status_code == 200
        assert _rows(pubkey) == first
    finally:
        _forget(pubkey)
