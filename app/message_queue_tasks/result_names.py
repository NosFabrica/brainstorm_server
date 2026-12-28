"""The worker names users by User id: the Observer's pubkey once, `scorecardsById`
keyed by the Observee's id, and id lists. The consumers work in pubkeys, so a
message is turned into the pubkey form as it is read. Each queue's message holds
only the users its consumer acts on, so only those are looked up.
"""

import asyncio
from typing import Any

from app.repos.user_id_repo import pubkeys_for

LOOKUP_BATCH = 50_000

_ID_LISTS = {
    "changedScoreIds": "changedScorePubkeys",
}


async def name_by_pubkey(raw: dict[str, Any]) -> None:
    """Rewrite an id-named message in place; one that names no users is left alone.
    An id without a pubkey fails the run rather than dropping a score."""
    by_id = raw.pop("scorecardsById", None)
    if by_id is None:
        # No cards (`run:scorecards` holds columns, written by id as they are).
        return
    # In a thread: on a full run each half is 100-200ms, and pure Python lets the
    # event loop in between bytecodes. Nothing else holds `raw` meanwhile.
    ordered = await asyncio.to_thread(_named_ids, raw, by_id)
    pubkeys: dict[int, str] = {}
    for start in range(0, len(ordered), LOOKUP_BATCH):
        pubkeys.update(await pubkeys_for(ordered[start : start + LOOKUP_BATCH]))
    if len(pubkeys) != len(ordered):
        unknown = [user_id for user_id in ordered if user_id not in pubkeys]
        raise RuntimeError(
            f"{len(unknown)} user ids in the result have no pubkey: {unknown[:5]}"
        )

    await asyncio.to_thread(_rename, raw, by_id, pubkeys)


def _named_ids(raw: dict[str, Any], by_id: dict[str, dict]) -> list[int]:
    wanted = {int(user_id) for user_id in by_id}
    for id_field in _ID_LISTS:
        wanted.update(raw.get(id_field) or ())
    return sorted(wanted)


def _rename(
    raw: dict[str, Any], by_id: dict[str, dict], pubkeys: dict[int, str]
) -> None:
    observer = raw["observer"]
    scorecards = {}
    for user_id, card in by_id.items():
        observee = pubkeys[int(user_id)]
        card["observer"] = observer
        card["observee"] = observee
        scorecards[observee] = card
    raw["scorecards"] = scorecards
    for id_field, pubkey_field in _ID_LISTS.items():
        if id_field in raw:
            raw[pubkey_field] = [pubkeys[i] for i in raw.pop(id_field)]
