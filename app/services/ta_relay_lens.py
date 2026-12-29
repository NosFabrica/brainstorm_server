"""The read lens for a TA relay that is a vespa-relay.

That relay refuses a REQ, COUNT or NEG-OPEN naming no observer; `include:spam`
waives one and reads every card. strfry rejects a `search` field, so the lens is
added only when `TA_RELAY_READ_LENS` is on.
"""

from nostr_sdk import Filter

from app.core.config import settings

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
