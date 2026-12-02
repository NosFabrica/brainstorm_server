"""Startup catch-up of the periodic run: one run per 2-hour window."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.cronjobs import periodic_graperank_trigger as trigger

NOW = datetime(2026, 11, 28, 10, 41, 32)


@pytest.fixture
def triggered(monkeypatch):
    reasons: list[str] = []

    @asynccontextmanager
    async def no_db():
        yield None

    async def record(pubkey: str, reason: str) -> None:
        reasons.append(reason)

    monkeypatch.setattr(trigger, "db_session", no_db)
    monkeypatch.setattr(trigger, "utc_now", lambda: NOW)
    monkeypatch.setattr(trigger, "_trigger_graperank", record)
    return reasons


def _latest_is(monkeypatch, row) -> None:
    async def latest(db, pubkey: str):
        return row

    monkeypatch.setattr(trigger, "select_latest_brainstorm_request_on_db", latest)


def test_a_run_waiting_since_this_mark_is_not_queued_again(monkeypatch, triggered):
    _latest_is(
        monkeypatch,
        SimpleNamespace(status="waiting", created_at=datetime(2026, 11, 28, 10, 0, 0)),
    )
    asyncio.run(trigger._startup_catch_up("observer"))
    assert triggered == []


def test_a_run_from_an_earlier_window_does_not_cover_this_one(monkeypatch, triggered):
    _latest_is(
        monkeypatch,
        SimpleNamespace(status="waiting", created_at=datetime(2026, 11, 28, 8, 0, 0)),
    )
    asyncio.run(trigger._startup_catch_up("observer"))
    assert triggered == ["startup_catchup"]


def test_no_run_at_all_catches_up(monkeypatch, triggered):
    _latest_is(monkeypatch, None)
    asyncio.run(trigger._startup_catch_up("observer"))
    assert triggered == ["startup_catchup"]
