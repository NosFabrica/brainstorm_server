"""The MCP's JSON-RPC layer over POST /mcp (ADR public-mcp/0001 D9; story
public-mcp/1, handles P*)."""

import pytest

from app.core.config import settings
from app.routers.mcp.protocol import npub_of
from app.routers.mcp.tools import TOOLS
from app.utils.observer import default_observer_pubkey
from tests.mcp_harness import connect, install, mcp

EVENTS = "https://search.brainstorm.world/mcp"
V1_TOOLS = {
    "brainstorm_trust",
    "brainstorm_profile",
    "brainstorm_connections",
    "brainstorm_path",
    "brainstorm_alerts",
    "brainstorm_merchants",
    "my_graperank",
    "my_preset",
    "my_subscription",
    "my_support",
    "my_assistant",
}


@pytest.fixture
def token(client, monkeypatch):
    install(monkeypatch)
    return connect(client)["access_token"]


def rpc(method: str, params: dict | None = None, msg_id=1) -> dict:
    message = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


@pytest.mark.parametrize(
    "asked, answered",
    [
        ("2025-06-18", "2025-06-18"),
        ("2025-03-26", "2025-03-26"),
        ("2025-11-25", "2025-11-25"),
        ("2024-11-05", "2025-11-25"),
        (None, "2025-11-25"),
    ],
)
def test_initialize_negotiates_the_version(client, token, asked, answered):
    params = {"capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}
    if asked:
        params["protocolVersion"] = asked
    response = mcp(client, token, rpc("initialize", params))
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["protocolVersion"] == answered
    assert response.headers["mcp-protocol-version"] == answered
    assert result["serverInfo"]["name"] == "brainstorm"
    assert result["serverInfo"]["title"] == "Brainstorm"
    assert result["capabilities"] == {"tools": {"listChanged": False}}


def test_the_instructions_name_the_person_and_their_events_url(client, token, caller):
    result = mcp(client, token, rpc("initialize", {})).json()["result"]
    npub = npub_of(caller.pubkey)
    assert result["instructions"].startswith(
        "People, trust and your Brainstorm account, as the signed-in person "
        f"({npub}). To search, count or export nostr events ranked through you, "
        f"use Brainstorm events at {EVENTS}/{npub}; if it isn't connected, tell "
        "the person to add that URL."
    )


def test_the_instructions_hand_out_the_house_view_the_relay_doesnt_know(client, token):
    # The Events MCP has no default observer: this server, which knows the House,
    # names its URL, so an agent can read Brainstorm's view without a key of its own.
    result = mcp(client, token, rpc("initialize", {})).json()["result"]
    house = npub_of(default_observer_pubkey())
    assert (
        "For Brainstorm's own view instead (the House's web of trust), use "
        f"{EVENTS}/{house}." in result["instructions"]
    )
    assert "it has no default." in result["instructions"]


def test_ping(client, token):
    assert mcp(client, token, rpc("ping")).json() == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {},
    }


def test_notifications_and_responses_get_202_and_no_body(client, token):
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    response = mcp(client, token, note)
    assert response.status_code == 202 and response.content == b""
    reply = {"jsonrpc": "2.0", "id": 7, "result": {}}
    assert mcp(client, token, reply).status_code == 202


@pytest.mark.parametrize(
    "message, code",
    [
        ([{"jsonrpc": "2.0", "id": 1, "method": "ping"}], -32600),
        ({"id": 1, "method": "ping"}, -32600),
        ({"jsonrpc": "2.0", "id": True, "method": "ping"}, -32600),
        ({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]}, -32602),
        ({"jsonrpc": "2.0", "id": 1}, -32600),
    ],
)
def test_protocol_faults_are_json_rpc_errors(client, token, message, code):
    response = mcp(client, token, message)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code


def test_a_body_that_is_not_json_is_a_parse_error(client, token):
    response = client.post(
        "/mcp",
        content=b"{nope",
        headers={
            "Authorization": f"Bearer {token}",
            "content-type": "application/json",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32700


def test_an_unknown_method_is_method_not_found(client, token):
    body = mcp(client, token, rpc("resources/list")).json()
    assert body["error"]["code"] == -32601


def test_an_unsupported_protocol_version_header_is_refused(client, token):
    response = mcp(
        client, token, rpc("ping"), headers={"MCP-Protocol-Version": "1999-01-01"}
    )
    assert response.status_code == 400


def test_a_body_over_the_limit_is_413(client, token):
    big = rpc("ping", {"pad": "x" * 300_000})
    assert mcp(client, token, big).status_code == 413


def test_get_and_delete_are_405(client, token):
    for method in ("GET", "DELETE"):
        response = client.request(
            method, "/mcp", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 405
        assert response.headers["allow"] == "POST"


def test_tools_list_is_the_v1_set_each_annotated_and_closed(client, token, caller):
    tools = mcp(client, token, rpc("tools/list")).json()["result"]["tools"]
    assert {t["name"] for t in tools} == V1_TOOLS
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False
        annotations = tool["annotations"]
        assert set(annotations) >= {
            "readOnlyHint",
            "destructiveHint",
            "idempotentHint",
            "openWorldHint",
        }
        assert annotations["destructiveHint"] is False
        assert annotations["readOnlyHint"] is (tool["name"] != "my_preset")
        if tool["name"].startswith("brainstorm_"):
            assert f"{EVENTS}/{npub_of(caller.pubkey)}" in tool["description"]


def test_no_tool_reaches_what_is_never_an_mcp_tool():
    names = " ".join(t.name for t in TOOLS)
    for never in ("revoke", "passkey", "challenge", "admin", "webhook", "search"):
        assert never not in names


def _call(client, token, name, arguments=None):
    params: dict = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return mcp(client, token, rpc("tools/call", params)).json()


@pytest.mark.parametrize(
    "name, arguments, says",
    [
        ("brainstorm_trust", {"pubkey": "x"}, "doesn't take pubkey. It takes pubkeys."),
        ("brainstorm_trust", {}, "needs pubkeys"),
        ("brainstorm_trust", {"pubkeys": []}, "at least 1"),
        ("brainstorm_trust", {"pubkeys": ["a"] * 201}, "at most 200"),
        ("brainstorm_trust", {"pubkeys": "npub1"}, "is a list"),
        ("brainstorm_connections", {"kind": "friends"}, "is one of"),
        ("brainstorm_connections", {"kind": "following", "limit": 0}, "1 or more"),
        (
            "brainstorm_connections",
            {"kind": "following", "limit": True},
            "whole number",
        ),
        ("brainstorm_path", {"to": "x", "max_hops": 31}, "at most 30"),
        (
            "my_preset",
            {"set": "CUSTOM"},
            "is one of DEFAULT, PERMISSIVE and RESTRICTIVE",
        ),
        ("my_graperank", {"anything": 1}, "takes no arguments"),
        ("my_support", "ticket 3", "an object of named values"),
    ],
)
def test_arguments_are_checked_against_the_tools_own_schema(
    client, token, name, arguments, says
):
    result = _call(client, token, name, arguments)["result"]
    assert result["isError"] is True
    assert says in result["content"][0]["text"]


def test_an_events_tool_asked_here_points_to_brainstorm_events(client, token, caller):
    result = _call(client, token, "events_search", {"query": "x"})["result"]
    assert result["isError"] is True
    assert f"{EVENTS}/{npub_of(caller.pubkey)}" in result["content"][0]["text"]


def test_an_unknown_tool_lists_the_tools(client, token):
    text = _call(client, token, "nope")["result"]["content"][0]["text"]
    assert "brainstorm_trust" in text and "my_support" in text


def test_tools_call_without_a_name_is_invalid_params(client, token):
    body = mcp(client, token, rpc("tools/call", {})).json()
    assert body["error"]["code"] == -32602


def test_over_the_limit_a_call_is_told_how_long_to_wait(client, token, monkeypatch):
    monkeypatch.setattr(settings, "mcp_rate_limit_per_minute", 2)
    assert "result" in mcp(client, token, rpc("ping")).json()
    assert "result" in mcp(client, token, rpc("ping")).json()
    refused = _call(client, token, "my_graperank")["result"]
    assert refused["isError"] is True
    assert "Try again in" in refused["content"][0]["text"]
    listing = mcp(client, token, rpc("tools/list"))
    assert listing.status_code == 429 and listing.headers["retry-after"]


def test_the_limit_is_per_person_not_per_grant(client, token, monkeypatch, caller):
    monkeypatch.setattr(settings, "mcp_rate_limit_per_minute", 1)
    second_app = connect(client)["access_token"]
    assert mcp(client, token, rpc("ping")).status_code == 200
    assert mcp(client, second_app, rpc("ping")).status_code == 429
