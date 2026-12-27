from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import BrainstormRequest, BrainstormRequestStatus, TriggerSource
from app.message_queue_tasks.upload_nostr_events import start_assistant_kind0
from app.message_queue_tasks.write_scorecards import full_scores_wanted
from app.repos.blocked_pubkey_repo import select_blocked_on_db
from app.repos.brainstorm_nsec import (
    get_graperank_preset_by_pubkey_on_db,
    get_or_create_brainstorm_observer_nsec_by_pubkey_on_db,
    get_score_algorithm_by_pubkey_on_db,
    update_last_time_triggered_graperank_on_db,
)
from app.repos.brainstorm_request_repo import (
    count_brainstorm_requests_with_priority_over_one_on_db,
    create_brainstorm_request_on_db,
    delete_brainstorm_request_by_id_on_db,
    select_brainstorm_request_by_id_on_db,
    update_brainstorm_request_status_by_id_on_db,
)
from app.repos.compromised_pubkey_repo import select_compromised_on_db
from app.schemas.schemas import BrainstormRequestInstance, GrapeRankError
from app.services.designation_service import fetch_designated_pubkeys
from app.services.graperank_preset_service import (
    normalize_preset,
    resolve_preset_params,
)
from app.services.scheduler_lanes import enqueue_calc_request
from app.services.score_tuning import effective_algorithm


def brainstorm_request_db_obj_to_schema_converter(
    brainstorm_request_db_obj: BrainstormRequest,
    how_many_others_with_priority: int = 0,
    is_admin: bool = False,
) -> BrainstormRequestInstance:
    raw_error = brainstorm_request_db_obj.error
    if raw_error is None:
        error = None
    else:
        error = GrapeRankError.model_validate(raw_error)
        if not is_admin:
            # message may contain stack-trace-ish detail
            error = error.model_copy(update={"message": None})

    brainstorm_request_obj = BrainstormRequestInstance(
        private_id=brainstorm_request_db_obj.private_id,
        status=brainstorm_request_db_obj.status,
        password=brainstorm_request_db_obj.password,
        created_at=brainstorm_request_db_obj.created_at,
        updated_at=brainstorm_request_db_obj.updated_at,
        algorithm=brainstorm_request_db_obj.algorithm,
        algorithm_revision=brainstorm_request_db_obj.algorithm_revision,
        parameters=brainstorm_request_db_obj.parameters,
        how_many_others_with_priority=how_many_others_with_priority,
        internal_publication_status=(
            brainstorm_request_db_obj.status_internal_brainstorm_publication
        ),
        ta_status=brainstorm_request_db_obj.status_ta_publication,
        pubkey=brainstorm_request_db_obj.pubkey,
        trigger_source=brainstorm_request_db_obj.trigger_source,
        count_values=brainstorm_request_db_obj.count_values,
        graperank_preset_used=brainstorm_request_db_obj.graperank_preset_used,
        graperank_params=brainstorm_request_db_obj.graperank_params,
        error=error,
    )

    return brainstorm_request_obj


async def get_brainstorm_request_by_id(
    db: AsyncDBSession,
    brainstorm_request_id: int,
    is_admin: bool = False,
) -> BrainstormRequestInstance:
    brainstorm_request_db_obj = await select_brainstorm_request_by_id_on_db(
        db=db,
        brainstorm_request_id=brainstorm_request_id,
    )

    how_many_others_with_priority = (
        0
        if brainstorm_request_db_obj.status != BrainstormRequestStatus.WAITING.value
        else await count_brainstorm_requests_with_priority_over_one_on_db(
            db, brainstorm_request_db_obj.private_id
        )
    )

    return brainstorm_request_db_obj_to_schema_converter(
        brainstorm_request_db_obj=brainstorm_request_db_obj,
        how_many_others_with_priority=how_many_others_with_priority,
        is_admin=is_admin,
    )


async def delete_brainstorm_request_by_id(
    db: AsyncDBSession, brainstorm_request_id: int
) -> None:
    await delete_brainstorm_request_by_id_on_db(
        db=db, brainstorm_request_id=brainstorm_request_id
    )


# async def update_brainstorm_request_by_id(
#     db: AsyncDBSession,
#     brainstorm_request_id: int,
#     result: str,
#     status: BrainstormRequestStatus,
# ) -> None:

#     await update_brainstorm_request_duration_by_id_on_db(
#         db=db,
#         brainstorm_request_id=brainstorm_request_id,
#         result=result,
#         status=status,
#     )


async def create_brainstorm_request(
    db: AsyncDBSession,
    parameters: str,
    pubkey: str,
    nsec_exists: bool = False,
    force_full_relay: bool = False,
    force_full_neo4j: bool = False,
    trigger_source: str = TriggerSource.MANUAL.value,
    worker_graph: str | None = None,
) -> BrainstormRequestInstance:
    # A compromised key's own perspective is whoever holds it now: no run, from
    # any trigger (the scheduler doesn't pick it either).
    if await select_compromised_on_db(db, parameters) is not None:
        raise HTTPException(
            status_code=409,
            detail="This account's key is marked compromised; its GrapeRank runs are stopped.",
        )
    if await select_blocked_on_db(db, parameters) is not None:
        raise HTTPException(
            status_code=409, detail="GrapeRank runs are stopped for this account."
        )

    # Before any DB work, so a slow relay never holds a transaction open.
    designated_pubkeys = await fetch_designated_pubkeys(parameters)

    # Snapshotted like the params: a later change of algorithm is for later runs.
    algorithm = await effective_algorithm(
        db, parameters, await get_score_algorithm_by_pubkey_on_db(db, parameters)
    )
    stored_preset = await get_graperank_preset_by_pubkey_on_db(db, parameters)
    requested_preset = normalize_preset(stored_preset)
    effective_preset, params = await resolve_preset_params(
        db, requested_preset, pubkey=parameters
    )

    brainstorm_request_db_obj: BrainstormRequest = (
        await create_brainstorm_request_on_db(
            db,
            algorithm=algorithm,
            parameters=parameters,
            pubkey=pubkey,
            graperank_preset_used=effective_preset.value,
            graperank_params=params.model_dump(),
            force_full_relay=force_full_relay,
            force_full_neo4j=force_full_neo4j,
            trigger_source=trigger_source,
        )
    )

    how_many_others_with_priority = (
        await count_brainstorm_requests_with_priority_over_one_on_db(
            db, brainstorm_request_db_obj.private_id
        )
    )

    instance = brainstorm_request_db_obj_to_schema_converter(
        brainstorm_request_db_obj=brainstorm_request_db_obj,
        how_many_others_with_priority=how_many_others_with_priority,
    )

    if not nsec_exists:
        await get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(
            db, pubkey=parameters
        )

    await update_last_time_triggered_graperank_on_db(db, parameters)
    full_scores = await full_scores_wanted(db, parameters, force_full_neo4j)
    # Before the enqueue: an idle worker can finish and post results before the
    # caller's own commit, and the row must exist by then.
    await db.commit()

    try:
        await enqueue_calc_request(
            db,
            instance,
            parameters,
            trigger_source,
            designated_pubkeys,
            worker_graph,
            full_scores,
        )
    except Exception:
        # The row is committed: fail it, or it waits jobless for the stale sweep.
        await update_brainstorm_request_status_by_id_on_db(
            db, instance.private_id, BrainstormRequestStatus.FAILURE
        )
        await db.commit()
        raise

    start_assistant_kind0(parameters)
    return instance
