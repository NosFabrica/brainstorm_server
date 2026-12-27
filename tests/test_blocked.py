"""Blocked accounts: the public check, `/admin/blocked`, and what must never leak:
a blocked account is held at 0 like a compromised one, and nothing says it is
either. The table itself is in tests/integration/test_blocked_pubkeys_integration.py."""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.routers.admin.router import verify_admin_access
from app.routers.blocked.router import rate_limit_check_blocked

NPUB = "npub18ams6ewn5aj2n3wt2qawzglx9mr4nzksxhvrdc4gzrecw7n5tvjqctp424"
HEX = "3f770d65d3a764a9c5cb503ae123e62ec7598ad035d836e2a810f3877a745b24"
OTHER = "1" * 64
ADMIN = "app.routers.admin.blocked.router"
PUBLIC = "app.routers.blocked.router"


@pytest.fixture(autouse=True)
def _no_kept_prefixes():
    from app.services.blocked_service import forget_blocked_prefixes

    forget_blocked_prefixes()
    yield
    forget_blocked_prefixes()


@pytest.fixture
def anonymous():
    from fastapi.testclient import TestClient

    from app.api import app

    app.dependency_overrides[rate_limit_check_blocked] = lambda: None
    yield TestClient(app)
    app.dependency_overrides.pop(rate_limit_check_blocked, None)


@pytest.fixture
def admin_client(client):
    from app.api import app

    app.dependency_overrides[verify_admin_access] = lambda: None
    yield client


def _row(case_ref=None):
    at = datetime(2026, 12, 27)
    return SimpleNamespace(
        pubkey=HEX, case_ref=case_ref, added_by=None, created_at=at, updated_at=at
    )


# --- the public check ---------------------------------------------------------


def test_the_check_says_yes_or_no_and_nothing_else(anonymous, monkeypatch):
    monkeypatch.setattr(
        f"{PUBLIC}.check_blocked",
        AsyncMock(return_value=[(OTHER, False), (HEX, True)]),
    )
    response = anonymous.post("/blocked", json={"pubkeys": [OTHER, NPUB]})

    assert response.status_code == 200
    assert response.json()["data"] == {
        "results": [
            {"pubkey": OTHER, "blocked": False},
            {"pubkey": HEX, "blocked": True},
        ]
    }


def test_the_check_refuses_bad_and_oversized_batches(anonymous):
    assert anonymous.post("/blocked", json={"pubkeys": []}).status_code == 422
    assert anonymous.post("/blocked", json={"pubkeys": ["nope"]}).status_code == 422
    assert anonymous.post("/blocked", json={"pubkeys": [OTHER] * 51}).status_code == 413


def test_the_check_is_rate_limited(anonymous):
    from app.api import app

    def _tripped():
        raise HTTPException(status_code=429)

    app.dependency_overrides[rate_limit_check_blocked] = _tripped
    assert anonymous.post("/blocked", json={"pubkeys": [OTHER]}).status_code == 429


def test_the_prefixes_give_away_three_characters(anonymous, monkeypatch):
    from contextlib import asynccontextmanager

    from app.services import blocked_service

    @asynccontextmanager
    async def _session():
        yield None

    monkeypatch.setattr(blocked_service, "db_session", _session)
    monkeypatch.setattr(
        blocked_service,
        "select_blocked_pubkeys_on_db",
        AsyncMock(return_value={HEX, "3f7" + "0" * 61, OTHER}),
    )
    response = anonymous.get("/blocked/prefixes")

    assert response.json()["data"] == {"prefix_length": 3, "prefixes": ["111", "3f7"]}
    assert "max-age=60" in response.headers["cache-control"]


def test_the_prefixes_are_read_once_until_an_account_is_blocked(monkeypatch):
    from contextlib import asynccontextmanager

    from app.services import blocked_service

    @asynccontextmanager
    async def _session():
        yield None

    read = AsyncMock(return_value={HEX})
    monkeypatch.setattr(blocked_service, "db_session", _session)
    monkeypatch.setattr(blocked_service, "select_blocked_pubkeys_on_db", read)
    assert asyncio.run(blocked_service.blocked_prefixes()) == ["3f7"]
    read.return_value = {HEX, OTHER}
    assert asyncio.run(blocked_service.blocked_prefixes()) == ["3f7"]
    read.assert_awaited_once()

    blocked_service.forget_blocked_prefixes()
    # A failed read answers with an error, never "nobody is blocked", and isn't kept.
    read.side_effect = OSError("down")
    with pytest.raises(OSError):
        asyncio.run(blocked_service.blocked_prefixes())
    read.side_effect = None
    assert asyncio.run(blocked_service.blocked_prefixes()) == ["111", "3f7"]


def test_there_is_no_public_list(anonymous):
    assert anonymous.get("/blocked").status_code == 405


# --- admin ----------------------------------------------------------------------


def test_put_blocks_the_account_and_zeroes_it(admin_client, caller, monkeypatch):
    add, zero = AsyncMock(return_value=_row("CASE-1")), AsyncMock()
    monkeypatch.setattr(f"{ADMIN}.add_blocked", add)
    monkeypatch.setattr(f"{ADMIN}.zero_now", zero)
    monkeypatch.setattr(f"{ADMIN}.get_blocked", AsyncMock(return_value=None))

    response = admin_client.put(f"/admin/blocked/{NPUB}", json={"case_ref": "CASE-1"})

    assert response.status_code == 200
    assert response.json()["case_ref"] == "CASE-1"
    add.assert_awaited_once_with(HEX, "CASE-1", caller.pubkey)
    zero.assert_awaited_once_with(HEX, wait_seconds=0)


@pytest.mark.parametrize(
    "body",
    [
        {"case_ref": "ab" * 32},  # an event id
        {"case_ref": "https://example.com/1.jpg"},
        {"case_ref": "note1abc", "reason": "what it posted"},
        {"case_ref": ""},
    ],
)
def test_the_row_takes_a_case_number_only(admin_client, monkeypatch, body):
    add = AsyncMock()
    monkeypatch.setattr(f"{ADMIN}.add_blocked", add)
    assert admin_client.put(f"/admin/blocked/{HEX}", json=body).status_code == 422
    add.assert_not_awaited()


def test_delete_unblocks_or_404s(admin_client, monkeypatch):
    monkeypatch.setattr(f"{ADMIN}.remove_blocked", AsyncMock(side_effect=[True, False]))
    assert admin_client.delete(f"/admin/blocked/{NPUB}").status_code == 204
    assert admin_client.delete(f"/admin/blocked/{HEX}").status_code == 404


def test_only_admins_read_or_change_the_list(client, anonymous, monkeypatch):
    add = AsyncMock()
    monkeypatch.setattr(f"{ADMIN}.add_blocked", add)
    assert client.get("/admin/blocked").status_code == 403
    assert client.put(f"/admin/blocked/{HEX}", json={}).status_code == 403
    assert client.delete(f"/admin/blocked/{HEX}").status_code == 403
    add.assert_not_awaited()


# --- held at 0, and never called compromised ---------------------------------------


@pytest.fixture
def only_blocked(monkeypatch):
    """HEX is blocked and not compromised."""
    from contextlib import asynccontextmanager

    from app.services import compromised_authors as cache

    @asynccontextmanager
    async def _session():
        yield None

    monkeypatch.setattr(cache, "db_session", _session)
    monkeypatch.setattr(
        cache, "select_compromised_pubkeys_on_db", AsyncMock(return_value=set())
    )
    monkeypatch.setattr(
        cache, "select_held_pubkeys_on_db", AsyncMock(return_value={HEX})
    )
    cache.forget_compromised_authors()
    yield cache
    cache._compromised._keys = cache._held._keys = frozenset()
    cache.forget_compromised_authors()


def test_a_blocked_key_is_held_but_not_reported_compromised(only_blocked):
    assert asyncio.run(only_blocked.held_authors()) == {HEX}
    assert asyncio.run(only_blocked.compromised_authors()) == frozenset()


def test_a_blocked_account_gets_no_run_and_a_neutral_refusal(monkeypatch):
    from app.services import brainstorm_request_service as service

    monkeypatch.setattr(
        service, "select_compromised_on_db", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(service, "select_blocked_on_db", AsyncMock(return_value=_row()))
    with pytest.raises(HTTPException) as e:
        asyncio.run(service.create_brainstorm_request(MagicMock(), HEX, HEX))
    assert e.value.status_code == 409
    assert "compromised" not in e.value.detail and "blocked" not in e.value.detail


def test_a_blocked_accounts_follow_list_is_refused_neutrally(
    client, caller, mock_kind3_write, monkeypatch
):
    from tests.test_follow_list import _follow_body

    monkeypatch.setattr(
        "app.services.onboarding_service.held_authors",
        AsyncMock(return_value=frozenset({caller.pubkey})),
    )
    response = client.post("/user/followList", json=_follow_body(caller))

    assert response.status_code == 403
    assert "compromised" not in response.text and "blocked" not in response.text
    assert mock_kind3_write.await_count == 0
