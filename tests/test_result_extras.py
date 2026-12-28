"""A result message is held to its algorithm's declaration as it arrives.

The worker names the extras its cards carry and the algorithm that scored them.
A declared extra that is missing, or a message naming none, fails the stage;
nothing defaults to 0.
"""

import asyncio
from unittest.mock import AsyncMock

import orjson
import pytest

from app.message_queue_tasks import result_queue
from app.message_queue_tasks.result_extras import MissingExtras, check_declared_extras
from app.message_queue_tasks.ta_signing import TA_METRIC_TAGS
from app.services.algorithm_descriptors import UnknownScoreAlgorithm, descriptor_for

ALL = ["trusted_followers", "trusted_reporters", "trusted_muters"]


def _result(extras, algorithm="graperank"):
    return {
        "observer": "a" * 64,
        "success": True,
        "algorithm": algorithm,
        "revision": 1,
        "extras": extras,
        "scorecardsById": {},
    }


def test_graperank_declares_its_three_counts_and_the_tag_each_is_published_as():
    graperank = descriptor_for("graperank")
    assert list(graperank.extras) == ALL
    assert graperank.published_tags == {
        "trusted_followers": "followers",
        "trusted_reporters": "reporters",
        "trusted_muters": "muters",
    }
    # `rank` and `hops` are every algorithm's.
    assert set(graperank.published_tags.values()) == set(TA_METRIC_TAGS) - {
        "rank",
        "hops",
    }
    assert set(graperank.persisted_extras) <= set(graperank.extras)


def test_a_message_naming_every_declared_extra_passes():
    check_declared_extras(_result(ALL))


def test_a_declared_extra_missing_from_the_message_is_named():
    with pytest.raises(MissingExtras, match="trusted_muters"):
        check_declared_extras(_result(ALL[:2]))


def test_a_card_message_that_names_no_extras_is_refused():
    result = _result(ALL)
    del result["extras"]
    with pytest.raises(MissingExtras, match="trusted_followers"):
        check_declared_extras(result)


def test_a_message_without_cards_is_not_checked():
    check_declared_extras({"success": True, "countValues": {}})


def test_a_message_naming_no_algorithm_is_held_to_graperanks():
    result = _result(ALL[:1])
    del result["algorithm"]
    with pytest.raises(MissingExtras):
        check_declared_extras(result)


def test_an_algorithm_the_server_does_not_know_is_refused():
    with pytest.raises(UnknownScoreAlgorithm):
        check_declared_extras(_result(ALL, algorithm="graperank_v9"))


def test_a_message_missing_an_extra_fails_its_stage_and_reaches_no_handler(monkeypatch):
    redis = AsyncMock()
    redis.incr.return_value = 1
    blob = orjson.dumps({"result": _result(ALL[:2])})
    monkeypatch.setattr(result_queue, "read_payload", AsyncMock(return_value=blob))
    handler = AsyncMock()
    on_lost = AsyncMock()

    raw = orjson.dumps({"private_id": 7, "result_key": "run:7:scorecards"})
    asyncio.run(result_queue.handle_one(redis, "q", raw, handler, on_lost))

    handler.assert_not_awaited()
    message, reason = on_lost.await_args.args
    assert message["private_id"] == 7
    assert "trusted_muters" in reason
