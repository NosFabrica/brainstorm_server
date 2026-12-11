"""`publish_event`: one signed event to the search relay over NIP-FE."""

import asyncio
import json
from unittest.mock import patch

import httpx

from app.core import search_relay

EVENT = {"id": "e" * 64, "kind": 3, "pubkey": "a" * 64, "created_at": 1}


def _publish(handler) -> bool:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://relay.test"
    )
    with patch("app.core.search_relay._client", client):
        return asyncio.run(search_relay.publish_event(EVENT))


def _ok(accepted: bool, message: str = "", status: int = 200):
    return lambda request: httpx.Response(
        status, text=json.dumps(["OK", EVENT["id"], accepted, message]) + "\n"
    )


def test_sends_one_event_frame_to_the_relay_root():
    sent = []

    def handler(request):
        sent.append((request.url.path, json.loads(request.content)))
        return _ok(True)(request)

    assert _publish(handler) is True
    assert sent == [("/", ["EVENT", EVENT])]


def test_a_duplicate_counts_as_taken():
    assert _publish(_ok(True, "duplicate: have this event")) is True


def test_a_refusal_is_false():
    assert _publish(_ok(False, "blocked: no", status=403)) is False


def test_an_unreachable_relay_is_false():
    def handler(request):
        raise httpx.ConnectError("down")

    assert _publish(handler) is False


def test_an_answer_that_is_not_ok_is_false():
    assert _publish(lambda r: httpx.Response(503, text='["NOTICE","busy"]')) is False
