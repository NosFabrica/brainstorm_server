"""The results consumer stores the tier counts the worker made (`count_values`)."""

import asyncio
import contextlib
import json
from unittest.mock import AsyncMock, patch

import pytest

from app.core.tier_thresholds import TIER_NAMES
from app.db_models import BrainstormRequestStatus
from app.message_queue_tasks.message_queue_consumer import process_message

_CONSUMER = "app.message_queue_tasks.message_queue_consumer"
OBSERVER = "a" * 64


@contextlib.asynccontextmanager
async def _fake_db_session():
    yield AsyncMock()


def _process(result: dict):
    result_write, ta, scores, calculated = (AsyncMock() for _ in range(4))
    with (
        patch(f"{_CONSUMER}.db_session", new=_fake_db_session),
        patch(f"{_CONSUMER}.update_brainstorm_request_result_by_id_on_db", new=result_write),
        patch(f"{_CONSUMER}.update_brainstorm_request_ta_status_by_id_on_db", new=ta),
        patch(
            f"{_CONSUMER}.update_brainstorm_request_internal_publication_status_by_id_on_db",
            new=scores,
        ),
        patch(f"{_CONSUMER}.update_last_time_calculated_graperank_on_db", new=calculated),
    ):
        asyncio.run(process_message({"private_id": 1, "result": result}))
    return result_write, ta, scores, calculated


def test_the_workers_counts_are_stored_as_sent():
    counts = {name: {} for name in TIER_NAMES} | {"high": {"0": 1, "2": 5}}
    result_write, ta, scores, calculated = _process(
        {"success": True, "observer": OBSERVER, "countValues": counts, "error": None}
    )
    written = result_write.await_args.kwargs
    assert json.loads(written["count_values"]) == counts
    assert written["status"] == BrainstormRequestStatus.SUCCESS
    assert calculated.await_args.args[1] == OBSERVER
    ta.assert_not_awaited()
    scores.assert_not_awaited()


def test_a_failed_run_stores_empty_tiers_and_closes_the_other_stages():
    result_write, ta, scores, calculated = _process(
        {"success": False, "scorecards": None, "error": None}
    )
    written = result_write.await_args.kwargs
    assert json.loads(written["count_values"]) == {name: {} for name in TIER_NAMES}
    assert written["status"] == BrainstormRequestStatus.FAILURE
    ta.assert_awaited_once()
    scores.assert_awaited_once()
    calculated.assert_not_awaited()


def test_a_successful_result_without_counts_is_refused():
    with pytest.raises(ValueError, match="no countValues"):
        _process({"success": True, "scorecardsById": {}})
