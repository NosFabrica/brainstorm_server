"""MCP 2026-07-28 beside the 2025 versions: the dual-era `POST /mcp` (ADR
public-mcp/0001 D21; story public-mcp/1, handles M*).

A 2026-07-28 client sends no `initialize`: every request carries its version
and capabilities in `_meta`, and its method (and a tool call's name) in
`Mcp-Method` / `Mcp-Name`. A 2025 client is served exactly as before; the rest
of the suite (`test_mcp_protocol.py` and the others) is that era's.
"""

import base64
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.routers.mcp import tools as t
from app.routers.mcp.metadata import SERVER_INFO_DESCRIBED
from app.routers.mcp.protocol import PROTOCOL_VERSIONS, npub_of
from app.utils.observer import default_observer_pubkey
from tests.mcp_harness import connect, install, mcp

MODERN = "2026-07-28"
RELAY = "https://search.brainstorm.world/mcp"
META = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


@pytest.fixture
def harness(client, monkeypatch):
    h = install(monkeypatch)
    h.token = connect(client)["access_token"]
    return h


@pytest.fixture
def token(harness):
    return harness.token


def request(method: str, params: dict | None = None, meta=META, msg_id=1) -> dict:
    sent = dict(params or {})
    if meta is not None:
        sent["_meta"] = meta
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": sent}


def headers(method: str, name: str | None = None, version=MODERN) -> dict:
    sent = {"Mcp-Method": method}
    if version is not None:
        sent["MCP-Protocol-Version"] = version
    if name is not None:
        sent["Mcp-Name"] = name
    return sent


def modern(client, token, method, params=None, name=None, **extra):
    """A well-formed 2026-07-28 request: what a modern SDK sends."""
    return mcp(
        client,
        token,
        request(method, params, **extra),
        headers(method, name if name is not None else (params or {}).get("name")),
    )


def assert_modern_result(response) -> dict:
    assert response.status_code == 200, response.text
    assert response.headers["mcp-protocol-version"] == MODERN
    result = response.json()["result"]
    assert result["resultType"] == "complete"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"] == SERVER_INFO_DESCRIBED
    return result


# --- a 2026-07-28 client, no initialize --------------------------------------------


def test_server_discover_says_versions_capabilities_and_the_instructions(
    client, token, caller
):
    result = assert_modern_result(modern(client, token, "server/discover"))
    assert result["supportedVersions"] == list(PROTOCOL_VERSIONS)
    assert result["supportedVersions"][0] == MODERN
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    # What initialize gave a 2025 client reaches a modern one here: the
    # person's npub, their Relay MCP URL and the House's.
    npub = npub_of(caller.pubkey)
    house = npub_of(default_observer_pubkey())
    assert f"({npub})" in result["instructions"]
    assert f"{RELAY}/{npub}" in result["instructions"]
    assert f"{RELAY}/{house}" in result["instructions"]
    assert result["ttlMs"] >= 0 and result["cacheScope"] == "private"


def test_tools_list_without_initialize(client, token, caller):
    result = assert_modern_result(modern(client, token, "tools/list"))
    # Deterministic order, the same on every call.
    assert [tool["name"] for tool in result["tools"]] == [tool.name for tool in t.TOOLS]
    again = modern(client, token, "tools/list").json()["result"]
    assert again["tools"] == result["tools"]
    # The descriptions name the person's Relay MCP URL: never a "public" answer.
    assert result["cacheScope"] == "private" and result["ttlMs"] >= 0
    for tool in result["tools"]:
        assert tool["outputSchema"]["type"] == "object"
        if tool["name"].startswith("brainstorm_"):
            assert f"{RELAY}/{npub_of(caller.pubkey)}" in tool["description"]


def test_tools_call_answers_structured_content(client, token, monkeypatch):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=False)
    )
    response = modern(client, token, "tools/call", {"name": "my_graperank"})
    result = assert_modern_result(response)
    assert result["structuredContent"]["has_account"] is False
    assert "isError" not in result


def test_a_tool_error_is_still_a_result(client, token):
    result = assert_modern_result(
        modern(client, token, "tools/call", {"name": "nope", "arguments": {}})
    )
    assert result["isError"] is True and "structuredContent" not in result


def test_mcp_name_may_come_base64_encoded(client, token, monkeypatch):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=False)
    )
    encoded = "=?base64?" + base64.b64encode(b"my_graperank").decode() + "?="
    response = modern(
        client, token, "tools/call", {"name": "my_graperank"}, name=encoded
    )
    assert_modern_result(response)


@pytest.mark.parametrize("method", ["initialize", "ping", "resources/list"])
def test_a_method_2026_07_28_does_not_have_is_404(client, token, method):
    response = modern(client, token, method)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == -32601


def test_a_notification_is_202(client, token):
    note = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}
    response = mcp(client, token, note, {"MCP-Protocol-Version": MODERN})
    assert response.status_code == 202 and response.content == b""


def test_a_session_id_is_ignored_and_none_is_minted(client, token):
    response = mcp(
        client,
        token,
        request("tools/list"),
        {**headers("tools/list"), "Mcp-Session-Id": "abc"},
    )
    assert_modern_result(response)
    assert "mcp-session-id" not in response.headers


# --- what a modern request must carry -------------------------------------------------


def _fault(response, code: int) -> dict:
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["id"] == 1 and body["error"]["code"] == code
    return body["error"]


@pytest.mark.parametrize(
    "meta",
    [
        None,
        {"io.modelcontextprotocol/protocolVersion": MODERN},
        {"io.modelcontextprotocol/clientCapabilities": {}},
        {**META, "io.modelcontextprotocol/clientCapabilities": "all"},
    ],
)
def test_without_its_meta_a_modern_request_is_invalid_params(client, token, meta):
    response = mcp(
        client, token, request("tools/list", meta=meta), headers("tools/list")
    )
    _fault(response, -32602)


@pytest.mark.parametrize(
    "sent",
    [
        {"MCP-Protocol-Version": MODERN},  # no Mcp-Method
        headers("tools/call"),  # the wrong Mcp-Method
        headers("tools/list", version=None),  # no version header
        headers("tools/list", version="2025-11-25"),  # not the body's version
    ],
)
def test_headers_that_do_not_match_the_body_are_a_header_mismatch(client, token, sent):
    _fault(mcp(client, token, request("tools/list"), sent), -32020)


@pytest.mark.parametrize(
    "name",
    [
        None,
        "my_preset",
        "=?base64?not base64?=",
        "=?base64?" + base64.b64encode(b"my_preset").decode() + "?=",
    ],
)
def test_a_tool_call_names_its_tool_in_mcp_name(client, token, name):
    message = request("tools/call", {"name": "my_graperank"})
    sent = headers("tools/call")
    if name is not None:
        sent["Mcp-Name"] = name
    _fault(mcp(client, token, message, sent), -32020)


@pytest.mark.parametrize(
    "version_header, meta_version",
    [("2027-01-01", "2027-01-01"), ("1900-01-01", None), (None, "2027-01-01")],
)
def test_an_unsupported_version_lists_the_supported_ones(
    client, token, version_header, meta_version
):
    meta = {**META, "io.modelcontextprotocol/protocolVersion": meta_version}
    if meta_version is None:
        meta = None
    sent = headers("tools/list", version=version_header)
    error = _fault(mcp(client, token, request("tools/list", meta=meta), sent), -32022)
    assert error["data"] == {
        "supported": list(PROTOCOL_VERSIONS),
        "requested": version_header or meta_version,
    }


# --- what stays as it was: auth, limits, the 2025 era ----------------------------


def test_server_discover_needs_the_token(client, harness):
    response = modern(client, None, "server/discover")
    assert response.status_code == 401
    assert "resource_metadata=" in response.headers["www-authenticate"]


def test_signing_out_everywhere_ends_a_modern_client_too(client, harness, caller):
    assert modern(client, harness.token, "server/discover").status_code == 200
    harness.store.versions[caller.pubkey] = 1
    assert modern(client, harness.token, "server/discover").status_code == 401


def test_the_per_person_limit_counts_modern_requests(client, token, monkeypatch):
    monkeypatch.setattr(settings, "mcp_rate_limit_per_minute", 1)
    assert modern(client, token, "server/discover").status_code == 200
    refused = modern(client, token, "server/discover")
    assert refused.status_code == 429 and refused.headers["retry-after"]
    over = modern(client, token, "tools/call", {"name": "my_graperank"})
    result = assert_modern_result(over)
    assert result["isError"] is True and "Try again in" in result["content"][0]["text"]


@pytest.mark.parametrize("version", [None, "2025-03-26", "2025-06-18", "2025-11-25"])
def test_a_2025_client_gets_what_it_always_got(client, token, version, monkeypatch):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=False)
    )
    sent = {"MCP-Protocol-Version": version} if version else {}
    init = mcp(client, token, request("initialize", meta=None), sent)
    assert init.status_code == 200
    result = init.json()["result"]
    assert result["protocolVersion"] == "2025-11-25"
    assert "resultType" not in result and "_meta" not in result
    listing = mcp(client, token, request("tools/list", meta=None), sent).json()
    assert set(listing["result"]) == {"tools"}
    call = mcp(
        client, token, request("tools/call", {"name": "my_graperank"}, meta=None), sent
    ).json()["result"]
    assert "resultType" not in call and "_meta" not in call
    structured = version not in (None, "2025-03-26")
    assert ("structuredContent" in call) is structured
    assert all(
        ("outputSchema" in tool) is structured for tool in listing["result"]["tools"]
    )
    # server/discover is 2026-07-28's: a 2025 request has no such method, as before.
    discover = mcp(client, token, request("server/discover", meta=None), sent)
    assert discover.status_code == 200
    assert discover.json()["error"]["code"] == -32601


def test_initialize_never_negotiates_the_stateless_version(client, token):
    # 2026-07-28 has no handshake: asked for in initialize, the newest 2025 one answers.
    params = {"protocolVersion": MODERN, "capabilities": {}}
    result = mcp(client, token, request("initialize", params, meta=None)).json()[
        "result"
    ]
    assert result["protocolVersion"] == "2025-11-25"


def test_a_2025_request_with_other_meta_stays_2025(client, token):
    # A 2025 client's own _meta (a progress token) doesn't make it modern.
    response = mcp(
        client,
        token,
        request("tools/list", meta={"progressToken": 1}),
        {"MCP-Protocol-Version": "2025-11-25"},
    )
    assert response.status_code == 200
    assert "resultType" not in response.json()["result"]
