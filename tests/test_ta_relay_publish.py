"""Which sign-in a TA publish makes: none unless a key is set, and then as the
relay knows itself, by its public URL."""

from app.core.config import settings
from app.services.ta_relay_access import get_ta_publish_sign_in


def test_no_key_no_sign_in(monkeypatch):
    monkeypatch.setattr(settings, "ta_relay_publish_key", "")

    assert get_ta_publish_sign_in() is None


def test_a_key_signs_in_under_the_relays_public_url(monkeypatch):
    monkeypatch.setattr(settings, "ta_relay_publish_key", "11" * 32)
    monkeypatch.setattr(
        settings, "nostr_upload_ta_events_relay_public_url", "wss://scores.example"
    )
    monkeypatch.setattr(settings, "nostr_upload_ta_events_relay", "ws://relay:7777")

    auth = get_ta_publish_sign_in()

    assert (auth.secret_key, auth.relay_url) == ("11" * 32, "wss://scores.example")
    assert "11" * 32 not in repr(auth)
    assert "11" * 32 not in repr(settings)


def test_every_ta_publish_carries_the_sign_in(monkeypatch):
    import asyncio

    from app.message_queue_tasks.relay_publisher import PublishConfig
    from app.services import ta_relay_access

    monkeypatch.setattr(settings, "ta_relay_publish_key", "11" * 32)
    monkeypatch.setattr(
        settings, "nostr_upload_ta_events_relay_public_url", "wss://scores.example"
    )
    monkeypatch.setattr(settings, "nostr_upload_ta_events_relay", "ws://relay:7777")
    seen = {}

    async def publish_events(url, events, config):
        seen["events"] = (url, config.auth.relay_url, config.connect_patience_s)

    async def publish_in_child(url, inputs, deletes, nsec, connections, auth):
        seen["child"] = (url, auth.relay_url, connections)

    monkeypatch.setattr(ta_relay_access, "publish_events", publish_events)
    monkeypatch.setattr(ta_relay_access, "publish_in_child", publish_in_child)

    asyncio.run(
        ta_relay_access.publish_ta_events(None, PublishConfig(connect_patience_s=7))
    )
    asyncio.run(ta_relay_access.publish_ta_events_in_child([], [], "nsec", 2))

    assert seen["events"] == ("ws://relay:7777", "wss://scores.example", 7)
    assert seen["child"] == ("ws://relay:7777", "wss://scores.example", 2)
