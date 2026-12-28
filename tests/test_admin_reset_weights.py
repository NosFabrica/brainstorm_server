"""An admin resets an account's weights: the preset goes back to Default and the
custom set is removed. The account's algorithm is left alone, and no admin
route writes weights for someone else."""

from unittest.mock import AsyncMock

import pytest

from app.core.database import get_db
from app.routers.admin.router import verify_admin_access

PUBKEY = "b" * 64
ROUTER = "app.routers.admin.users.router"


@pytest.fixture
def admin(client, monkeypatch):
    from app.api import app

    async def _fake_get_db():
        yield AsyncMock()

    app.dependency_overrides[verify_admin_access] = lambda: None
    app.dependency_overrides[get_db] = _fake_get_db
    calls = {
        "set_graperank_preset_by_pubkey_on_db": AsyncMock(),
        "clear_graperank_custom_params_by_pubkey_on_db": AsyncMock(),
        "get_graperank_preset_by_pubkey_on_db": AsyncMock(return_value="CUSTOM"),
        "get_graperank_custom_params_by_pubkey_on_db": AsyncMock(
            return_value={"rigor": 0.9}
        ),
        "brainstorm_nsec_exists_by_pubkey_on_db": AsyncMock(return_value=True),
    }
    for name, value in calls.items():
        monkeypatch.setattr(f"{ROUTER}.{name}", value)
    calls["client"] = client
    return calls


def test_a_reset_puts_the_account_on_default_and_removes_its_weights(admin):
    response = admin["client"].post(f"/admin/users/{PUBKEY}/score-settings/reset")

    assert response.status_code == 200
    assert response.json() == {
        "pubkey": PUBKEY,
        "preset_before": "CUSTOM",
        "had_custom_weights": True,
        "preset": "DEFAULT",
    }
    assert admin["set_graperank_preset_by_pubkey_on_db"].await_args.args[1:] == (
        PUBKEY,
        "DEFAULT",
    )
    assert (
        admin["clear_graperank_custom_params_by_pubkey_on_db"].await_args.args[1]
        == PUBKEY
    )


def test_a_reset_is_logged_with_who_did_it_and_for_whom(admin, caller, caplog):
    with caplog.at_level("INFO"):
        admin["client"].post(f"/admin/users/{PUBKEY}/score-settings/reset")

    line = next(
        r.getMessage()
        for r in caplog.records
        if "score settings reset" in r.getMessage()
    )
    assert caller.pubkey in line and PUBKEY in line


def test_an_account_with_nothing_to_reset_is_reported_as_such(admin):
    admin["get_graperank_preset_by_pubkey_on_db"].return_value = None
    admin["get_graperank_custom_params_by_pubkey_on_db"].return_value = None

    body = admin["client"].post(f"/admin/users/{PUBKEY}/score-settings/reset").json()

    assert body["preset_before"] == "DEFAULT" and body["had_custom_weights"] is False


def test_an_account_that_does_not_exist_is_a_404(admin):
    admin["brainstorm_nsec_exists_by_pubkey_on_db"].return_value = False

    response = admin["client"].post(f"/admin/users/{PUBKEY}/score-settings/reset")

    assert response.status_code == 404
    admin["set_graperank_preset_by_pubkey_on_db"].assert_not_awaited()


def test_no_admin_route_writes_weights_for_another_account():
    from app.api import app

    writers = [
        path
        for path in app.openapi()["paths"]
        if path.startswith("/admin") and "preset/custom" in path
    ]
    assert writers == []
