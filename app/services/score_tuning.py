"""Whether an account may tune its scores: choose its algorithm and edit its
weights. One Policy flag for both, off by default. The single seam.

Admins get no bypass: an admin account tunes by being on a Policy that
includes it, the same as anyone.
"""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.admin_whitelist import get_whitelisted_pubkeys
from app.core.config import settings
from app.core.loggr import loggr
from app.core.score_algorithms import DEFAULT_SCORE_ALGORITHM
from app.repos.brainstorm_nsec import get_scheduling_for_pubkey_on_db
from app.services.algorithm_descriptors import (
    AlgorithmDescriptor,
    UnknownScoreAlgorithm,
    all_descriptors,
    descriptor_for,
)

logger = loggr.get_logger(__name__)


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


ALGORITHM_NOT_OFFERED = "ALGORITHM_NOT_OFFERED"


def is_offered(algorithm: AlgorithmDescriptor, pubkey: str) -> bool:
    """Whether an account that may tune can pick [algorithm]: some are for admin
    accounts only. Being an admin is not enough without score tuning."""
    return not algorithm.admins_only or pubkey in get_whitelisted_pubkeys()


async def algorithms_offered(
    db: AsyncDBSession, pubkey: str
) -> list[AlgorithmDescriptor]:
    """The algorithms the account may pick; none without score tuning."""
    if not await may_tune(db, pubkey):
        return []
    return [d for d in all_descriptors() if is_offered(d, pubkey)]


async def effective_algorithm(db: AsyncDBSession, pubkey: str, stored: str) -> str:
    """The algorithm the account is on now: its stored choice while it may
    still make that choice, `graperank` otherwise. The stored choice is never
    rewritten, so it applies again once the account may pick it."""
    if stored == DEFAULT_SCORE_ALGORITHM:
        return stored
    try:
        chosen = descriptor_for(stored)
    except UnknownScoreAlgorithm:
        logger.warning(
            "%s is on undeclared algorithm %s; using default", pubkey, stored
        )
        return DEFAULT_SCORE_ALGORITHM
    if not is_offered(chosen, pubkey) or not await may_tune(db, pubkey):
        return DEFAULT_SCORE_ALGORITHM
    return stored


async def run_algorithm(db: AsyncDBSession, pubkey: str, stored: str) -> str:
    """The algorithm the account's runs are scored with. `graperank` is the
    standard scoring, whichever algorithm this deployment uses for it."""
    current = await effective_algorithm(db, pubkey, stored)
    if current == DEFAULT_SCORE_ALGORITHM:
        return settings.standard_score_algorithm
    return current
