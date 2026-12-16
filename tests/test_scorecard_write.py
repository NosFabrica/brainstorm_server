"""A run's scores are written to the Scorecard database, and nowhere else."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.message_queue_tasks.write_neo4j_results as writer_module


@pytest.fixture
def stores(monkeypatch):
    @asynccontextmanager
    async def _fake_db_session():
        yield AsyncMock()

    monkeypatch.setattr(writer_module, "db_session", _fake_db_session)
    for name, value in {
        "update_brainstorm_request_internal_publication_status_by_id_on_db": None,
        "select_brainstorm_request_by_id_on_db": SimpleNamespace(force_full_neo4j=True),
        "select_compromised_pubkeys_on_db": set(),
        "get_last_neo4j_cleanup_at_on_db": None,
        "mark_neo4j_cleanup_on_db": None,
    }.items():
        monkeypatch.setattr(writer_module, name, AsyncMock(return_value=value))
    postgres = AsyncMock(return_value=0)
    monkeypatch.setattr(writer_module, "_write_to_postgres", postgres)
    return SimpleNamespace(postgres=postgres)


def _message() -> dict:
    card = {
        "observer": "o" * 64,
        "observee": "a" * 64,
        "influence": 0.5,
        "hops": 1,
        "trusted_followers": 2,
    }
    return {
        "private_id": 1,
        "result": {
            "success": True,
            "observer": "o" * 64,
            "fullScores": True,
            "scorecards": {"a" * 64: card},
            "neo4jClearPubkeys": [],
        },
    }


def test_a_run_is_written_to_the_scorecard_database(stores):
    asyncio.run(writer_module.process_neo4j_write_message(_message()))
    stores.postgres.assert_awaited_once()
    observer, cards, clear_set, reached = stores.postgres.await_args.args
    assert observer == "o" * 64
    assert [c["observee"] for c in cards] == ["a" * 64]
    assert reached == {"a" * 64}


def test_a_run_with_no_changed_scores_still_clears(stores):
    message = _message()
    message["result"].update(
        scorecards={}, fullScores=False, neo4jClearPubkeys=["b" * 64]
    )
    asyncio.run(writer_module.process_neo4j_write_message(message))
    _, cards, clear_set, reached = stores.postgres.await_args.args
    assert (cards, clear_set) == ([], ["b" * 64])
    # Forced, but the worker sent only the changes: clearing would delete the rest.
    assert reached is None


def test_a_compromised_account_is_never_written_and_always_cleared(stores, monkeypatch):
    monkeypatch.setattr(
        writer_module,
        "select_compromised_pubkeys_on_db",
        AsyncMock(return_value={"a" * 64}),
    )
    asyncio.run(writer_module.process_neo4j_write_message(_message()))
    _, cards, clear_set, reached = stores.postgres.await_args.args
    assert (cards, clear_set, reached) == ([], ["a" * 64], set())
