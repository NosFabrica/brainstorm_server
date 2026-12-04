"""Admin: each user's login clients, and the signup/last client on the user list."""

from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.core.database import get_db
from app.db_models import LoginClient
from app.repos.brainstorm_request_repo import build_recent_active_pubkeys_stmt
from app.routers.admin.router import verify_admin_access

PUBKEY = "a" * 64


@pytest.fixture
def admin_client(client):
    async def _fake_get_db():
        yield AsyncMock()

    from app.api import app

    app.dependency_overrides[verify_admin_access] = lambda: None
    app.dependency_overrides[get_db] = _fake_get_db
    return client


def test_a_users_login_clients_are_listed(admin_client, monkeypatch):
    seen = datetime(2026, 12, 4, 10, 0)
    rows = [
        LoginClient(
            client="Nostria",
            client_tag="Nostria",
            origin_host="nostria.app",
            login_count=3,
            first_seen=datetime(2026, 12, 1),
            last_seen=seen,
        ),
        LoginClient(
            client=None,
            client_tag=None,
            origin_host=None,
            login_count=1,
            first_seen=datetime(2026, 11, 30),
            last_seen=datetime(2026, 11, 30),
        ),
    ]
    lister = AsyncMock(return_value=rows)
    monkeypatch.setattr(
        "app.routers.admin.users.router.list_login_clients_on_db", lister
    )

    r = admin_client.get(f"/admin/users/{PUBKEY}/clients")

    assert r.status_code == 200
    assert lister.await_args.args[1] == PUBKEY
    assert r.json()["data"] == [
        {
            "client": "Nostria",
            "client_tag": "Nostria",
            "origin_host": "nostria.app",
            "login_count": 3,
            "first_seen": "2026-12-01T00:00:00",
            "last_seen": "2026-12-04T10:00:00",
        },
        {
            "client": None,
            "client_tag": None,
            "origin_host": None,
            "login_count": 1,
            "first_seen": "2026-11-30T00:00:00",
            "last_seen": "2026-11-30T00:00:00",
        },
    ]


def test_the_clients_route_is_admin_only(client):
    assert client.get(f"/admin/users/{PUBKEY}/clients").status_code == 403


def test_the_user_list_selects_signup_and_last_client():
    cols = build_recent_active_pubkeys_stmt().selected_columns.keys()

    assert {"signup_client", "last_client"} <= set(cols)
