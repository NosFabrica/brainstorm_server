"""Which sign-in a TA publish makes: none unless a key is set, and then as the
relay knows itself, by its public URL."""

from app.core.config import settings
from app.services.ta_relay_lens import publish_auth


def test_no_key_no_sign_in(monkeypatch):
    monkeypatch.setattr(settings, "ta_relay_publish_nsec", "")

    assert publish_auth() is None


def test_a_key_signs_in_under_the_relays_public_url(monkeypatch):
    monkeypatch.setattr(settings, "ta_relay_publish_nsec", "11" * 32)
    monkeypatch.setattr(
        settings, "nostr_upload_ta_events_relay_public_url", "wss://scores.example"
    )
    monkeypatch.setattr(settings, "nostr_upload_ta_events_relay", "ws://relay:7777")

    auth = publish_auth()

    assert (auth.secret_key, auth.relay_url) == ("11" * 32, "wss://scores.example")
    assert "11" * 32 not in repr(auth)
    assert "11" * 32 not in repr(settings)
