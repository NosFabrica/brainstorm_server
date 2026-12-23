"""A late result from the previous algorithm is dropped. After an account
switches algorithm, a run still in flight under the old one is neither stored
nor published: each of its result stages ends failed, the run with a code that
says why."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from app.message_queue_tasks import message_queue_consumer as consumer
from app.schemas.error_codes import ErrorCode

OBSERVER = "a" * 64


def _message(algorithm="graperank_jacobi", observer=OBSERVER):
    result = {"success": True, "observer": observer, "revision": 1}
    if algorithm:
        result["algorithm"] = algorithm
    return {"private_id": 7, "result": result}


@pytest.fixture
def on(monkeypatch):
    @asynccontextmanager
    async def _fake_db_session():
        yield AsyncMock()

    monkeypatch.setattr(consumer, "db_session", _fake_db_session)
    monkeypatch.setattr(
        consumer, "get_score_algorithm_by_pubkey_on_db", AsyncMock(return_value="x")
    )

    def current(algorithm: str) -> None:
        monkeypatch.setattr(
            consumer, "effective_algorithm", AsyncMock(return_value=algorithm)
        )

    return current


def _run(message, fail_stage=None):
    handler = AsyncMock()
    fail_stage = fail_stage or AsyncMock()
    asyncio.run(consumer.unless_superseded(handler, fail_stage)(message))
    return handler, fail_stage


def test_a_result_under_the_observers_current_algorithm_is_handled(on):
    on("graperank_jacobi")
    handler, fail_stage = _run(_message())

    handler.assert_awaited_once()
    fail_stage.assert_not_awaited()


def test_a_result_from_the_previous_algorithm_is_dropped(on):
    on("graperank")
    handler, fail_stage = _run(_message("graperank_jacobi"))

    handler.assert_not_awaited()
    message, reason, code = fail_stage.await_args.args
    assert message["private_id"] == 7
    assert "graperank_jacobi" in reason and "graperank" in reason
    assert code == ErrorCode.SUPERSEDED_ALGORITHM


def test_switching_back_before_the_result_arrives_lets_it_through(on):
    on("graperank_jacobi")
    handler, _ = _run(_message("graperank_jacobi"))
    handler.assert_awaited_once()


def test_a_result_scored_by_any_revision_of_the_current_algorithm_passes(on):
    on("graperank")
    message = _message("graperank")
    message["result"]["revision"] = 9
    handler, _ = _run(message)
    handler.assert_awaited_once()


@pytest.mark.parametrize(
    "message",
    [
        _message(algorithm=None),
        {"private_id": 7, "result": {"success": False, "error": None}},
    ],
)
def test_a_result_that_names_no_algorithm_or_observer_is_handled_as_before(on, message):
    on("graperank")
    handler, fail_stage = _run(message)

    handler.assert_awaited_once()
    fail_stage.assert_not_awaited()


def test_every_result_queue_drops_superseded_results():
    for name in ("RESULT", "TA", "SCORECARDS"):
        assert consumer.GUARDED[name].__name__ == "handle"


def test_the_run_is_marked_with_why(on, monkeypatch):
    on("graperank")
    write = AsyncMock()
    monkeypatch.setattr(consumer, "update_brainstorm_request_result_by_id_on_db", write)

    _run(_message("graperank_jacobi"), consumer._fail_result_stage)

    assert write.await_args.kwargs["error"]["code"] == "SUPERSEDED_ALGORITHM"
