"""A full run's pure-Python steps leave the event loop to the API's requests."""

import asyncio
import random
import threading

import pytest

from app.message_queue_tasks import result_names
from app.message_queue_tasks.write_scorecards import score_rows
from app.repos.brainstorm_nsec import _pack_pubkeys, _unpack_pubkeys


def test_a_result_is_named_off_the_event_loop(monkeypatch):
    async def pubkeys_for(ids):
        return {i: f"{i:064x}" for i in ids}

    threads = set()

    def spied(step):
        def run(*args):
            threads.add(threading.get_ident())
            return step(*args)

        return run

    monkeypatch.setattr(result_names, "pubkeys_for", pubkeys_for)
    for name in ("_named_ids", "_rename"):
        monkeypatch.setattr(result_names, name, spied(getattr(result_names, name)))
    raw = {
        "observer": "o",
        "scorecardsById": {"1": {"influence": 0.5}},
        "changedScoreIds": [1, 2],
    }

    asyncio.run(result_names.name_by_pubkey(raw))

    assert threads and threading.get_ident() not in threads
    assert list(raw["scorecards"]) == [f"{1:064x}"]
    assert raw["changedScorePubkeys"] == [f"{1:064x}", f"{2:064x}"]


def test_score_rows_leaves_out_the_held_accounts():
    columns = {"ids": [1, 2, 3], "influence": [0.1, 0.2, 0.3], "hops": [1, 2, 3]}

    rows, reached = score_rows({**columns, "trusted_followers": [7, 8, 9]}, {2})

    assert rows == [(1, 0.1, 1, 7), (3, 0.3, 3, 9)]
    assert reached == {1, 3}
    # An algorithm without the stored extra.
    assert score_rows(columns, set())[0][0] == (1, 0.1, 1, 0)


@pytest.mark.parametrize("n", [0, 1, 500])
def test_the_published_baseline_packs_and_unpacks(n):
    pubkeys = [random.randbytes(32).hex() for _ in range(n)]
    blob = _pack_pubkeys(pubkeys)
    assert len(blob) == 32 * n
    assert _unpack_pubkeys(blob) == pubkeys
