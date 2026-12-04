"""Which client a login came from: the login event's `client` tag, else the Origin host.

Driven through the real /verify route; the Observer table and the login_client
writes are faked, so this pins what gets recorded, not the SQL.
"""

import json

import pytest
from nostr_sdk import EventBuilder, Keys, Kind, Tag

from app.services import auth_service
from tests.test_login_rate_limit import observers, redis  # noqa: F401


@pytest.fixture
def recorded(monkeypatch) -> list[tuple[str, str | None, str | None]]:
    rows: list[tuple[str, str | None, str | None]] = []

    async def _record(_db, pubkey, client_tag, origin_host):
        rows.append((pubkey, client_tag, origin_host))
        return client_tag or origin_host

    monkeypatch.setattr(auth_service, "record_login_client_on_db", _record)
    return rows


def _login(client, keys: Keys, extra_tags=(), headers=None):
    pubkey = keys.public_key().to_hex()
    challenge = client.get(f"/authChallenge/{pubkey}").json()["data"]["challenge"]
    tags = [["t", "brainstorm_login"], ["challenge", challenge], *extra_tags]
    event = (
        EventBuilder(Kind(22242), "")
        .tags([Tag.parse(t) for t in tags])
        .sign_with_keys(keys)
    )
    return client.post(
        f"/authChallenge/{pubkey}/verify",
        json={"signed_event": json.loads(event.as_json())},
        headers=headers or {},
    )


@pytest.mark.usefixtures("redis", "observers")
def test_a_client_tag_is_recorded_with_the_origin_host(client, recorded):
    keys = Keys.generate()

    r = _login(
        client,
        keys,
        extra_tags=[["client", "Nostria", "31990:abc:def"]],
        headers={"Origin": "https://nostria.app"},
    )

    assert r.status_code == 200
    assert recorded == [(keys.public_key().to_hex(), "Nostria", "nostria.app")]


@pytest.mark.usefixtures("redis", "observers")
def test_without_a_client_tag_the_origin_host_is_recorded(client, recorded):
    _login(client, Keys.generate(), headers={"Origin": "https://example.org:8443"})

    assert recorded[0][1:] == (None, "example.org")


@pytest.mark.usefixtures("redis", "observers")
def test_a_native_login_with_no_tag_records_nothing_known(client, recorded):
    r = _login(client, Keys.generate(), extra_tags=[["client", ""]])

    assert r.status_code == 200
    assert recorded[0][1:] == (None, None)


@pytest.mark.usefixtures("redis", "observers")
def test_a_long_client_tag_is_cut_to_64_chars(client, recorded):
    _login(client, Keys.generate(), extra_tags=[["client", "x" * 100]])

    assert recorded[0][1] == "x" * 64


@pytest.fixture
def signups(monkeypatch) -> dict[str, str | None]:
    rows: dict[str, str | None] = {}

    async def _set(_db, pubkey, client):
        rows[pubkey] = client

    monkeypatch.setattr(auth_service, "set_signup_client_on_db", _set)
    return rows


@pytest.mark.usefixtures("redis", "recorded")
def test_a_new_account_records_its_signup_client(client, observers, signups):
    keys = Keys.generate()

    _login(client, keys, headers={"Origin": "https://nostria.app"})

    assert signups == {keys.public_key().to_hex(): "nostria.app"}


@pytest.mark.usefixtures("redis", "recorded")
def test_an_existing_account_keeps_its_signup_client(client, observers, signups):
    keys = Keys.generate()
    observers.add(keys.public_key().to_hex())

    _login(client, keys, extra_tags=[["client", "Amethyst"]])

    assert signups == {}


@pytest.mark.usefixtures("redis", "recorded")
def test_the_signup_client_is_the_recorded_client(client, observers, signups):
    keys = Keys.generate()
    host = "a" * 70 + ".example"

    _login(client, keys, headers={"Origin": f"https://{host}"})

    assert signups[keys.public_key().to_hex()] == host


@pytest.mark.usefixtures("redis", "observers")
def test_a_failed_client_write_does_not_block_the_login(client, monkeypatch):
    async def _fail(*_args):
        raise RuntimeError("db down")

    monkeypatch.setattr(auth_service, "record_login_client_on_db", _fail)

    response = _login(client, Keys.generate(), extra_tags=[["client", "Amethyst"]])

    assert response.status_code == 200
    assert response.json()["data"]["token"]
