"""A run names its algorithm, and its result names the algorithm's revision.

The Observer's algorithm is snapshotted onto the request when it is created,
routes the request to that algorithm's lanes, and travels in the queue message
with the run's params. The worker's summary says which revision scored it.
`graperank`, the algorithm every run has had so far, keeps today's lane names.
"""

import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import settings
from app.db_models import BrainstormNsec, BrainstormRequest
from app.message_queue_tasks.message_queue_consumer import process_message
from app.schemas.error_codes import ErrorCode
from app.services import brainstorm_request_service as service
from app.services.scheduler_lanes import enqueue_calc_request, resolve_scheduler_lane

PK = "a" * 64
_CONSUMER = "app.message_queue_tasks.message_queue_consumer"


# --- lanes -------------------------------------------------------------------


def test_graperank_keeps_todays_lane_names(monkeypatch):
    assert resolve_scheduler_lane("manual", algorithm="graperank") == "message_queue"
    monkeypatch.setattr(settings, "scheduler_enabled", True)
    assert resolve_scheduler_lane("admin", algorithm="graperank") == "sched:admin"
    assert resolve_scheduler_lane("periodic", algorithm="graperank") == "sched:house"


def test_another_algorithm_has_its_own_lanes(monkeypatch):
    assert (
        resolve_scheduler_lane("manual", algorithm="graperank_v2")
        == "graperank_v2:message_queue"
    )
    monkeypatch.setattr(settings, "scheduler_enabled", True)
    assert (
        resolve_scheduler_lane("admin", algorithm="graperank_v2")
        == "graperank_v2:sched:admin"
    )
    assert (
        resolve_scheduler_lane(
            "scheduled", SimpleNamespace(priority=2), algorithm="graperank_v2"
        )
        == "graperank_v2:sched:2"
    )


# --- the queue message -------------------------------------------------------


def _enqueue(monkeypatch, instance) -> tuple[str, dict]:
    redis = SimpleNamespace(rpush=AsyncMock())
    monkeypatch.setattr("app.services.scheduler_lanes.redis_client", redis)
    monkeypatch.setattr(
        "app.services.scheduler_lanes.select_compromised_pubkeys_on_db",
        AsyncMock(return_value=set()),
    )
    asyncio.run(enqueue_calc_request(AsyncMock(), instance, PK, "manual"))
    lane, message = redis.rpush.await_args.args
    return lane, json.loads(message)


def _instance(algorithm: str, params: dict) -> SimpleNamespace:
    row = {
        "private_id": 7,
        "parameters": PK,
        "algorithm": algorithm,
        "graperank_params": params,
    }
    return SimpleNamespace(
        algorithm=algorithm,
        graperank_params=params,
        model_dump=lambda mode=None: dict(row),
    )


def test_a_request_goes_to_its_algorithms_lane(monkeypatch):
    lane, _ = _enqueue(monkeypatch, _instance("graperank_v2", {"rigor": 0.5}))
    assert lane == "graperank_v2:message_queue"


def test_the_message_names_the_algorithm_and_carries_its_params(monkeypatch):
    lane, message = _enqueue(monkeypatch, _instance("graperank", {"rigor": 0.5}))
    assert lane == "message_queue"
    assert message["algorithm"] == "graperank"
    assert message["params"] == {"rigor": 0.5}
    # Still sent, so a worker from before `params` keeps running.
    assert message["graperank_params"] == {"rigor": 0.5}


# --- the request snapshots the Observer's algorithm --------------------------


def _create(monkeypatch, stored_algorithm: str) -> AsyncMock:
    create_row = AsyncMock(return_value=SimpleNamespace(private_id=1))
    for name, value in {
        "select_compromised_on_db": AsyncMock(return_value=None),
        "fetch_designated_pubkeys": AsyncMock(return_value=[]),
        "get_graperank_preset_by_pubkey_on_db": AsyncMock(return_value=None),
        "get_score_algorithm_by_pubkey_on_db": AsyncMock(return_value=stored_algorithm),
        "resolve_preset_params": AsyncMock(
            return_value=(SimpleNamespace(value="default"), MagicMock())
        ),
        "create_brainstorm_request_on_db": create_row,
        "count_brainstorm_requests_with_priority_over_one_on_db": AsyncMock(
            return_value=0
        ),
        "brainstorm_request_db_obj_to_schema_converter": MagicMock(
            return_value=SimpleNamespace(private_id=1)
        ),
        "update_last_time_triggered_graperank_on_db": AsyncMock(),
        "full_scores_wanted": AsyncMock(return_value=False),
        "enqueue_calc_request": AsyncMock(),
    }.items():
        monkeypatch.setattr(service, name, value)
    db = MagicMock()
    db.commit = AsyncMock()
    asyncio.run(service.create_brainstorm_request(db, PK, PK, nsec_exists=True))
    return create_row


def test_a_new_request_takes_the_observers_algorithm(monkeypatch):
    create_row = _create(monkeypatch, "graperank_v2")
    assert create_row.await_args.kwargs["algorithm"] == "graperank_v2"


def test_an_observer_is_on_graperank_unless_moved():
    assert BrainstormNsec.__table__.c.score_algorithm.server_default.arg == "graperank"
    assert BrainstormNsec.__table__.c.score_algorithm.nullable is False


# --- the result names the revision -------------------------------------------


@contextlib.asynccontextmanager
async def _fake_db_session():
    yield AsyncMock()


def _process(result: dict) -> dict:
    result_write = AsyncMock()
    with (
        patch(f"{_CONSUMER}.db_session", new=_fake_db_session),
        patch(
            f"{_CONSUMER}.update_brainstorm_request_result_by_id_on_db",
            new=result_write,
        ),
        patch(
            f"{_CONSUMER}.update_brainstorm_request_ta_status_by_id_on_db",
            new=AsyncMock(),
        ),
        patch(
            f"{_CONSUMER}.update_brainstorm_request_internal_publication_status_by_id_on_db",
            new=AsyncMock(),
        ),
        patch(
            f"{_CONSUMER}.update_last_time_calculated_graperank_on_db", new=AsyncMock()
        ),
    ):
        asyncio.run(process_message({"private_id": 1, "result": result}))
    return result_write.await_args.kwargs


def test_the_revision_that_scored_a_run_is_stored_with_it():
    written = _process(
        {
            "success": True,
            "observer": PK,
            "countValues": {},
            "error": None,
            "algorithm": "graperank",
            "revision": 3,
        }
    )
    assert written["algorithm_revision"] == 3


def test_a_summary_from_a_worker_that_names_no_revision_stores_none():
    written = _process(
        {"success": True, "observer": PK, "countValues": {}, "error": None}
    )
    assert written["algorithm_revision"] is None


def test_a_failed_run_still_says_which_revision_refused_it():
    written = _process(
        {"success": False, "error": None, "algorithm": "graperank", "revision": 3}
    )
    assert written["algorithm_revision"] == 3


def test_the_run_row_has_a_place_for_the_revision():
    assert BrainstormRequest.__table__.c.algorithm_revision.nullable is True


def test_the_workers_unknown_algorithm_code_is_known_here():
    assert ErrorCode("UNKNOWN_ALGORITHM") is ErrorCode.UNKNOWN_ALGORITHM
