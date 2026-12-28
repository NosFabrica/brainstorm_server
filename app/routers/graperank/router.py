from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.database import get_db
from app.repos.brainstorm_nsec import (
    clear_graperank_custom_params_by_pubkey_on_db,
    get_graperank_custom_params_by_pubkey_on_db,
    get_graperank_preset_by_pubkey_on_db,
    get_score_algorithm_by_pubkey_on_db,
    set_graperank_custom_params_by_pubkey_on_db,
    set_graperank_preset_by_pubkey_on_db,
)
from app.schemas.graperank_schemas import GrapeRankPresetTemplate
from app.schemas.request_body_schemas import SetGrapeRankPresetBody
from app.schemas.request_response_schemas import (
    GrapeRankPreset,
    GrapeRankPresetResponse,
    GrapeRankPresetsResponse,
)
from app.services.algorithm_descriptors import descriptor_for
from app.services.graperank_preset_service import (
    list_graperank_presets,
    normalize_preset,
)
from app.services.score_tuning import may_tune, require_may_tune
from app.utils.auth.auth_models import JWTData

router = APIRouter()


@router.get(
    path="/preset",
    tags=[],
    dependencies=[],
    summary="Get the current user's GrapeRank preset",
)
async def get_graperank_preset_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GrapeRankPresetResponse:
    jwt_data: JWTData = request.state.jwt_data
    stored = await get_graperank_preset_by_pubkey_on_db(db, jwt_data.nostr_pubkey)
    preset = normalize_preset(stored)
    # What the account's runs and reads use: Custom only while it may tune.
    if preset == GrapeRankPresetTemplate.CUSTOM and not await may_tune(
        db, jwt_data.nostr_pubkey
    ):
        preset = GrapeRankPresetTemplate.DEFAULT
    return GrapeRankPresetResponse(data=GrapeRankPreset(preset=preset))


@router.put(
    path="/preset",
    tags=[],
    dependencies=[],
    summary="Set the current user's GrapeRank preset",
)
async def set_graperank_preset_endpoint(
    body: SetGrapeRankPresetBody,
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GrapeRankPresetResponse:
    jwt_data: JWTData = request.state.jwt_data

    if body.preset == GrapeRankPresetTemplate.CUSTOM:
        await require_may_tune(db, jwt_data.nostr_pubkey)
        stored = await get_graperank_custom_params_by_pubkey_on_db(
            db, jwt_data.nostr_pubkey
        )
        if stored is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No custom params stored — "
                "call PUT /user/graperank/preset/custom with values first",
            )

    await set_graperank_preset_by_pubkey_on_db(
        db, jwt_data.nostr_pubkey, body.preset.value
    )
    return GrapeRankPresetResponse(data=GrapeRankPreset(preset=body.preset))


@router.put(
    path="/preset/custom",
    tags=[],
    dependencies=[],
    summary="Set the current user's CUSTOM weights (needs score tuning)",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def set_custom_graperank_preset_endpoint(
    request: Request,
    body: dict[str, Any] = Body(...),
    db: AsyncDBSession = Depends(dependency=get_db),
) -> None:
    jwt_data: JWTData = request.state.jwt_data
    pubkey = jwt_data.nostr_pubkey
    await require_may_tune(db, pubkey)
    # The weights are the account's algorithm's: its params model decides.
    algorithm = await get_score_algorithm_by_pubkey_on_db(db, pubkey)
    try:
        params = descriptor_for(algorithm).parse_params(body)
    except ValidationError as error:
        raise RequestValidationError(
            [{**e, "loc": ("body", *e["loc"])} for e in error.errors()]
        ) from error
    await set_graperank_custom_params_by_pubkey_on_db(db, pubkey, params.model_dump())


@router.delete(
    path="/preset/custom",
    tags=[],
    dependencies=[],
    summary="Remove the current user's CUSTOM weights (needs score tuning)",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_custom_graperank_preset_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> None:
    jwt_data: JWTData = request.state.jwt_data
    pubkey = jwt_data.nostr_pubkey
    await require_may_tune(db, pubkey)
    await clear_graperank_custom_params_by_pubkey_on_db(db, pubkey)
    stored = await get_graperank_preset_by_pubkey_on_db(db, pubkey)
    if normalize_preset(stored) == GrapeRankPresetTemplate.CUSTOM:
        await set_graperank_preset_by_pubkey_on_db(
            db, pubkey, GrapeRankPresetTemplate.DEFAULT.value
        )


@router.get(
    path="/presets",
    tags=[],
    dependencies=[],
    summary="List all GrapeRank presets with their parameter values",
)
async def get_graperank_presets_endpoint(
    request: Request,
    db: AsyncDBSession = Depends(dependency=get_db),
) -> GrapeRankPresetsResponse:
    jwt_data: JWTData = request.state.jwt_data
    return GrapeRankPresetsResponse(
        data=await list_graperank_presets(db, jwt_data.nostr_pubkey)
    )
