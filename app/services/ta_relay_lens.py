"""Reading and signing in to a TA relay that is a vespa-relay (env.example)."""

from nostr_sdk import Filter

from app.core.config import settings
from app.message_queue_tasks.relay_publisher import PublishAuth

READ_LENS = "include:spam"


def add_ta_read_lens(flt: dict) -> dict:
    """`flt` as the TA relay must be asked it."""
    if not settings.ta_relay_read_lens:
        return flt
    return {**flt, "search": READ_LENS}


def add_ta_read_lens_to_filter(flt: Filter) -> Filter:
    """`lensed` for a nostr-sdk filter."""
    if not settings.ta_relay_read_lens:
        return flt
    return flt.search(READ_LENS)


def get_ta_publish_sign_in() -> PublishAuth | None:
    """The sign-in for a TA publish connection, under the relay's public URL; None when no key is set."""
    if not settings.ta_relay_publish_nsec:
        return None
    return PublishAuth(
        settings.ta_relay_publish_nsec,
        settings.nostr_upload_ta_events_relay_public_url,
    )
