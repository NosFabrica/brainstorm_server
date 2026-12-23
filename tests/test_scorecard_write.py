"""A run's scores are written to the Scorecard database, and nowhere else.
They arrive by User id, one array per field, and are written by id: no pubkey
is looked up for them."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.message_queue_tasks.write_scorecards as writer_module
from app.message_queue_tasks import result_names
from app.message_queue_tasks.result_extras import (
    MalformedColumns,
    MissingExtras,
    check_declared_extras,
)

EXTRAS = ["trusted_followers", "trusted_reporters", "trusted_muters"]
COMPROMISED = "c" * 64


def _result(**columns) -> dict:
    base = {
        "ids": [11, 12, 13],
        "influence": [1.0, 0.4, 0.03],
        "hops": [0, 1, 2],
        "trusted_followers": [9, 4, 0],
        "trusted_reporters": [0, 0, 1],
        "trusted_muters": [0, 1, 0],
    }
    base.update(columns)
    return {
        "success": True,
        "observer": "o" * 64,
        "fullScores": True,
        "algorithm": "graperank",
        "revision": 1,
        "extras": EXTRAS,
        "columns": {k: v for k, v in base.items() if v is not None},
        "clearIds": [14],
    }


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
        "ids_for": {},
    }.items():
        monkeypatch.setattr(writer_module, name, AsyncMock(return_value=value))
    by_id = AsyncMock(return_value=0)
    monkeypatch.setattr(writer_module, "_write_to_postgres", by_id)
    return SimpleNamespace(by_id=by_id)


def _written(stores):
    observer, rows, clear_ids, reached = stores.by_id.await_args.args[:4]
    return observer, list(rows), clear_ids, reached


def _unreached(stores):
    return stores.by_id.await_args.args[4:]


def test_columns_are_written_by_id(stores):
    asyncio.run(
        writer_module.process_scorecards_message({"private_id": 1, "result": _result()})
    )

    observer, rows, clear_ids, reached = _written(stores)
    assert observer == "o" * 64
    assert rows == [(11, 1.0, 0, 9), (12, 0.4, 1, 4), (13, 0.03, 2, 0)]
    assert clear_ids == [14]
    assert reached == {11, 12, 13}


def test_a_changes_only_message_clears_no_unreached_scores(stores):
    result = _result()
    result["fullScores"] = False
    asyncio.run(
        writer_module.process_scorecards_message({"private_id": 1, "result": result})
    )

    assert _written(stores)[3] is None


def test_a_compromised_account_is_never_written_and_always_cleared(stores, monkeypatch):
    monkeypatch.setattr(
        writer_module,
        "select_compromised_pubkeys_on_db",
        AsyncMock(return_value={COMPROMISED}),
    )
    monkeypatch.setattr(
        writer_module, "ids_for", AsyncMock(return_value={COMPROMISED: 12})
    )
    asyncio.run(
        writer_module.process_scorecards_message({"private_id": 1, "result": _result()})
    )

    _, rows, clear_ids, reached = _written(stores)
    assert [row[0] for row in rows] == [11, 13]
    assert clear_ids == [12, 14]
    assert reached == {11, 13}


def test_a_run_with_no_changed_scores_still_clears(stores):
    result = _result(
        ids=[],
        influence=[],
        hops=[],
        trusted_followers=[],
        trusted_reporters=[],
        trusted_muters=[],
    )
    result["fullScores"] = False
    asyncio.run(
        writer_module.process_scorecards_message({"private_id": 1, "result": result})
    )

    _, rows, clear_ids, reached = _written(stores)
    # Forced, but the worker sent only the changes: clearing would delete the rest.
    assert (rows, clear_ids, reached) == ([], [14], None)


def test_a_failed_run_writes_nothing(stores):
    message = {"private_id": 1, "result": {"success": False}}
    asyncio.run(writer_module.process_scorecards_message(message))

    stores.by_id.assert_not_awaited()


def test_unreached_scores_go_to_the_writer_with_how_fresh_the_graph_was(stores):
    result = _result()
    result.update(unreachedIds=[21, 22], graphAsOf=1_700_000_000_000)
    asyncio.run(
        writer_module.process_scorecards_message({"private_id": 1, "result": result})
    )

    # Kept apart from the clear set: the writer decides whether they may be cleared.
    assert _written(stores)[2] == [14]
    assert _unreached(stores) == ([21, 22], 1_700_000_000_000)


def test_a_message_that_names_no_unreached_scores_clears_none(stores):
    asyncio.run(
        writer_module.process_scorecards_message({"private_id": 1, "result": _result()})
    )

    assert _unreached(stores) == ([], None)


def test_a_compromised_account_is_never_among_the_unreached(stores, monkeypatch):
    monkeypatch.setattr(
        writer_module,
        "select_compromised_pubkeys_on_db",
        AsyncMock(return_value={COMPROMISED}),
    )
    monkeypatch.setattr(
        writer_module, "ids_for", AsyncMock(return_value={COMPROMISED: 21})
    )
    result = _result()
    result.update(unreachedIds=[21, 22], graphAsOf=1_700_000_000_000)
    asyncio.run(
        writer_module.process_scorecards_message({"private_id": 1, "result": result})
    )

    # Cleared whatever the graph's age: a compromised account keeps no score.
    assert _written(stores)[2] == [14, 21]
    assert _unreached(stores)[0] == [22]


def test_a_column_of_another_length_is_refused():
    with pytest.raises(MalformedColumns, match="hops"):
        check_declared_extras(_result(hops=[0, 1]))


def test_a_message_without_ids_influence_or_hops_is_refused():
    for core in ("ids", "influence", "hops"):
        with pytest.raises(MalformedColumns, match=core):
            check_declared_extras(_result(**{core: None}))


def test_a_declared_extra_without_a_column_is_refused():
    with pytest.raises(MissingExtras, match="trusted_muters"):
        check_declared_extras(_result(trusted_muters=None))


def test_no_pubkey_is_looked_up_for_a_columns_message(monkeypatch):
    lookup = AsyncMock()
    monkeypatch.setattr(result_names, "pubkeys_for", lookup)
    result = _result()

    asyncio.run(result_names.name_by_pubkey(result))

    lookup.assert_not_awaited()
    assert result["clearIds"] == [14]
    assert "scorecards" not in result
