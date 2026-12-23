"""The results writer storing Scorecards in the Scorecard database.

Needs a Postgres at SCORECARD_DB_URL (the table is created here). Neo4j and the
app database are not used: the status writes are stubbed, and with the setting
on the writer must not touch Neo4j at all.
"""

import asyncio
import secrets
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

import app.message_queue_tasks.write_scorecards as writer_module
from app.core.config import settings
from app.core.scorecard_database import dispose_scorecard_engine, scorecard_session
from app.message_queue_tasks.write_scorecards import process_scorecards_message
from app.repos.scorecard_repo import (
    MissingUserIds,
    clear_unreached_scores_on_db,
    get_pubkeys_scored_by_observer_on_db,
    observer_id_on_db,
)
from app.repos.user_id_repo import ids_for
from app.services import compromised_service
from tests.integration.test_user_ids_integration import migrated  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not settings.scorecard_db_url, reason="SCORECARD_DB_URL is not set"
    ),
]


def _pk() -> str:
    return secrets.token_hex(32)


def _card(observer: str, observee: str, influence=0.5, hops=2, followers=7) -> dict:
    return {
        "observer": observer,
        "observee": observee,
        "influence": influence,
        "hops": hops,
        "trusted_followers": followers,
        "trusted_reporters": 3,
        "trusted_muters": 0,
    }


async def _message(observer, cards, full=False, clear_set=()) -> dict:
    """What the worker sends the scores queue: the changed scores, or every one
    above its floor when `full`, as columns by User id. A pubkey that has no
    id gets one nobody holds."""
    pubkeys = [c["observee"] for c in cards] + list(clear_set)
    ids = await ids_for(pubkeys, create=False)

    def user_id(pubkey: str) -> int:
        return ids.get(pubkey) or 2_000_000_000 + secrets.randbelow(100_000_000)

    result = {
        "success": True,
        "observer": observer,
        "fullScores": full,
        "algorithm": "graperank",
        "revision": 1,
        "extras": ["trusted_followers", "trusted_reporters", "trusted_muters"],
        "columns": {
            "ids": [user_id(c["observee"]) for c in cards],
            "influence": [c["influence"] for c in cards],
            "hops": [c["hops"] for c in cards],
            "trusted_followers": [c["trusted_followers"] for c in cards],
            "trusted_reporters": [c["trusted_reporters"] for c in cards],
            "trusted_muters": [c["trusted_muters"] for c in cards],
        },
        "clearIds": [user_id(pk) for pk in clear_set],
    }
    return {"private_id": 1, "result": result}


@pytest.fixture
def run(monkeypatch):
    """The writer with the setting on, the app database stubbed, and any Neo4j
    score write failing the test."""

    @asynccontextmanager
    async def _fake_db_session():
        yield AsyncMock()

    request_row = SimpleNamespace(force_full_neo4j=False)
    state = {"request_row": request_row, "last_cleanup": writer_module.utc_now()}
    monkeypatch.setattr(writer_module, "db_session", _fake_db_session)
    monkeypatch.setattr(
        writer_module,
        "update_brainstorm_request_internal_publication_status_by_id_on_db",
        AsyncMock(),
    )
    monkeypatch.setattr(
        writer_module,
        "select_brainstorm_request_by_id_on_db",
        AsyncMock(return_value=request_row),
    )
    monkeypatch.setattr(
        writer_module, "select_compromised_pubkeys_on_db", AsyncMock(return_value=set())
    )
    monkeypatch.setattr(
        writer_module,
        "get_last_neo4j_cleanup_at_on_db",
        AsyncMock(side_effect=lambda db, pk: state["last_cleanup"]),
    )
    monkeypatch.setattr(writer_module, "mark_neo4j_cleanup_on_db", AsyncMock())
    monkeypatch.setattr(writer_module.settings, "neo4j_full_write", False)
    return state


def _go(coro_fn):
    async def _wrapped():
        try:
            return await coro_fn()
        finally:
            await dispose_scorecard_engine()

    return asyncio.run(_wrapped())


async def _stored(observer: str) -> dict[str, tuple]:
    async with scorecard_session() as db:
        rows = await db.execute(
            text("""
                SELECT u.pubkey, s.influence, s.hops, s.verified_followers
                FROM scorecard s
                JOIN nostr_user o ON o.id = s.observer_id
                JOIN nostr_user u ON u.id = s.observee_id
                WHERE o.pubkey = :observer
                """),
            {"observer": observer},
        )
        return {r[0]: (round(r[1], 4), r[2], r[3]) for r in rows}


async def _forget(pubkeys) -> None:
    async with scorecard_session() as db:
        await db.execute(
            text(
                "DELETE FROM scorecard s USING nostr_user u"
                " WHERE u.pubkey = ANY(:p) AND u.id IN (s.observer_id, s.observee_id)"
            ),
            {"p": list(pubkeys)},
        )
        await db.execute(
            text("DELETE FROM nostr_user WHERE pubkey = ANY(:p)"), {"p": list(pubkeys)}
        )


def test_a_first_run_stores_every_listed_scorecard(run):
    async def _test():
        observer, a, b = _pk(), _pk(), _pk()
        await ids_for([observer, a, b])
        try:
            cards = [_card(observer, a, 0.9, 1, 12), _card(observer, b, 0.25, 3, 0)]
            await process_scorecards_message(await _message(observer, cards))
            assert await _stored(observer) == {a: (0.9, 1, 12), b: (0.25, 3, 0)}
        finally:
            await _forget([observer, a, b])

    _go(_test)


def test_a_delta_run_only_touches_the_write_set(run):
    async def _test():
        observer, a, b = _pk(), _pk(), _pk()
        await ids_for([observer, a, b])
        try:
            first = [_card(observer, a, 0.9), _card(observer, b, 0.25)]
            await process_scorecards_message(await _message(observer, first))
            second = [_card(observer, b, 0.75)]
            await process_scorecards_message(await _message(observer, second))
            stored = await _stored(observer)
            assert stored[a][0] == 0.9
            assert stored[b][0] == 0.75
        finally:
            await _forget([observer, a, b])

    _go(_test)


def test_a_single_scorecard_run_stores_it(run):
    async def _test():
        observer, a = _pk(), _pk()
        await ids_for([observer, a])
        try:
            await process_scorecards_message(
                await _message(observer, [_card(observer, a)])
            )
            assert set(await _stored(observer)) == {a}
        finally:
            await _forget([observer, a])

    _go(_test)


def test_an_unforced_full_write_keeps_scores_no_longer_reached(run):
    async def _test():
        observer, a, gone = _pk(), _pk(), _pk()
        await ids_for([observer, a, gone])
        try:
            first = [_card(observer, a), _card(observer, gone)]
            await process_scorecards_message(await _message(observer, first, full=True))
            await process_scorecards_message(
                await _message(observer, [_card(observer, a)], full=True)
            )
            assert set(await _stored(observer)) == {a, gone}
        finally:
            await _forget([observer, a, gone])

    _go(_test)


def test_the_clear_set_deletes_rows(run):
    async def _test():
        observer, a, b = _pk(), _pk(), _pk()
        await ids_for([observer, a, b])
        try:
            cards = [_card(observer, a), _card(observer, b)]
            await process_scorecards_message(await _message(observer, cards))
            # A pubkey with no id has no row to clear; it is not an error.
            await process_scorecards_message(
                await _message(observer, [], clear_set=[b, _pk()])
            )
            assert set(await _stored(observer)) == {a}
        finally:
            await _forget([observer, a, b])

    _go(_test)


def test_a_forced_run_deletes_scores_for_users_no_longer_reached(run):
    async def _test():
        observer, a, gone = _pk(), _pk(), _pk()
        await ids_for([observer, a, gone])
        try:
            first = [_card(observer, a), _card(observer, gone)]
            await process_scorecards_message(await _message(observer, first))
            # Unforced and cleaned recently: the unreached row stays.
            await process_scorecards_message(
                await _message(observer, [_card(observer, a)], full=True)
            )
            assert set(await _stored(observer)) == {a, gone}
            run["request_row"].force_full_neo4j = True
            # Forced, but the message holds only changes: nothing is cleared.
            await process_scorecards_message(await _message(observer, []))
            assert set(await _stored(observer)) == {a, gone}
            await process_scorecards_message(
                await _message(observer, [_card(observer, a)], full=True)
            )
            assert set(await _stored(observer)) == {a}
        finally:
            await _forget([observer, a, gone])

    _go(_test)


def test_an_observer_past_the_cleanup_interval_clears_on_a_full_message(run):
    async def _test():
        observer, a, gone = _pk(), _pk(), _pk()
        await ids_for([observer, a, gone])
        try:
            first = [_card(observer, a), _card(observer, gone)]
            await process_scorecards_message(await _message(observer, first))
            run["last_cleanup"] = None
            await process_scorecards_message(
                await _message(observer, [_card(observer, a)], full=True)
            )
            assert set(await _stored(observer)) == {a}
            writer_module.mark_neo4j_cleanup_on_db.assert_awaited()
        finally:
            await _forget([observer, a, gone])

    _go(_test)


async def _unreached_message(observer, cards, unreached, graph_as_of) -> dict:
    message = await _message(observer, cards)
    ids = await ids_for(unreached, create=False)
    message["result"]["unreachedIds"] = [ids[pk] for pk in unreached]
    message["result"]["graphAsOf"] = graph_as_of
    return message


def test_a_score_the_run_no_longer_reaches_is_cleared_by_a_fresh_graph(run):
    async def _test():
        observer, a, gone = _pk(), _pk(), _pk()
        await ids_for([observer, a, gone])
        try:
            first = [_card(observer, a), _card(observer, gone)]
            await process_scorecards_message(await _message(observer, first))
            fresh = int((time.time() + 5) * 1000)
            await process_scorecards_message(
                await _unreached_message(observer, [], [gone], fresh)
            )
            assert set(await _stored(observer)) == {a}
        finally:
            await _forget([observer, a, gone])

    _go(_test)


def test_a_graph_older_than_the_last_write_clears_no_unreached_score(run):
    async def _test():
        observer, a, back = _pk(), _pk(), _pk()
        await ids_for([observer, a, back])
        try:
            older = int((time.time() - 3600) * 1000)
            # A newer run stored `back`; a run on an older graph does not reach it.
            first = [_card(observer, a), _card(observer, back)]
            await process_scorecards_message(await _message(observer, first))
            await process_scorecards_message(
                await _unreached_message(observer, [], [back], older)
            )
            assert set(await _stored(observer)) == {a, back}
        finally:
            await _forget([observer, a, back])

    _go(_test)


def test_an_observers_first_write_can_clear_unreached_scores(run):
    async def _test():
        observer, a = _pk(), _pk()
        await ids_for([observer, a])
        try:
            now = int(time.time() * 1000)
            await process_scorecards_message(
                await _unreached_message(observer, [_card(observer, a)], [], now)
            )
            assert set(await _stored(observer)) == {a}
        finally:
            await _forget([observer, a])

    _go(_test)


def test_a_scored_pubkey_without_an_id_fails_the_run_and_writes_nothing(run):
    async def _test():
        observer, known, unknown = _pk(), _pk(), _pk()
        await ids_for([observer, known])
        try:
            cards = [_card(observer, known), _card(observer, unknown)]
            with pytest.raises(MissingUserIds):
                await process_scorecards_message(await _message(observer, cards))
            assert await _stored(observer) == {}
        finally:
            await _forget([observer, known])

    _go(_test)


def test_an_observer_without_an_id_fails_the_run(run):
    async def _test():
        observer, a = _pk(), _pk()
        await ids_for([a])
        try:
            with pytest.raises(MissingUserIds):
                await process_scorecards_message(
                    await _message(observer, [_card(observer, a)])
                )
        finally:
            await _forget([a])

    _go(_test)


def test_two_observers_writing_at_once_keep_their_own_rows(run):
    async def _test():
        one, two = _pk(), _pk()
        shared = [_pk() for _ in range(200)]
        await ids_for([one, two, *shared])
        try:
            await asyncio.gather(
                process_scorecards_message(
                    await _message(one, [_card(one, pk, 0.9) for pk in shared])
                ),
                process_scorecards_message(
                    await _message(two, [_card(two, pk, 0.2) for pk in shared])
                ),
            )
            first, second = await _stored(one), await _stored(two)
            assert len(first) == len(second) == 200
            assert {v[0] for v in first.values()} == {0.9}
            assert {v[0] for v in second.values()} == {0.2}
        finally:
            await _forget([one, two, *shared])

    _go(_test)


def test_rewriting_the_same_values_changes_no_row(run):
    async def _xmin(observer: str) -> str:
        async with scorecard_session() as db:
            oid = await observer_id_on_db(db, observer)
            assert len(await get_pubkeys_scored_by_observer_on_db(db, oid)) == 1
            return (
                await db.execute(
                    text("SELECT xmin::text FROM scorecard WHERE observer_id = :o"),
                    {"o": oid},
                )
            ).scalar_one()

    async def _test():
        observer, a = _pk(), _pk()
        await ids_for([observer, a])
        try:
            message = await _message(observer, [_card(observer, a)])
            await process_scorecards_message(message)
            before = await _xmin(observer)
            await process_scorecards_message(message)
            # Same row version: the unchanged upsert left no dead tuple.
            assert await _xmin(observer) == before
        finally:
            await _forget([observer, a])

    _go(_test)


def test_a_compromised_account_loses_every_observers_score(run, monkeypatch):
    async def _test():
        one, two, victim, other = _pk(), _pk(), _pk(), _pk()
        await ids_for([one, two, victim, other])
        try:
            for observer in (one, two):
                await process_scorecards_message(
                    await _message(
                        observer,
                        [_card(observer, victim), _card(observer, other)],
                    )
                )
            assert await compromised_service.clear_stored_scores(victim) == 2
            assert set(await _stored(one)) == {other}
            assert set(await _stored(two)) == {other}
        finally:
            await _forget([one, two, victim, other])

    _go(_test)


def test_a_large_new_observers_first_clear_does_not_scan_per_score():
    """An Observer the table's statistics do not know yet, at a real size."""
    observer, known = _pk(), _pk()
    users = [_pk() for _ in range(150_000)]
    insert = text(
        "INSERT INTO scorecard (observer_id, observee_id, influence, hops,"
        " verified_followers) SELECT :o, unnest(CAST(:ids AS integer[])), 0.5, 2, 1"
    )

    async def go():
        try:
            ids = await ids_for([observer, known, *users])
            observees = [ids[u] for u in users]
            async with scorecard_session() as db:
                await db.execute(insert, {"o": ids[known], "ids": observees})
            async with scorecard_session() as db:
                await db.execute(text("ANALYZE scorecard"))
                await db.execute(text("ANALYZE nostr_user"))
            async with scorecard_session() as db:
                await db.execute(insert, {"o": ids[observer], "ids": observees})
                await db.execute(text("SET LOCAL statement_timeout = '5s'"))
                gone = await clear_unreached_scores_on_db(
                    db, ids[observer], observees[1:]
                )
            assert gone == 1
        finally:
            await _forget([observer, known, *users])
            await dispose_scorecard_engine()

    asyncio.run(go())
