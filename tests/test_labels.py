"""Account labels on the wire: who may send, decide and ask, and what is told."""

from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.routers.admin.router import verify_admin_access
from app.routers.labels.router import rate_limit_appeal, rate_limit_check_labels
from app.schemas.label_schemas import LabelStatus

HEX, KEY = "1" * 64, "k" * 40
SERVICE = "app.routers.internal_labels.router"
PUBLIC = "app.routers.labels.router"


@pytest.fixture
def anonymous():
    from fastapi.testclient import TestClient

    from app.api import app

    app.dependency_overrides[rate_limit_check_labels] = lambda: None
    app.dependency_overrides[rate_limit_appeal] = lambda: None
    yield TestClient(app)
    app.dependency_overrides.pop(rate_limit_check_labels, None)
    app.dependency_overrides.pop(rate_limit_appeal, None)


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


def test_the_service_needs_its_key_and_without_one_there_is_nothing(
    anonymous, monkeypatch
):
    monkeypatch.setattr(f"{SERVICE}.decided_campaigns", AsyncMock(return_value=[]))
    url = "/internal/labels/campaigns"
    assert anonymous.get(url, headers=_bearer("")).status_code == 404
    monkeypatch.setattr(settings, "label_service_key", KEY)
    assert anonymous.get(url).status_code == 401
    assert anonymous.get(url, headers=_bearer(KEY + "x")).status_code == 401
    assert anonymous.get(url, headers=_bearer(KEY)).json() == {"campaigns": []}


def test_a_private_finding_may_say_nothing(anonymous, monkeypatch):
    record = AsyncMock(return_value=1)
    monkeypatch.setattr(f"{SERVICE}.record_accounts", record)
    monkeypatch.setattr(settings, "label_service_key", KEY)

    def send(**finding):
        return anonymous.post(
            "/internal/labels/accounts",
            json={"accounts": [{"pubkey": HEX, "label": "private", **finding}]},
            headers=_bearer(KEY),
        )

    assert send(evidence="what it posted").status_code == 422
    assert send(event_ids=["2" * 64]).status_code == 422
    record.assert_not_awaited()
    assert send().status_code == 200


def test_the_public_answer_is_the_label_and_never_why(anonymous, monkeypatch):
    monkeypatch.setattr(settings, "labels_public", True)
    told = LabelStatus(pubkey=HEX, label="scam", copies=None, bot=False)
    monkeypatch.setattr(f"{PUBLIC}.check_labels", AsyncMock(return_value=[told]))
    response = anonymous.post("/labels", json={"pubkeys": [HEX]})
    assert response.json()["data"] == {
        "results": [{"pubkey": HEX, "label": "scam", "copies": None, "bot": False}]
    }
    assert anonymous.post("/labels", json={"pubkeys": ["nope"]}).status_code == 422
    assert anonymous.post("/labels", json={"pubkeys": [HEX] * 101}).status_code == 413


def test_switched_off_there_is_nothing_to_ask(anonymous):
    assert anonymous.post("/labels", json={"pubkeys": [HEX]}).status_code == 404


def test_an_appeal_needs_a_session_and_a_label(anonymous, client, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api import app

    ask = AsyncMock(return_value=True)
    monkeypatch.setattr(f"{PUBLIC}.appeal", ask)
    assert client.post("/labels/appeal", json={"text": " it isn't "}).status_code == 200
    assert ask.await_args.args[1] == "it isn't"
    ask.return_value = False
    assert client.post("/labels/appeal", json={"text": "x"}).status_code == 404
    assert client.post("/labels/appeal", json={"text": "  "}).status_code == 422
    app.dependency_overrides.pop(verify_admin_access, None)
    assert TestClient(app).get("/admin/labels/summary").status_code in (401, 403)


def test_a_short_service_key_is_refused():
    from app.core.config import Settings

    with pytest.raises(ValueError, match="LABEL_SERVICE_KEY"):
        Settings(label_service_key="short")
