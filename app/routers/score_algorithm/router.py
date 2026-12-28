from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import get_db
from app.repos.brainstorm_nsec import (
    clear_graperank_custom_params_by_pubkey_on_db,
    get_score_algorithm_by_pubkey_on_db,
    set_graperank_preset_by_pubkey_on_db,
    set_score_algorithm_by_pubkey_on_db,
)
from app.schemas.error_codes import ErrorCode
from app.schemas.graperank_schemas import GrapeRankPresetTemplate
from app.schemas.request_response_schemas import SuccessfulResponseDataSchema
from app.services.algorithm_descriptors import UnknownScoreAlgorithm, descriptor_for
from app.services.score_tuning import (
    ALGORITHM_NOT_OFFERED,
    is_offered,
    require_may_tune,
)
from app.utils.auth.auth_models import JWTData

router = APIRouter()


class SetScoreAlgorithmBody(BaseModel):
    algorithm: str


class ScoreAlgorithm(BaseModel):
    algorithm: str


class ScoreAlgorithmResponse(SuccessfulResponseDataSchema):
    data: ScoreAlgorithm


@router.put(
    path="",
    summary="Choose the current user's score algorithm (needs score tuning)",
)
async def set_score_algorithm_endpoint(
    body: SetScoreAlgorithmBody,
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> ScoreAlgorithmResponse:
    jwt_data: JWTData = request.state.jwt_data
    pubkey = jwt_data.nostr_pubkey
    await require_may_tune(db, pubkey)
    try:
        chosen = descriptor_for(body.algorithm)
    except UnknownScoreAlgorithm as error:
        raise HTTPException(
            status_code=404,
            detail={"code": ErrorCode.UNKNOWN_ALGORITHM.value, "message": str(error)},
        ) from error
    if not is_offered(chosen, pubkey):
        raise HTTPException(
            status_code=403,
            detail={
                "code": ALGORITHM_NOT_OFFERED,
                "message": f"{chosen.label} isn't available to this account.",
            },
        )

    current = await get_score_algorithm_by_pubkey_on_db(db, pubkey)
    try:
        same_params = descriptor_for(current).params_model is chosen.params_model
    except UnknownScoreAlgorithm:
        same_params = False
    if not same_params:
        # The saved preset and weights were the other algorithm's.
        await set_graperank_preset_by_pubkey_on_db(
            db, pubkey, GrapeRankPresetTemplate.DEFAULT.value
        )
        await clear_graperank_custom_params_by_pubkey_on_db(db, pubkey)
    await set_score_algorithm_by_pubkey_on_db(db, pubkey, chosen.name)
    return ScoreAlgorithmResponse(data=ScoreAlgorithm(algorithm=chosen.name))
