"""Fast, service-mocked tests for ``POST /user/followList``."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request
from neo4j.exceptions import TransientError
from nostr_sdk import Keys

from app.core.config import settings
from app.services.graph_snapshot import WANTED_KEY
from app.utils.api_validators import verify_token
from app.utils.auth.auth_models import JWTData
from app.utils.rate_limiting.rate_limiting import (
    GRAPERANK_POLICY,
    rate_limit_graperank_calls_per_ip,
    validate_rate_limit,
)
from tests.conftest import _Caller, signed_event, signed_kind3


def _as(other: _Caller):
    async def _verify(request: Request) -> None:
        request.state.jwt_data = JWTData(nostr_pubkey=other.pubkey)

    return _verify


def test_valid_follow_list_returns_200_with_follow_count(
    client, caller, mock_kind3_write
):
    follows = [Keys.generate().public_key().to_hex() for _ in range(3)]
    body = {"signed_event": signed_kind3(caller.keys, follows)}

    response = client.post("/user/followList", json=body)

    assert response.status_code == 200
    assert response.json()["data"]["followCount"] == 3
    # The reused kind-3 handler is invoked once with the original signed event.
    assert mock_kind3_write.await_count == 1
    _session, passed_event = mock_kind3_write.await_args.args
    assert passed_event == body["signed_event"]


def test_empty_follow_list_is_rejected_400(client, caller, mock_kind3_write):
    # Onboarding is additive-only; an empty kind-3 would wipe follows via the
    # reused relay handler. Reject it before any Neo4j write.
    body = {"signed_event": signed_kind3(caller.keys, [])}

    response = client.post("/user/followList", json=body)

    assert response.status_code == 400
    assert mock_kind3_write.await_count == 0


def test_wrong_kind_is_rejected_400(client, caller, mock_kind3_write):
    # A kind-1 event signed by the caller is not a follow list.
    body = {"signed_event": signed_event(caller.keys, kind=1)}

    response = client.post("/user/followList", json=body)

    assert response.status_code == 400
    assert mock_kind3_write.await_count == 0


def test_bad_signature_is_rejected_401(client, caller, mock_kind3_write):
    event = signed_kind3(caller.keys, [Keys.generate().public_key().to_hex()])
    sig = event["sig"]
    event["sig"] = ("1" if sig[0] == "0" else "0") + sig[1:]  # tamper one hex char
    body = {"signed_event": event}

    response = client.post("/user/followList", json=body)

    assert response.status_code == 401
    assert mock_kind3_write.await_count == 0


def test_forged_event_reusing_a_real_signature_is_rejected_401(
    client, caller, mock_kind3_write
):
    event = signed_event(caller.keys, kind=1)
    event.update(kind=3, tags=[["p", Keys.generate().public_key().to_hex()]])

    response = client.post("/user/followList", json={"signed_event": event})

    assert response.status_code == 401
    assert mock_kind3_write.await_count == 0


def test_author_mismatch_is_rejected_403(client, caller, mock_kind3_write):
    # Validly signed by someone other than the authenticated caller.
    other = Keys.generate()
    body = {
        "signed_event": signed_kind3(other, [Keys.generate().public_key().to_hex()])
    }

    response = client.post("/user/followList", json=body)

    assert response.status_code == 403
    assert mock_kind3_write.await_count == 0


def _follow_body(caller) -> dict:
    return {
        "signed_event": signed_kind3(
            caller.keys, [Keys.generate().public_key().to_hex()]
        )
    }


def test_observer_limit_returns_429_before_any_write(
    client, caller, mock_kind3_write, monkeypatch
):
    monkeypatch.setattr(settings, "follow_list_observer_rate_limit_per_10_minutes", 2)

    statuses = [
        client.post("/user/followList", json=_follow_body(caller)).status_code
        for _ in range(3)
    ]

    assert statuses == [200, 200, 429]
    assert mock_kind3_write.await_count == 2


def test_ip_backstop_spans_observers(client, caller, mock_kind3_write, monkeypatch):
    monkeypatch.setattr(settings, "follow_list_ip_rate_limit_per_10_minutes", 2)
    others = [_Caller() for _ in range(3)]

    statuses = []
    for other in others:
        client.app.dependency_overrides[verify_token] = _as(other)
        statuses.append(
            client.post("/user/followList", json=_follow_body(other)).status_code
        )

    assert statuses == [200, 200, 429]


def test_follow_changes_leave_the_calculation_budget(
    client, caller, mock_kind3_write, monkeypatch
):
    monkeypatch.setattr(settings, "follow_list_observer_rate_limit_per_10_minutes", 2)
    for _ in range(3):
        client.post("/user/followList", json=_follow_body(caller))

    for _ in range(GRAPERANK_POLICY.limit):
        asyncio.run(validate_rate_limit("testclient", GRAPERANK_POLICY))


def test_calculations_leave_the_follow_budget(client, caller, mock_kind3_write):
    client.app.dependency_overrides.pop(rate_limit_graperank_calls_per_ip, None)
    for _ in range(GRAPERANK_POLICY.limit):
        asyncio.run(validate_rate_limit("testclient", GRAPERANK_POLICY))
    with pytest.raises(HTTPException):
        asyncio.run(validate_rate_limit("testclient", GRAPERANK_POLICY))

    response = client.post("/user/followList", json=_follow_body(caller))

    assert response.status_code == 200


def test_compromised_author_is_refused_with_nothing_written(
    client, caller, mock_kind3_write, snapshot_redis, monkeypatch
):
    monkeypatch.setattr(
        "app.services.onboarding_service.compromised_authors",
        AsyncMock(return_value=frozenset({caller.pubkey})),
    )

    response = client.post("/user/followList", json=_follow_body(caller))

    assert response.status_code == 403
    assert mock_kind3_write.await_count == 0
    assert WANTED_KEY not in snapshot_redis.values


def test_a_write_asks_for_a_snapshot_at_once(
    client, caller, mock_kind3_write, snapshot_redis
):
    client.post("/user/followList", json=_follow_body(caller))

    assert WANTED_KEY in snapshot_redis.values


def test_a_rejected_list_asks_for_no_snapshot(
    client, caller, mock_kind3_write, snapshot_redis
):
    response = client.post(
        "/user/followList", json={"signed_event": signed_kind3(caller.keys, [])}
    )

    assert response.status_code == 400
    assert WANTED_KEY not in snapshot_redis.values


def test_a_failed_write_asks_for_no_snapshot(
    client, caller, mock_kind3_write, snapshot_redis
):
    mock_kind3_write.side_effect = TransientError("deadlock")

    with pytest.raises(TransientError):
        client.post("/user/followList", json=_follow_body(caller))

    assert WANTED_KEY not in snapshot_redis.values


def test_transient_neo4j_error_is_retried_then_succeeds(
    client, caller, mock_kind3_write
):
    mock_kind3_write.side_effect = [TransientError("deadlock"), None]
    body = {
        "signed_event": signed_kind3(
            caller.keys, [Keys.generate().public_key().to_hex()]
        )
    }

    response = client.post("/user/followList", json=body)

    assert response.status_code == 200
    assert response.json()["data"]["followCount"] == 1
    assert mock_kind3_write.await_count == 2  # one retry


def test_persistent_transient_error_surfaces_and_does_not_return_200(
    client, caller, mock_kind3_write
):
    mock_kind3_write.side_effect = TransientError("deadlock")
    body = {
        "signed_event": signed_kind3(
            caller.keys, [Keys.generate().public_key().to_hex()]
        )
    }

    with pytest.raises(TransientError):
        client.post("/user/followList", json=body)

    assert mock_kind3_write.await_count == 3  # bounded attempts, then gives up


# --- Structural validation (NIP-01 envelope) -> 422, never a 500 ---------------


def test_missing_sig_is_rejected_422(client, caller, mock_kind3_write):
    event = signed_kind3(caller.keys, [])
    del event["sig"]

    response = client.post("/user/followList", json={"signed_event": event})

    assert response.status_code == 422
    assert mock_kind3_write.await_count == 0


def test_bad_hex_pubkey_is_rejected_422(client, caller, mock_kind3_write):
    event = signed_kind3(caller.keys, [])
    event["pubkey"] = "zz"  # not 64-hex

    response = client.post("/user/followList", json={"signed_event": event})

    assert response.status_code == 422
    assert mock_kind3_write.await_count == 0


def test_non_int_created_at_is_rejected_422(client, caller, mock_kind3_write):
    event = signed_kind3(caller.keys, [])
    event["created_at"] = "not-a-timestamp"

    response = client.post("/user/followList", json={"signed_event": event})

    assert response.status_code == 422
    assert mock_kind3_write.await_count == 0


def test_empty_tag_is_rejected_422(client, caller, mock_kind3_write):
    event = signed_kind3(caller.keys, [])
    event["tags"] = [[]]

    response = client.post("/user/followList", json={"signed_event": event})

    assert response.status_code == 422
    assert mock_kind3_write.await_count == 0


def test_p_tag_without_pubkey_is_rejected_422(client, caller, mock_kind3_write):
    # ["p"] passes nostr_sdk but would IndexError in the shared kind-3 handler.
    event = signed_kind3(caller.keys, [])
    event["tags"] = [["p"]]

    response = client.post("/user/followList", json={"signed_event": event})

    assert response.status_code == 422
    assert mock_kind3_write.await_count == 0


def test_p_tag_with_bad_hex_follow_is_rejected_422(client, caller, mock_kind3_write):
    event = signed_kind3(caller.keys, [])
    event["tags"] = [["p", "not-a-pubkey"]]

    response = client.post("/user/followList", json={"signed_event": event})

    assert response.status_code == 422
    assert mock_kind3_write.await_count == 0


def test_openapi_documents_event_shape_and_error_contract(client):
    schema = client.app.openapi()

    # The signed event is documented as a NostrEvent with its NIP-01 fields,
    # not an opaque object.
    nostr_event = schema["components"]["schemas"]["NostrEvent"]
    assert set(nostr_event["properties"]) >= {
        "id",
        "pubkey",
        "created_at",
        "kind",
        "tags",
        "content",
        "sig",
    }

    # The route advertises its error contract so consumers see it in Swagger.
    responses = schema["paths"]["/user/followList"]["post"]["responses"]
    assert {"400", "401", "403", "422", "429"} <= set(responses)


def test_event_that_passes_schema_but_fails_parse_is_400_not_500(
    client, caller, mock_kind3_write, monkeypatch
):
    # Backstop: anything nostr_sdk rejects after Pydantic accepts it (e.g. a
    # canonical-serialization quirk) must be a clean 400, never an unhandled 500.
    from nostr_sdk import NostrSdkError

    def _boom(_json: str):
        raise NostrSdkError.Generic("nope")

    monkeypatch.setattr("app.utils.signed_event.Event.from_json", _boom)
    body = {"signed_event": signed_kind3(caller.keys, [])}

    response = client.post("/user/followList", json=body)

    assert response.status_code == 400
    assert mock_kind3_write.await_count == 0


def test_a_written_list_is_forwarded_to_the_search_relay(
    client, caller, mock_kind3_write
):
    body = _follow_body(caller)

    client.post("/user/followList", json=body)

    mock_kind3_write.forwarded.assert_awaited_once_with(body["signed_event"])


def test_a_rejected_list_is_not_forwarded(client, caller, mock_kind3_write):
    client.post("/user/followList", json={"signed_event": signed_kind3(caller.keys, [])})

    mock_kind3_write.forwarded.assert_not_awaited()


def test_a_failed_write_is_not_forwarded(client, caller, mock_kind3_write):
    mock_kind3_write.side_effect = TransientError("deadlock")

    with pytest.raises(TransientError):
        client.post("/user/followList", json=_follow_body(caller))

    mock_kind3_write.forwarded.assert_not_awaited()


def test_a_forward_the_relay_refuses_still_answers_200(
    client, caller, mock_kind3_write
):
    mock_kind3_write.forwarded.return_value = False

    response = client.post("/user/followList", json=_follow_body(caller))

    assert response.status_code == 200


def test_the_answer_does_not_wait_for_the_search_relay_and_shutdown_does(
    caller, mock_kind3_write, snapshot_redis
):
    async def body():
        from app.services import onboarding_service

        arrived, let_it_land = [], asyncio.Event()

        async def slow_relay(event):
            assert WANTED_KEY in snapshot_redis.values  # asked for first
            await let_it_land.wait()
            arrived.append(event["id"])
            return True

        mock_kind3_write.forwarded.side_effect = slow_relay
        event = _follow_body(caller)["signed_event"]
        assert await onboarding_service.ingest_follow_list(caller.pubkey, event) == 1
        assert arrived == []

        draining = asyncio.create_task(onboarding_service.drain_forwards())
        await asyncio.sleep(0.01)
        assert not draining.done()
        let_it_land.set()
        await draining
        assert arrived == [event["id"]]
        assert not onboarding_service._FORWARDS

    asyncio.run(body())
