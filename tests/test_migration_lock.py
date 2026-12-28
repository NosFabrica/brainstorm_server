"""Two servers that start together must not migrate one database at once."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.core import migration_lock


def test_the_second_upgrade_waits_and_holds_no_transaction_meanwhile(monkeypatch):
    did: list[str] = []
    answers = iter([False, False, True])

    async def scalar(_statement, params):
        assert params == {"id": migration_lock.MIGRATION_LOCK_ID}
        did.append("ask")
        return next(answers)

    async def commit():
        did.append("commit")

    async def sleep(_seconds):
        did.append("sleep")

    connection = AsyncMock(scalar=scalar, commit=commit)
    monkeypatch.setattr(migration_lock.asyncio, "sleep", sleep)

    asyncio.run(migration_lock.wait_for_migration_lock(connection))

    assert did == ["ask", "commit", "sleep"] * 2 + ["ask", "commit"]


@pytest.mark.parametrize("env", ["alembic", "alembic_scorecard"])
def test_the_wait_is_logged_during_an_upgrade(env):
    """`fileConfig` disables the loggers it finds unless told not to."""
    source = (Path(__file__).resolve().parents[1] / env / "env.py").read_text()
    assert "disable_existing_loggers=False" in source
