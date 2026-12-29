"""How a TA relay that is a vespa-relay is read and signed in to.

That relay refuses a REQ, COUNT or NEG-OPEN naming no observer; `include:spam`
waives one and reads every card. strfry rejects a `search` field, so the lens is
added only when `TA_RELAY_READ_LENS` is on.
"""

from nostr_sdk import Filter

from app.core.config import settings
from app.message_queue_tasks.relay_publisher import PublishAuth

READ_LENS = "include:spam"


def lensed(flt: dict) -> dict:
    """`flt` as the TA relay must be asked it."""
    if not settings.ta_relay_read_lens:
        return flt
    return {**flt, "search": READ_LENS}


def lensed_filter(flt: Filter) -> Filter:
    """`lensed` for a nostr-sdk filter."""
    if not settings.ta_relay_read_lens:
        return flt
    return flt.search(READ_LENS)


def publish_auth() -> PublishAuth | None:
    """The sign-in for a TA publish connection, when `TA_RELAY_PUBLISH_NSEC` is set.
    The relay is told its public URL, the one it knows itself by."""
    if not settings.ta_relay_publish_nsec:
        return None
    return PublishAuth(
        settings.ta_relay_publish_nsec,
        settings.nostr_upload_ta_events_relay_public_url,
    )
