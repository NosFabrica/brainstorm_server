"""Whether an account may tune its scores: choose its algorithm and edit its
weights. One Policy flag for both, off by default. The single seam.

Admins get no bypass: an admin account tunes by being on a Policy that
includes it, the same as anyone.
"""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.repos.brainstorm_nsec import get_scheduling_for_pubkey_on_db


async def may_tune(db: AsyncDBSession, pubkey: str) -> bool:
    policy = await get_scheduling_for_pubkey_on_db(db, pubkey)
    return bool(policy and policy.score_tuning_included)


SCORE_TUNING_NOT_INCLUDED = "SCORE_TUNING_NOT_INCLUDED"


async def require_may_tune(db: AsyncDBSession, pubkey: str) -> None:
    if not await may_tune(db, pubkey):
        raise HTTPException(
            status_code=403,
            detail={
                "code": SCORE_TUNING_NOT_INCLUDED,
                "message": "Score tuning isn't included in your plan.",
            },
        )
