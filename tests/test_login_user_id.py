"""A successful login gives the account its User id; the Scorecard table is faked."""

import pytest
from nostr_sdk import Keys

from app.core.config import settings
from app.services import auth_service
from tests.test_login_rate_limit import _login, observers, redis  # noqa: F401


@pytest.fixture
def table(monkeypatch) -> dict[str, int]:
    rows: dict[str, int] = {}

    async def ids_for(pubkeys, create=True):
        assert create
        for pk in pubkeys:
            rows.setdefault(pk, len(rows) + 1)
        return {pk: rows[pk] for pk in pubkeys}

    monkeypatch.setattr(settings, "user_ids_enabled", True)
    monkeypatch.setattr(auth_service, "ids_for", ids_for)
    return rows


@pytest.mark.usefixtures("redis", "observers")
def test_a_new_account_has_a_user_id_after_login(client, table):
    keys = Keys.generate()

    assert _login(client, keys).status_code == 200

    assert keys.public_key().to_hex() in table


@pytest.mark.usefixtures("redis", "observers")
def test_a_scorecard_error_does_not_fail_the_login(client, monkeypatch):
    async def broken(pubkeys, create=True):
        raise OSError("scorecard database unreachable")

    monkeypatch.setattr(settings, "user_ids_enabled", True)
    monkeypatch.setattr(auth_service, "ids_for", broken)

    assert _login(client, Keys.generate()).status_code == 200


@pytest.mark.usefixtures("redis", "observers")
def test_no_user_id_is_made_while_ids_are_off(client, table, monkeypatch):
    monkeypatch.setattr(settings, "user_ids_enabled", False)

    assert _login(client, Keys.generate()).status_code == 200

    assert table == {}
