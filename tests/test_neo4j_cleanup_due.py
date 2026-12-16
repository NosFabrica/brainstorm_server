import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

import app.message_queue_tasks.write_neo4j_results as writer_module
from app.message_queue_tasks.write_neo4j_results import (
    cleanup_due,
    full_scores_wanted,
)

NOW = datetime(2026, 10, 27, 12, 0)


def test_never_cleaned_is_due():
    assert cleanup_due(None, 30, NOW)


def test_due_once_the_interval_has_passed():
    assert not cleanup_due(NOW - timedelta(days=29), 30, NOW)
    assert cleanup_due(NOW - timedelta(days=30), 30, NOW)


def test_a_non_positive_interval_leaves_it_to_forced_runs():
    assert not cleanup_due(None, 0, NOW)
    assert not cleanup_due(NOW - timedelta(days=400), -1, NOW)


@pytest.mark.parametrize(
    "full_write, forced, last, wanted",
    [
        (False, False, NOW, False),
        (True, False, NOW, True),
        (False, True, NOW, True),
        (False, False, None, True),
    ],
)
def test_the_worker_is_asked_for_every_score_only_when_needed(
    monkeypatch, full_write, forced, last, wanted
):
    monkeypatch.setattr(writer_module.settings, "neo4j_full_write", full_write)
    monkeypatch.setattr(writer_module, "utc_now", lambda: NOW)
    monkeypatch.setattr(
        writer_module, "get_last_neo4j_cleanup_at_on_db", AsyncMock(return_value=last)
    )
    assert asyncio.run(full_scores_wanted(AsyncMock(), "o", forced)) is wanted
