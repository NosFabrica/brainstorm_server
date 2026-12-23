"""Whether an account may tune its scores: choose its algorithm and edit its
weights. One Policy flag for both, off by default. The single seam.

Admins get no bypass: an admin account tunes by being on a Policy that
includes it, the same as anyone.
"""

from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.repos.brainstorm_nsec import get_scheduling_for_pubkey_on_db


async def may_tune(db: AsyncDBSession, pubkey: str) -> bool:
    policy = await get_scheduling_for_pubkey_on_db(db, pubkey)
    return bool(policy and policy.score_tuning_included)
