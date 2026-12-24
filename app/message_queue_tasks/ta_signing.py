"""Pure Trusted-Assertion and deletion signing (nostr-sdk only, no settings/db).

Events are signed locally from the Observer's `Keys` and returned as signed
JSON, ready to send as-is: no relay client, and no nostr-sdk `Event` objects.
"""

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator
from typing import NamedTuple

import orjson
from nostr_sdk import EventBuilder, Keys, Kind, Tag  # type: ignore

from app.utils.client_tag import CLIENT_TAG

# Trusted Assertions are kind-30382 parameterized-replaceable events, keyed by
# the Observee in the `d` tag.
TA_KIND = 30382
# Coordinates per kind-5 deletion event. strfry's maxEventSize is generous, but
# bounding the tag count keeps each deletion event well under any relay limit.
DELETION_COORDS_PER_EVENT = 200
# The algorithm's "no path from the Observer" hops value. Keyed on here rather
# than on the current hop limit (8) so raising that limit needs no edit.
UNREACHABLE_HOPS = 999
# The metric tags `ta_tags` writes, in its order; `hops` only for a reachable
# Observee. Everything that names a TA's metrics reads this one list: `/setup`'s
# `30382:<metric>` rows, the Duty Menu's offer and the Treasure Map's supported
# Scores.
TA_METRIC_TAGS: tuple[str, ...] = ("rank", "followers", "reporters", "muters", "hops")
DELETION_KIND = 5
# TAs signed between event-loop yields (~1.6ms of signing per chunk).
SIGN_CHUNK = 50
DELETION_CONTENT = "dropped below cutoff"


class TaInput(NamedTuple):
    """The per-event publish inputs."""

    observee: str  # the `d` tag
    rank: int
    followers: int
    reporters: int
    muters: int
    hops: int


def zero_ta_input(observee: str) -> TaInput:
    """A rank-0 TA: every count 0 and no `hops` (no asserted distance). What a
    compromised account is asserted at, and what the zero-score events carry."""
    return TaInput(observee, 0, 0, 0, 0, UNREACHABLE_HOPS)


def ta_tags(ta_input: TaInput) -> list[list[str]]:
    """The single source of truth for a TA's tags, shared by every signing path
    so all of them produce content-equivalent events.

    `hops` is omitted at the unreachable sentinel so a consuming client never has
    to special-case it — an absent tag means "no path", full stop."""
    tags = [
        ["d", ta_input.observee],
        ["rank", str(ta_input.rank)],
        ["followers", str(ta_input.followers)],
        ["reporters", str(ta_input.reporters)],
        ["muters", str(ta_input.muters)],
        [*CLIENT_TAG],  # a copy: callers own the returned lists
    ]
    if ta_input.hops < UNREACHABLE_HOPS:
        tags.append(["hops", str(ta_input.hops)])
    return tags


def build_ta_event_builder(ta_input: TaInput) -> EventBuilder:
    """A TA as an nostr-sdk builder, for the few paths that sign through a relay
    client. Bulk signing uses `sign_ta_json`, which is ~4x faster."""
    tags = [Tag.parse(t) for t in ta_tags(ta_input)]
    return EventBuilder(kind=Kind(TA_KIND), content="").tags(tags)


def _compact_json(value: object) -> bytes:
    # NIP-01 serialization: no whitespace, UTF-8 as-is, and orjson's escapes
    # (\n \" \\ \r \t \b \f, other control chars as \u00XX) are the ones it
    # specifies. Byte for byte what json.dumps gives (tests/test_ta_signing.py).
    return orjson.dumps(value)


class SignedEvent(NamedTuple):
    id: str
    json: str


def sign_event_json(
    kind: int,
    tags: list[list[str]],
    content: str,
    keys: Keys,
    pubkey_hex: str,
    created_at: int | None = None,
) -> SignedEvent:
    """Hash and serialize in Python, calling nostr-sdk once for the Schnorr
    signature: an `EventBuilder` costs a Python→Rust crossing per tag.
    `created_at` defaults to now."""
    if created_at is None:
        created_at = int(time.time())
    event_id = hashlib.sha256(
        _compact_json([0, pubkey_hex, created_at, kind, tags, content])
    ).hexdigest()
    signed = _compact_json(
        {
            "id": event_id,
            "pubkey": pubkey_hex,
            "created_at": created_at,
            "kind": kind,
            "tags": tags,
            "content": content,
            "sig": keys.sign_schnorr(bytes.fromhex(event_id)),
        }
    )
    return SignedEvent(event_id, signed.decode())


def sign_ta_json(
    ta_input: TaInput, keys: Keys, pubkey_hex: str, created_at: int | None = None
) -> SignedEvent:
    return sign_event_json(TA_KIND, ta_tags(ta_input), "", keys, pubkey_hex, created_at)


def atag_deletion_tags(
    observees: list[str],
    signing_pubkey: str,
    chunk_size: int = DELETION_COORDS_PER_EVENT,
) -> list[list[list[str]]]:
    """Tags for kind-5 deletions that remove each Observee's TA by `a`-tag
    coordinate `30382:<signing_pubkey>:<observee>` — no relay fetch for event ids.

    `signing_pubkey` MUST be the pubkey the deletion is signed with: strfry only
    honours an `a`-tag delete when the coordinate's pubkey equals the deletion
    event's author. One tag list per `chunk_size` coordinates."""
    return [
        [
            *(
                ["a", f"{TA_KIND}:{signing_pubkey}:{observee}"]
                for observee in observees[i : i + chunk_size]
            ),
            [*CLIENT_TAG],
        ]
        for i in range(0, len(observees), chunk_size)
    ]


def sign_deletion_json(
    tags: list[list[str]], keys: Keys, pubkey_hex: str
) -> SignedEvent:
    return sign_event_json(DELETION_KIND, tags, DELETION_CONTENT, keys, pubkey_hex)


async def sign_publish_events(
    inputs: list[TaInput],
    deletion_observees: list[str],
    keys: Keys,
    sign_timing: dict[str, float],
) -> AsyncIterator[SignedEvent]:
    """The run's TAs, then its kind-5 deletions, signed lazily in chunks so only
    the events the publisher hasn't confirmed yet are ever held in memory."""
    pubkey_hex = keys.public_key().to_hex()
    sign_timing.setdefault("sign_cpu", 0.0)
    for start in range(0, len(inputs), SIGN_CHUNK):
        t = time.perf_counter()
        batch = [
            sign_ta_json(i, keys, pubkey_hex)
            for i in inputs[start : start + SIGN_CHUNK]
        ]
        sign_timing["sign_cpu"] += time.perf_counter() - t
        for event in batch:
            yield event
        await asyncio.sleep(0)
    for start in range(0, len(deletion_observees), DELETION_COORDS_PER_EVENT):
        coordinates = deletion_observees[start : start + DELETION_COORDS_PER_EVENT]
        for tags in atag_deletion_tags(coordinates, pubkey_hex):
            yield sign_deletion_json(tags, keys, pubkey_hex)
        await asyncio.sleep(0)


def build_atag_deletion_builders(
    observees: list[str],
    signing_pubkey: str,
    chunk_size: int = DELETION_COORDS_PER_EVENT,
) -> list[EventBuilder]:
    """`atag_deletion_tags` as nostr-sdk builders, for callers that sign through a
    relay client."""
    return [
        EventBuilder(kind=Kind(DELETION_KIND), content=DELETION_CONTENT).tags(
            [Tag.parse(t) for t in tags]
        )
        for tags in atag_deletion_tags(observees, signing_pubkey, chunk_size)
    ]
