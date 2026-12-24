import time

from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.loggr import loggr
from app.repos.brainstorm_nsec import (
    get_graperank_custom_params_by_pubkey_on_db,
    get_score_algorithm_by_pubkey_on_db,
)
from app.repos.graperank_preset_repo import (
    get_all_presets_on_db,
    get_preset_on_db,
    row_to_camel_dict,
    update_preset_on_db,
)
from app.schemas.graperank_schemas import (
    BuiltinPresetTemplate,
    GrapeRankPresetParams,
    GrapeRankPresetTemplate,
)
from app.schemas.request_response_schemas import (
    GrapeRankPresetItem,
    GrapeRankPresetsData,
)
from app.services.algorithm_descriptors import descriptor_for
from app.services.score_tuning import algorithms_offered, effective_algorithm, may_tune

logger = loggr.get_logger(__name__)

# The three built-in presets' rows, kept in-process for the cutoffs every score
# read needs (`cached_builtin_preset_params`). An admin's change drops them here
# at once; another replica sees it within this many seconds.
BUILTIN_PRESET_CACHE_SECONDS = 60.0
_builtin_cache: dict[GrapeRankPresetTemplate, tuple[float, GrapeRankPresetParams]] = {}


def forget_cached_builtin_presets() -> None:
    _builtin_cache.clear()


async def cached_builtin_preset_params(
    db: AsyncDBSession, preset: GrapeRankPresetTemplate
) -> GrapeRankPresetParams:
    """A built-in preset's params, read at most once a minute per process. Not
    for CUSTOM (a person's own row): `resolve_preset_params` reads that."""
    if preset == GrapeRankPresetTemplate.CUSTOM:
        raise ValueError("CUSTOM is a person's own preset, never cached")
    hit = _builtin_cache.get(preset)
    if hit is not None and hit[0] > time.monotonic():
        return hit[1]
    row = await get_preset_on_db(db, preset.value)
    if row is None:
        raise RuntimeError(
            f"graperank_preset row missing for {preset.value} — "
            "alembic seed migration likely not applied"
        )
    params = GrapeRankPresetParams(**row_to_camel_dict(row))
    _builtin_cache[preset] = (time.monotonic() + BUILTIN_PRESET_CACHE_SECONDS, params)
    return params


async def list_graperank_presets(
    db: AsyncDBSession, pubkey: str
) -> GrapeRankPresetsData:
    rows = await get_all_presets_on_db(db)
    by_id = {row.id: row for row in rows}

    presets: list[GrapeRankPresetItem] = []
    for template in BuiltinPresetTemplate:
        row = by_id.get(template.value)
        if row is None:
            raise RuntimeError(
                f"graperank_preset row missing for {template.value} — "
                "alembic seed migration likely not applied"
            )
        presets.append(
            GrapeRankPresetItem(
                id=GrapeRankPresetTemplate(template.value),
                params=GrapeRankPresetParams(**row_to_camel_dict(row)),
            )
        )

    custom_raw = await get_graperank_custom_params_by_pubkey_on_db(db, pubkey)
    custom = (
        GrapeRankPresetItem(
            id=GrapeRankPresetTemplate.CUSTOM,
            params=GrapeRankPresetParams(**custom_raw),
        )
        if custom_raw
        else None
    )
    algorithm = await effective_algorithm(
        db, pubkey, await get_score_algorithm_by_pubkey_on_db(db, pubkey)
    )
    default = next(p for p in presets if p.id == GrapeRankPresetTemplate.DEFAULT)
    return GrapeRankPresetsData(
        presets=presets,
        custom=custom,
        canTune=await may_tune(db, pubkey),
        algorithm=algorithm,
        algorithms=[
            {"name": d.name, "label": d.label, "explanation": d.explanation}
            for d in await algorithms_offered(db, pubkey)
        ],
        defaults=default.params.model_dump(),
        paramsSchema=descriptor_for(algorithm).params_model.model_json_schema(),
    )


async def resolve_preset_params(
    db: AsyncDBSession,
    preset: GrapeRankPresetTemplate,
    pubkey: str | None = None,
) -> tuple[GrapeRankPresetTemplate, GrapeRankPresetParams]:
    """Returns (effective_preset, params).

    `effective_preset` may differ from `preset` when CUSTOM is requested but no
    custom params are stored — caller should record the effective value for audit.
    """
    if preset == GrapeRankPresetTemplate.CUSTOM:
        if pubkey is None:
            raise ValueError("pubkey is required to resolve CUSTOM preset")
        # Custom weights count only while the account may tune; they stay stored.
        custom_params = (
            await get_graperank_custom_params_by_pubkey_on_db(db, pubkey)
            if await may_tune(db, pubkey)
            else None
        )
        if custom_params is not None:
            return preset, GrapeRankPresetParams(**custom_params)
        # Score tuning lost, or stale state (PUT /preset rejects CUSTOM without
        # stored params): DEFAULT for this request, no DB write.
        preset = GrapeRankPresetTemplate.DEFAULT

    row = await get_preset_on_db(db, preset.value)
    if row is None:
        raise RuntimeError(
            f"graperank_preset row missing for {preset.value} — "
            "alembic seed migration likely not applied"
        )
    return preset, GrapeRankPresetParams(**row_to_camel_dict(row))


async def update_preset_params(
    db: AsyncDBSession,
    preset: BuiltinPresetTemplate,
    params: GrapeRankPresetParams,
    changed_by: str | None,
) -> GrapeRankPresetParams:
    row = await update_preset_on_db(db, preset.value, params.model_dump(), changed_by)
    forget_cached_builtin_presets()
    return GrapeRankPresetParams(**row_to_camel_dict(row))


def normalize_preset(raw: str | None) -> GrapeRankPresetTemplate:
    if not raw:
        return GrapeRankPresetTemplate.DEFAULT
    try:
        return GrapeRankPresetTemplate(raw.upper())
    except ValueError:
        return GrapeRankPresetTemplate.DEFAULT
