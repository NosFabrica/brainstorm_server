"""Reading and signing in to a TA relay that is a vespa-relay (env.example)."""

from collections.abc import AsyncIterator
from dataclasses import replace

from nostr_sdk import Filter

from app.core.config import settings
from app.message_queue_tasks.publish_process import ChildPublish, publish_in_child
from app.message_queue_tasks.relay_publisher import (
    PublishAuth,
    PublishConfig,
    PublishStats,
    publish_events,
)
from app.message_queue_tasks.ta_signing import SignedEvent, TaInput
from app.services.duty_menu_build import relay_key

READ_LENS = "include:spam"


def is_ta_relay(url: str) -> bool:
    """Whether `url` is the TA relay, by its write address or its public one."""
    ours = {
        relay_key(settings.nostr_upload_ta_events_relay),
        relay_key(settings.nostr_upload_ta_events_relay_public_url),
    }
    return bool(url) and relay_key(url) in ours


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
    if not settings.ta_relay_publish_key:
        return None
    return PublishAuth(
        settings.ta_relay_publish_key,
        settings.nostr_upload_ta_events_relay_public_url,
    )


async def publish_ta_events(
    events: AsyncIterator[SignedEvent], config: PublishConfig = PublishConfig()
) -> PublishStats:
    """`publish_events` to the TA relay, signed in when a key is set."""
    return await publish_events(
        settings.nostr_upload_ta_events_relay,
        events,
        replace(config, auth=get_ta_publish_sign_in()),
    )


async def publish_ta_events_in_child(
    inputs: list[TaInput], deletion_observees: list[str], nsec: str, connections: int
) -> ChildPublish:
    """`publish_in_child` to the TA relay, signed in when a key is set."""
    return await publish_in_child(
        settings.nostr_upload_ta_events_relay,
        inputs,
        deletion_observees,
        nsec,
        connections=connections,
        auth=get_ta_publish_sign_in(),
    )
