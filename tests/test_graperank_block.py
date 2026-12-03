"""The 30-min block on POST /user/graperank looks only at the latest manual run
that counts (the repo leaves out scheduled runs and NO_ELIGIBLE_USERS failures;
see tests/integration/test_block_and_backoff_integration.py)."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.core.database import get_db
from app.utils.datetimes import utc_now


@pytest.fixture
def trigger(client, monkeypatch, observer_ready):
    from app.api import app

    async def _gen():
        yield AsyncMock()

    app.dependency_overrides[get_db] = _gen
    monkeypatch.setattr(settings, "block_frequent_graperank_requests", True)
    monkeypatch.setattr(settings, "block_frequent_graperank_requests_minutes", 30)
    monkeypatch.setattr(
        "app.routers.user.router.enforce_manual_quota", AsyncMock(return_value=None)
    )
    create = AsyncMock(return_value=None)
    monkeypatch.setattr("app.routers.user.router.create_brainstorm_request", create)

    def _post(latest_manual_at):
        monkeypatch.setattr(
            "app.services.user_service.select_latest_blocking_manual_request_at_on_db",
            AsyncMock(return_value=latest_manual_at),
        )
        return client.post("/user/graperank"), create

    return _post


def test_manual_run_5_min_ago_blocks(trigger):
    response, create = trigger(utc_now() - timedelta(minutes=5))
    assert response.status_code == 403
    assert create.await_count == 0


def test_no_counting_manual_run_allows(trigger):
    response, create = trigger(None)
    assert response.status_code == 200
    assert create.await_count == 1


def test_manual_run_40_min_ago_allows(trigger):
    response, _ = trigger(utc_now() - timedelta(minutes=40))
    assert response.status_code == 200
