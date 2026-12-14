"""kind-10040 ingestion: an author's designations become `DESIGNATES` edges,
so every Observer whose graph reaches the author sees them — not only the
author's own run."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from app.message_queue_tasks.process_strfry_event import process_strfry_event

AUTHOR = "a" * 64
PROVIDER = "b" * 64
OTHER_PROVIDER = "c" * 64


def _event(tags: list) -> dict:
    return {"id": "f" * 64, "created_at": 1, "kind": 10040, "pubkey": AUTHOR, "tags": tags, "content": ""}


def _mock_session() -> MagicMock:
    session = MagicMock()
    result = MagicMock()
    result.single = AsyncMock(return_value={"mismatched": []})
    session.run = AsyncMock(return_value=result)

    # The session doubles as the transaction.
    async def execute_write(work, *args, **kwargs):
        return await work(session, *args, **kwargs)

    session.execute_write = AsyncMock(side_effect=execute_write)
    return session


def _writes(session) -> list:
    return [c for c in session.run.await_args_list if "OPTIONAL MATCH" not in c.args[0]]


def _ingest(event: dict):
    session = _mock_session()
    asyncio.run(process_strfry_event(session, event))
    return session


def test_designations_become_edges(user_ids):
    session = _ingest(
        _event(
            [
                ["30382:rank", PROVIDER, "wss://nip85.brainstorm.world"],
                ["30382:followers", PROVIDER, "wss://nip85.brainstorm.world"],
                ["30392", OTHER_PROVIDER],
                ["p", "d" * 64],
            ]
        ),
    )

    merge, drop, record = _writes(session)
    assert "MERGE (pub)-[:DESIGNATES]->(t)" in merge.args[0]
    author, provider, other = (
        user_ids[pk] for pk in (AUTHOR, PROVIDER, OTHER_PROVIDER)
    )
    assert merge.kwargs == {
        "publisher": AUTHOR,
        "publisher_id": author,
        "targets": [
            {"pubkey": PROVIDER, "user_id": provider},
            {"pubkey": OTHER_PROVIDER, "user_id": other},
        ],
    }
    assert "DELETE r" in drop.args[0]
    assert drop.kwargs["targets"] == [PROVIDER, OTHER_PROVIDER]
    assert "designations_event" in record.args[0]


def test_an_empty_designation_clears_edges(user_ids):
    session = _ingest(_event([["p", PROVIDER]]))

    writes = [c.args[0] for c in _writes(session)]
    assert not any("MERGE" in c for c in writes)  # never creates a node for a list that names nobody
    assert any("DELETE r" in c for c in writes)


def test_self_designation_is_ignored(user_ids):
    session = _ingest(_event([["30382:rank", AUTHOR]]))

    assert not any("MERGE" in c.args[0] for c in _writes(session))


def test_backfill_replays_only_each_authors_newest_designation():
    from scripts.backfill_designations import latest_per_author

    older = {**_event([["30382:rank", OTHER_PROVIDER]]), "created_at": 1}
    newer = {**_event([["30382:rank", PROVIDER]]), "created_at": 2}
    other_author = {**_event([]), "pubkey": "e" * 64, "created_at": 1}
    not_a_designation = {**newer, "kind": 3, "created_at": 3}

    assert latest_per_author([newer, older, other_author, not_a_designation]) == [
        newer,
        other_author,
    ]
