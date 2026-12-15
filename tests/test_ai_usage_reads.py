"""What a reader has spent through the AI gateway: `/user/aiUsage` and
`/admin/aiUsage/{pubkey}` (stories/ai-gateway/1, AC12, AC13; handles from its
test plan). Mounted on a fresh app; `verify_token` overridden with a chosen
caller, `verify_admin_access` real against a patched whitelist; the ledger's
reads patched. No database."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy.exc
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from fastapi_pagination import Page

from app.core import database
from app.core.config import settings
from app.core.database import get_db
from app.schemas.schemas import AiUsageCallItem
from app.services import ai_quota
from app.utils.api_validators import verify_token
from app.utils.auth.auth_models import JWTData
from tests.ai_gateway_support import (
    ADMIN,
    READER,
    STORE_FAILURE_IDS,
    STORE_FAILURES,
    STRANGER,
    FakeDb,
)

NOW = datetime(2026, 12, 15, 12, 0, 0)
WINDOW = 2_592_000
USER_USAGE = "/user/aiUsage"


def admin_usage(pubkey: str = READER) -> str:
    return f"/admin/aiUsage/{pubkey}"


@pytest.fixture
def reads(monkeypatch):
    """The gateway on, ADMIN on the whitelist, time frozen. Returns the fake
    request session, whose statements fail when `fails_with` is set."""
    monkeypatch.setattr(settings, "ai_gateway_enabled", True)
    monkeypatch.setattr(settings, "admin_enabled", True)
    monkeypatch.setattr(
        "app.routers.admin.router.get_whitelisted_pubkeys", lambda: {ADMIN}
    )
    monkeypatch.setattr(ai_quota, "utc_now", lambda: NOW)
    return FakeDb()


def mounted_app(
    db: FakeDb, as_pubkey: str | None = READER, real_token_check: bool = False
) -> FastAPI:
    from app.routers.ai_gateway import include_ai_gateway_routers

    target = APIRouter()
    include_ai_gateway_routers(target)
    app = FastAPI()
    app.include_router(target)

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    if not real_token_check:

        async def _as(request: Request) -> None:
            request.state.jwt_data = JWTData(nostr_pubkey=as_pubkey or "")

        app.dependency_overrides[verify_token] = _as
    return app


def _ledger(
    monkeypatch, *, limit: int | None, rows: list[tuple[datetime, int]], name="Paid"
) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    policy = SimpleNamespace(
        ai_token_limit=limit, ai_token_window_seconds=WINDOW, name=name
    )

    async def _policy(db, pubkey):
        seen["policy_for"] = pubkey
        return policy

    async def _rows(db, pubkey, window_start):
        seen["rows_for"] = pubkey
        seen["window_start"] = window_start
        return rows

    monkeypatch.setattr(ai_quota, "get_scheduling_for_pubkey_on_db", _policy)
    monkeypatch.setattr(ai_quota, "counted_rows_since_on_db", _rows)
    return seen


# --- AC12: the reader's own ----------------------------------------------------------------


@pytest.mark.parametrize(
    "limit, rows, used, resets",
    [
        (None, [(NOW - timedelta(days=2), 900)], 900, None),
        (
            1000,
            [(NOW - timedelta(days=2), 400), (NOW - timedelta(days=1), 300)],
            700,
            None,
        ),
        (
            1000,
            [(NOW - timedelta(days=2), 800), (NOW - timedelta(days=1), 300)],
            1100,
            (NOW - timedelta(days=2) + timedelta(seconds=WINDOW)).isoformat() + "Z",
        ),
    ],
    ids=["uncapped", "under", "over"],
)
def test_user_ai_usage_answers_own_summary(
    reads, monkeypatch, limit, rows, used, resets
):  # U12
    seen = _ledger(monkeypatch, limit=limit, rows=rows)
    answer = TestClient(mounted_app(reads)).get(USER_USAGE)
    assert answer.status_code == 200
    body = answer.json()
    assert body["code"] == 200
    assert body["data"] == {
        "used_tokens": used,
        "limit_tokens": limit,
        "window_seconds": WINDOW,
        "resets_at": resets,
        "policy": "Paid",
    }
    # The signed-in reader's own, read over their window.
    assert seen["policy_for"] == READER and seen["rows_for"] == READER
    assert seen["window_start"] == NOW - timedelta(seconds=WINDOW)


def test_a_limit_of_zero_reads_with_no_reset(reads, monkeypatch):  # S9
    _ledger(monkeypatch, limit=0, rows=[], name="Free")
    data = TestClient(mounted_app(reads)).get(USER_USAGE).json()["data"]
    assert data["limit_tokens"] == 0 and data["resets_at"] is None
    assert data["used_tokens"] == 0 and data["policy"] == "Free"


@pytest.mark.parametrize(
    "header", [None, "Bearer garbage"], ids=["no header", "bad token"]
)
def test_user_ai_usage_needs_sign_in(reads, monkeypatch, header):  # U12
    summary = AsyncMock()
    monkeypatch.setattr(ai_quota, "usage_summary", summary)
    client = TestClient(mounted_app(reads, real_token_check=True))
    headers = {"Authorization": header} if header else {}
    assert client.get(USER_USAGE, headers=headers).status_code == 401
    summary.assert_not_awaited()


@pytest.mark.parametrize("route", ["user", "admin"])
def test_usage_reads_answer_503_when_the_ledger_is_down(
    reads, monkeypatch, route
):  # U12
    unavailable = AsyncMock(side_effect=ai_quota.AiUsageUnavailable())
    monkeypatch.setattr(ai_quota, "usage_summary", unavailable)
    monkeypatch.setattr(ai_quota, "admin_usage_view", unavailable)
    client = TestClient(mounted_app(reads, as_pubkey=ADMIN))
    answer = client.get(USER_USAGE if route == "user" else admin_usage())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"


def _fail_as_the_stack_does(monkeypatch, db: FakeDb, failure: BaseException) -> None:
    """The real reads on a session that fails: for the 500 case, the real
    Policy read turns the statement's SQLAlchemyError into it."""
    # `execute_db_statement`'s log call has a stray argument pytest's log
    # capture raises on (see OPEN.md).
    monkeypatch.setattr(database, "logger", MagicMock())
    if isinstance(failure, HTTPException):
        db.fails_with = sqlalchemy.exc.OperationalError(
            "SELECT", {}, Exception("server closed the connection")
        )
    else:
        db.fails_with = failure


@pytest.mark.parametrize("failure", STORE_FAILURES, ids=STORE_FAILURE_IDS)
@pytest.mark.parametrize("route", ["user", "admin"])
def test_usage_summary_maps_store_errors(reads, monkeypatch, route, failure):  # U12c
    _fail_as_the_stack_does(monkeypatch, reads, failure)
    client = TestClient(mounted_app(reads, as_pubkey=ADMIN))
    answer = client.get(USER_USAGE if route == "user" else admin_usage())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"
    assert "server closed" not in answer.text


@pytest.mark.parametrize("failure", STORE_FAILURES, ids=STORE_FAILURE_IDS)
def test_admin_page_read_failing_is_a_503(reads, monkeypatch, failure):  # U12c
    """The summary reads, then the page's own query fails."""
    _ledger(monkeypatch, limit=None, rows=[])
    paging_error = (
        sqlalchemy.exc.OperationalError("SELECT", {}, Exception("gone"))
        if isinstance(failure, HTTPException)
        else failure
    )
    monkeypatch.setattr(ai_quota, "apaginate", AsyncMock(side_effect=paging_error))
    answer = TestClient(mounted_app(reads, as_pubkey=ADMIN)).get(admin_usage())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"


@pytest.mark.parametrize("route", ["user", "admin"])
def test_no_policy_refuses_the_reads(reads, monkeypatch, route):  # U7d (reads)
    monkeypatch.setattr(
        ai_quota, "get_scheduling_for_pubkey_on_db", AsyncMock(return_value=None)
    )
    rows = AsyncMock()
    monkeypatch.setattr(ai_quota, "counted_rows_since_on_db", rows)
    client = TestClient(mounted_app(reads, as_pubkey=ADMIN))
    answer = client.get(USER_USAGE if route == "user" else admin_usage())
    assert answer.status_code == 503
    assert answer.headers["x-reason"] == "ai-usage-unavailable"


# --- AC13: the admin's ---------------------------------------------------------------------


def _call(id: int, started_at: datetime, **changes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "id": id,
        "caller": "observer",
        "model": "brainstorm-observer",
        "admission": "under_limit",
        "status": "answered",
        "reserved_tokens": 150,
        "prompt_tokens": 40,
        "completion_tokens": 9,
        "charged_tokens": 49,
        "estimated": False,
        "upstream_status": 200,
        "started_at": started_at,
        "ended_at": started_at + timedelta(seconds=3),
    }
    values.update(changes)
    return SimpleNamespace(**values)


def test_admin_ai_usage_answers_summary_and_newest_first_calls(
    reads, monkeypatch
):  # U13
    newer, older = NOW - timedelta(hours=1), NOW - timedelta(days=1)
    _ledger(monkeypatch, limit=100, rows=[(older, 49), (newer, 60)])
    statements: list[str] = []

    async def fake_apaginate(db, statement, *, params, transformer):
        statements.append(str(statement))
        items = transformer(
            [
                _call(2, newer, status="in_flight", charged_tokens=None, ended_at=None),
                _call(1, older),
            ]
        )
        return Page[AiUsageCallItem](
            items=items, total=2, page=params.page, size=params.size, pages=1
        )

    monkeypatch.setattr(ai_quota, "apaginate", fake_apaginate)
    answer = TestClient(mounted_app(reads, as_pubkey=ADMIN)).get(
        admin_usage(), params={"page": 1, "size": 10}
    )
    assert answer.status_code == 200
    body = answer.json()
    assert "code" not in body, "the admin read is raw, not enveloped"
    assert body["pubkey"] == READER
    assert body["used_tokens"] == 109 and body["limit_tokens"] == 100
    assert body["resets_at"] == (older + timedelta(seconds=WINDOW)).isoformat() + "Z"
    assert body["calls"]["items"][1]["started_at"] == older.isoformat() + "Z"
    assert [c["id"] for c in body["calls"]["items"]] == [2, 1]
    assert body["calls"]["items"][0]["status"] == "in_flight"
    assert body["calls"]["size"] == 10
    [sql] = statements
    assert "ORDER BY ai_usage.started_at DESC, ai_usage.id DESC" in sql
    assert "ai_usage.pubkey" in sql


def test_admin_ai_usage_refuses_non_admin(reads, monkeypatch):  # U13
    view = AsyncMock()
    monkeypatch.setattr(ai_quota, "admin_usage_view", view)
    answer = TestClient(mounted_app(reads, as_pubkey=STRANGER)).get(admin_usage())
    assert answer.status_code == 403
    view.assert_not_awaited()


@pytest.mark.parametrize(
    "pubkey",
    ["C" * 64, "c" * 63, "z" * 64, "npub1xyz"],
    ids=["uppercase", "63 chars", "not hex", "an npub"],
)
def test_admin_ai_usage_rejects_a_bad_pubkey(reads, monkeypatch, pubkey):  # U13
    view = AsyncMock()
    monkeypatch.setattr(ai_quota, "admin_usage_view", view)
    answer = TestClient(mounted_app(reads, as_pubkey=ADMIN)).get(admin_usage(pubkey))
    assert answer.status_code == 422
    view.assert_not_awaited()
