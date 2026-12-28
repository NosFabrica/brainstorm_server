"""The marked compromised keys, and every key held at 0 (those and the blocked
ones), cached in-process for the strfry ingest, which checks every relationship
event's author against them. Its own module so the ingest needn't import
`compromised_service` (which imports the ingest's sets).
"""

import time
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import db_session
from app.core.loggr import loggr
from app.repos.blocked_pubkey_repo import select_held_pubkeys_on_db
from app.repos.compromised_pubkey_repo import select_compromised_pubkeys_on_db

logger = loggr.get_logger(__name__)

# How stale another replica's view may be after a key is marked; the marking
# process forgets its own cache at once, and the zeroing cuts the key's edges
# again, so an event that slipped through the window is undone.
CACHE_SECONDS = 30.0


class _CachedKeys:
    def __init__(
        self, name: str, read: Callable[[AsyncDBSession], Awaitable[set[str]]]
    ):
        self._name = name
        self._read = read
        self._until = 0.0
        self._keys: frozenset[str] = frozenset()

    async def get(self) -> frozenset[str]:
        """A failed read keeps the last known set: ingest must not stop because
        Postgres blinked."""
        now = time.monotonic()
        if now < self._until:
            return self._keys
        try:
            async with db_session() as db:
                self._keys = frozenset(await self._read(db))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"{self._name}: read failed, keeping the last set: {e!r}")
        self._until = now + CACHE_SECONDS
        return self._keys

    def forget(self) -> None:
        self._until = 0.0


_compromised = _CachedKeys(
    "compromised authors", lambda db: select_compromised_pubkeys_on_db(db)
)
_held = _CachedKeys("held authors", lambda db: select_held_pubkeys_on_db(db))


async def compromised_authors() -> frozenset[str]:
    """The marked compromised keys: public, so an answer may say so."""
    return await _compromised.get()


async def held_authors() -> frozenset[str]:
    """Every key held at 0, compromised or blocked. An answer must not call one
    of these compromised, nor say it is blocked."""
    return await _held.get()


def forget_compromised_authors() -> None:
    """Re-read on the next event (after a key is marked or unmarked here)."""
    _compromised.forget()
    _held.forget()
