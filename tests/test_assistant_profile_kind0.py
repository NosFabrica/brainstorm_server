"""What the Assistant's kind 0 actually carries when it goes out.

Drives `POST /user/assistantProfile` through the real router + service, with the
Nostr client faked at its import site: `sign_event_builder` signs the *real*
builder with the Assistant's keys, so `send_event` receives a real event whose
content JSON is the one clients will see.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nostr_sdk import EventBuilder, Keys, Kind

from app.core.config import settings
from app.core.database import get_db


@pytest.fixture
def assistant_keys() -> Keys:
    return Keys.generate()


@pytest.fixture
def sent_events(client, monkeypatch, assistant_keys) -> list:
    """Fake the whole Nostr side; return the list of events handed to send_event."""
    from app.api import app

    captured: list = []
    owner_kind0 = EventBuilder(Kind(0), json.dumps({"name": "alice"})).sign_with_keys(
        Keys.generate()
    )

    async def _fake_get_db():
        yield AsyncMock()

    app.dependency_overrides[get_db] = _fake_get_db

    async def _fake_profiles(pubkeys):
        return {pk: json.loads(owner_kind0.as_json()) for pk in pubkeys}

    # The owner's kind-0 comes from our search relay.
    monkeypatch.setattr(
        "app.services.assistant_profile_service.fetch_profiles", _fake_profiles
    )

    monkeypatch.setattr(
        "app.services.assistant_profile_service.select_brainstorm_nsec_by_pubkey_on_db",
        AsyncMock(
            return_value=SimpleNamespace(nsec=assistant_keys.secret_key().to_bech32())
        ),
    )

    class _FakeClient:
        def __init__(self, *_, **__):
            self.relays: list[str] = []

        async def add_relay(self, url):
            self.relays.append(url)

        async def connect(self):
            pass

        async def fetch_events(self, *_, **__):
            return SimpleNamespace(to_vec=lambda: [owner_kind0])

        async def sign_event_builder(self, builder):
            return builder.sign_with_keys(assistant_keys)

        async def send_event(self, event):
            captured.append(event)
            return SimpleNamespace(success=["ok"], failed={})

        async def disconnect(self):
            pass

    monkeypatch.setattr("app.services.assistant_profile_service.Client", _FakeClient)

    return captured


def _publish(client) -> dict:
    r = client.post("/user/assistantProfile")
    assert r.status_code == 200, r.text
    return r.json()


def _of_kind(sent_events: list, kind: int) -> list:
    return [e for e in sent_events if e.kind().as_u16() == kind]


def _content(sent_events: list) -> dict:
    kind0s = _of_kind(sent_events, 0)
    assert len(kind0s) == 1
    return json.loads(kind0s[0].content())


def test_website_is_the_frontend_url(client, sent_events):
    _publish(client)
    assert _content(sent_events)["website"] == settings.frontend_url


def test_nip05_is_the_derivation_of_the_assistant_pubkey(
    client, sent_events, assistant_keys
):
    from app.utils.assistant_nip05 import compute_assistant_nip05

    _publish(client)
    expected = compute_assistant_nip05(assistant_keys.public_key().to_hex())
    assert expected is not None
    assert _content(sent_events)["nip05"] == expected


def test_nip05_is_omitted_when_frontend_url_has_no_hostname(
    client, sent_events, monkeypatch
):
    monkeypatch.setattr(settings, "frontend_url", "")

    _publish(client)
    assert "nip05" not in _content(sent_events)


def test_existing_metadata_fields_are_preserved(client, sent_events):
    _publish(client)
    content = _content(sent_events)
    assert content["name"] == "alice's Brainstorm Assistant"
    assert content["display_name"] == "alice's Brainstorm Assistant"
    assert content["about"].startswith("I am the Brainstorm Assistant")


def test_response_carries_the_event_id_and_assistant_pubkey(
    client, sent_events, assistant_keys
):
    body = _publish(client)["data"]
    assert body["assistant_pubkey"] == assistant_keys.public_key().to_hex()
    assert body["event_id"] == sent_events[0].id().to_hex()


def test_owner_name_lookup_failure_degrades_to_the_pubkey_prefix(
    client, sent_events, monkeypatch, caller
):
    """A relay hiccup on the owner kind-0 read must not abort the whole
    publish — the upload task leans on this to never skip a profile."""
    monkeypatch.setattr(
        "app.services.assistant_profile_service._fetch_owner_name",
        AsyncMock(side_effect=Exception("relay timed out")),
    )

    _publish(client)

    expected = f"{caller.pubkey[:6]}'s Brainstorm Assistant"
    assert _content(sent_events)["name"] == expected


def test_picture_and_banner_are_the_ui_hosted_assistant_images(
    client, sent_events, monkeypatch
):
    monkeypatch.setattr(settings, "frontend_url", "https://brainstorm.world/")

    _publish(client)
    content = _content(sent_events)
    assert content["picture"] == "https://brainstorm.world/assistant-default.jpg"
    assert content["banner"] == "https://brainstorm.world/assistant-banner.jpg"


def test_picture_and_banner_are_omitted_without_a_frontend_url(
    client, sent_events, monkeypatch
):
    monkeypatch.setattr(settings, "frontend_url", "")

    _publish(client)
    content = _content(sent_events)
    assert "picture" not in content
    assert "banner" not in content


def test_relay_list_points_at_the_scores_relay(client, sent_events, assistant_keys):
    _publish(client)
    relay_lists = _of_kind(sent_events, 10002)
    assert len(relay_lists) == 1
    event = relay_lists[0]
    assert event.author().to_hex() == assistant_keys.public_key().to_hex()
    relays = [t.as_vec()[1] for t in event.tags().to_vec() if t.as_vec()[0] == "r"]
    assert relays[0] == settings.nostr_upload_ta_events_relay_public_url
    assert len(relays) == len(set(relays))


def test_relay_list_failure_does_not_fail_the_profile_publish(
    client, sent_events, monkeypatch
):
    from nostr_sdk import EventBuilder as RealEventBuilder

    class _NoRelayListBuilder:
        def __init__(self, kind, content):
            if kind.as_u16() == 10002:
                raise RuntimeError("boom")
            self._inner = RealEventBuilder(kind=kind, content=content)

        def tags(self, tags):
            self._inner = self._inner.tags(tags)
            return self

        def sign_with_keys(self, keys):
            return self._inner.sign_with_keys(keys)

    monkeypatch.setattr(
        "app.services.assistant_profile_service.EventBuilder", _NoRelayListBuilder
    )

    _publish(client)
    assert len(_of_kind(sent_events, 0)) == 1


def test_both_events_go_out_together_and_a_kind_0_no_relay_took_still_fails(
    client, sent_events, monkeypatch, caller
):
    from app.services import assistant_profile_service as service

    async def body(kind0_success: list[str]):
        both = asyncio.Barrier(2)

        class _Together(service.Client):
            async def send_event(self, event):
                await asyncio.wait_for(both.wait(), 1)
                await super().send_event(event)
                kind0 = event.kind().as_u16() == 0
                return SimpleNamespace(
                    success=kind0_success if kind0 else ["ok"], failed={}
                )

        monkeypatch.setattr(service, "Client", _Together)
        return await service.publish_assistant_kind0_for_user(
            AsyncMock(), caller.pubkey
        )

    real = service.Client
    asyncio.run(body(["ok"]))
    assert sorted(e.kind().as_u16() for e in sent_events) == [0, 10002]
    monkeypatch.setattr(service, "Client", real)
    with pytest.raises(Exception, match="Failed to publish kind 0"):
        asyncio.run(body([]))


def test_the_database_connection_is_given_back_before_the_relays(
    client, sent_events, monkeypatch, caller
):
    """They can take many seconds, and an open transaction holds up an index
    built while the server runs."""
    from app.services import assistant_profile_service as service

    db = AsyncMock()

    class _Watching(service.Client):
        async def connect(self):
            db.commit.assert_awaited_once()

    monkeypatch.setattr(service, "Client", _Watching)
    asyncio.run(service.publish_assistant_kind0_for_user(db, caller.pubkey))
    assert sent_events


@pytest.mark.parametrize("lookup", [{}, RuntimeError("relay down")])
def test_a_caller_that_needs_the_owners_name_publishes_nothing_without_it(
    client, sent_events, monkeypatch, caller, lookup
):
    from app.services import assistant_profile_service as service

    async def fetch(pubkeys):
        if isinstance(lookup, Exception):
            raise lookup
        return lookup

    monkeypatch.setattr(service, "fetch_profiles", fetch)
    with pytest.raises(service.OwnerNameUnknown):
        asyncio.run(
            service.publish_assistant_kind0_for_user(
                AsyncMock(), caller.pubkey, needs_owner_name=True
            )
        )
    assert sent_events == []

    asyncio.run(service.publish_assistant_kind0_for_user(AsyncMock(), caller.pubkey))
    kind0 = json.loads(_of_kind(sent_events, 0)[0].content())
    assert kind0["name"] == f"{caller.pubkey[:6]}'s Brainstorm Assistant"
