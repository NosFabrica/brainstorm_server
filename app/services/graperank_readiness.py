"""Can a manual GrapeRank run for this Observer succeed? Only with a User id and follows."""

from fastapi import HTTPException, status

from app.core.config import settings
from app.core.loggr import loggr
from app.cronjobs.scheduler import has_grapevine
from app.repos.user_id_repo import ids_for

logger = loggr.get_logger(__name__)

FOLLOWS_NOT_READY = "FOLLOWS_NOT_READY"


async def check_follows_ready(pubkey: str) -> bool:
    # Fails open: a run that then fails NO_ELIGIBLE_USERS counts toward nothing.
    try:
        if settings.user_ids_enabled and not await ids_for([pubkey], create=False):
            return False
        return await has_grapevine(pubkey)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"readiness check failed for {pubkey}, treating as ready: {e!r}")
        return True


async def ensure_follows_ready(pubkey: str) -> None:
    if not await check_follows_ready(pubkey):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": FOLLOWS_NOT_READY,
                "message": "Your follows haven't arrived yet. Try again shortly.",
            },
        )
