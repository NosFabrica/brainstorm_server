"""Can a manual GrapeRank run for this Observer succeed? Only with a User id and follows."""

from app.cronjobs.scheduler import has_grapevine
from app.repos.user_id_repo import ids_for


async def follows_ready(pubkey: str) -> bool:
    if not await ids_for([pubkey], create=False):
        return False
    return await has_grapevine(pubkey)
