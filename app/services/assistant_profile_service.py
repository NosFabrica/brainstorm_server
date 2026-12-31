import asyncio
import json

from nostr_sdk import Client, EventBuilder, Keys, Kind, NostrSigner, Tag  # type: ignore
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.database import release_connection
from app.core.loggr import loggr
from app.core.search_relay import fetch_profiles
from app.repos.brainstorm_nsec import select_brainstorm_nsec_by_pubkey_on_db
from app.services.ta_relay_access import is_ta_relay
from app.utils.assistant_nip05 import compute_assistant_nip05
from app.utils.client_tag import client_tag

logger = loggr.get_logger(__name__)

ASSISTANT_ABOUT = (
    "I am the Brainstorm Assistant for my owner. My primary task is to publish "
    "kind 30382 Trusted Assertions so that my owner's personalized web of trust "
    "metrics are available to be utilized by any nostr client that supports NIP-85."
)

KIND_0_PUBLISH_RELAYS: list[str] = [
    "wss://relay.damus.io",
    "wss://relay.primal.net",
    "wss://nos.lol",
    # Not relay.nostr.band: unreachable when checked on 2026-11-12 (the TLS
    # handshake never completes, nor does nostr.band's own site), so it
    # only made every majority read of the Assistant's outbox wait for its timeout.
]

# Served as static files by Brainstorm-UI (client/public/). JPEG over the WebP
# twins because not every Nostr client renders WebP avatars.
ASSISTANT_PICTURE_PATH = "/assistant-default.jpg"
ASSISTANT_BANNER_PATH = "/assistant-banner.jpg"


def _assistant_image_url(path: str) -> str | None:
    # No frontend_url → no absolute URL to hand out; omit rather than publish a
    # relative path no client can resolve.
    base = (settings.frontend_url or "").rstrip("/")
    return f"{base}{path}" if base else None


def assistant_relay_list() -> list[str]:
    """The Assistant's NIP-65 relays: the scores (TA) relay first — where its
    kind-30382s live — then the relays carrying its kind 0. Without the TA relay
    when `assistant_outbox_on_ta_relay` is off."""
    relays: list[str] = []
    listed = settings.assistant_outbox_on_ta_relay
    for relay in [
        _ta_relay_if_listed(),
        settings.trusted_list_relay,
        *KIND_0_PUBLISH_RELAYS,
    ]:
        # The TA relay under its other setting is still the TA relay.
        if relay and relay not in relays and (listed or not is_ta_relay(relay)):
            relays.append(relay)
    return relays


def _ta_relay_if_listed() -> str:
    if not settings.assistant_outbox_on_ta_relay:
        return ""
    return settings.nostr_upload_ta_events_relay_public_url


def assistant_nip05_relays() -> list[str]:
    """What NIP-05 recommends for an Assistant: the TA relay while it is one of
    its relays (none when that has no public URL), else its relay list."""
    if not settings.assistant_outbox_on_ta_relay:
        return assistant_relay_list()
    ta_relay = settings.nostr_upload_ta_events_relay_public_url
    return [ta_relay] if ta_relay else []


def _relay_list_builder() -> EventBuilder:
    return EventBuilder(kind=Kind(10002), content="").tags(
        [Tag.parse(["r", relay]) for relay in assistant_relay_list()] + [client_tag()]
    )


async def _fetch_owner_name(user_pubkey: str) -> str:
    latest = (await fetch_profiles([user_pubkey])).get(user_pubkey)
    if latest is None:
        return ""
    try:
        metadata = json.loads(latest.get("content") or "")
    except (json.JSONDecodeError, ValueError):
        return ""
    if not isinstance(metadata, dict):
        return ""

    return metadata.get("name") or metadata.get("display_name") or ""


class OwnerNameUnknown(Exception):
    """The search relay has no name for the owner (yet)."""


async def _owner_name_or_none(user_pubkey: str) -> str | None:
    try:
        return await _fetch_owner_name(user_pubkey) or None
    except Exception as e:
        logger.warning(f"owner kind-0 lookup failed for {user_pubkey}: {e}")
        return None


async def _publish_relay_list(client: Client, assistant_pubkey: str) -> None:
    """NIP-65 relay list so outbox-model clients find the Assistant's TAs on the
    scores relay. Best-effort: the kind 10040 relay hint still points clients at
    the TAs without it."""
    try:
        event = await client.sign_event_builder(_relay_list_builder())
        output = await client.send_event(event)
        if not output.success:
            logger.warning(
                f"assistant kind-10002 publish failed for {assistant_pubkey}: "
                f"{output.failed}"
            )
    except Exception as e:
        logger.warning(
            f"assistant kind-10002 publish failed for {assistant_pubkey}: {e}"
        )


async def republish_assistant_relay_list(nsec: str) -> bool:
    """The Assistant's kind 10002 alone, as `assistant_relay_list` gives it now, to
    the relays its kind 0 is on. For after the list's settings change: nothing else
    resends it for an Assistant that already has a profile."""
    keys = Keys.parse(secret_key=nsec)
    client = Client(signer=NostrSigner.keys(keys=keys))
    for relay in KIND_0_PUBLISH_RELAYS:
        await client.add_relay(relay)
    await client.connect()
    try:
        event = await client.sign_event_builder(_relay_list_builder())
        output = await client.send_event(event)
        return bool(output.success)
    finally:
        await client.disconnect()


async def publish_assistant_kind0_for_user(
    db: AsyncDBSession, user_pubkey: str, *, needs_owner_name: bool = False
) -> tuple[str, str]:
    """Without the owner's name the Assistant is named by their pubkey's prefix: a
    relay hiccup on the lookup must not abort the whole kind-0, and a later manual
    publish (POST /user/assistantProfile) can improve the name. With
    `needs_owner_name` it raises `OwnerNameUnknown` instead, publishing nothing."""
    nsec_row = await select_brainstorm_nsec_by_pubkey_on_db(db, user_pubkey)
    # The relays can take many seconds.
    await release_connection(db)

    keys = Keys.parse(secret_key=nsec_row.nsec)
    assistant_pubkey = keys.public_key().to_hex()
    client = Client(signer=NostrSigner.keys(keys=keys))

    added = 0
    for relay in KIND_0_PUBLISH_RELAYS:
        try:
            await client.add_relay(relay)
            added += 1
        except Exception as e:
            logger.error(f"Failed to add relay {relay}: {e}")

    if added == 0:
        raise Exception("Failed to add any kind 0 publish relay")

    owner_name, _ = await asyncio.gather(
        _owner_name_or_none(user_pubkey), client.connect()
    )

    try:
        if owner_name is None and needs_owner_name:
            raise OwnerNameUnknown(user_pubkey)
        content = json.dumps(
            _kind0_metadata(owner_name or user_pubkey[:6], assistant_pubkey)
        )
        builder = EventBuilder(kind=Kind(0), content=content).tags([client_tag()])
        event = await client.sign_event_builder(builder)
        output, _ = await asyncio.gather(
            client.send_event(event), _publish_relay_list(client, assistant_pubkey)
        )
        if not output.success:
            raise Exception(
                f"Failed to publish kind 0 event to any relay: {output.failed}"
            )
    finally:
        await client.disconnect()

    return event.id().to_hex(), assistant_pubkey


def _kind0_metadata(owner_name: str, assistant_pubkey: str) -> dict[str, str]:
    assistant_name = f"{owner_name}'s Brainstorm Assistant"
    metadata = {
        "name": assistant_name,
        "display_name": assistant_name,
        "website": settings.frontend_url,
        "about": ASSISTANT_ABOUT,
    }

    # Omitted when there's no domain — an empty claim renders as a failed badge.
    nip05 = compute_assistant_nip05(assistant_pubkey)
    if nip05:
        metadata["nip05"] = nip05

    for field, path in (
        ("picture", ASSISTANT_PICTURE_PATH),
        ("banner", ASSISTANT_BANNER_PATH),
    ):
        url = _assistant_image_url(path)
        if url:
            metadata[field] = url
    return metadata
