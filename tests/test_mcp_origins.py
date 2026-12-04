"""Origin validation on the MCP endpoint (ADR public-mcp/0001 D24; story
public-mcp/1, handles G*).

The Streamable HTTP transport: a server MUST validate `Origin`, and answer 403
to one present and invalid (DNS rebinding). Allowed: no Origin, this
deployment's own, a loopback one, or one in `MCP_ALLOWED_ORIGINS` (`*`: any
well-formed origin). Checked before the token and the limit, in both eras;
the server card and the CORS preflight are untouched.
"""

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import Settings, settings
from app.utils.auth.mcp_origins import (
    normalize_origin,
    origin_allowed,
    parse_allowed_origins,
)
from tests.mcp_harness import connect, install, mcp

OWN = "https://mcp.test.example"
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
MODERN_LIST = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/list",
    "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    },
}
MODERN_HEADERS = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/list"}


@pytest.fixture
def token(client, monkeypatch):
    install(monkeypatch)
    return connect(client)["access_token"]


# --- the policy, pure -----------------------------------------------------------------


@pytest.mark.parametrize(
    "value, normalized",
    [
        ("https://App.Example", "https://app.example"),
        ("HTTPS://app.example:443", "https://app.example"),
        ("http://app.example:80", "http://app.example"),
        ("https://app.example:8443", "https://app.example:8443"),
        ("http://[::1]:6274", "http://[::1]:6274"),
        ("chrome-extension://abcdef", "chrome-extension://abcdef"),
        ("null", None),
        ("", None),
        ("https://app.example/", None),
        ("https://app.example/path", None),
        ("https://app.example?x", None),
        ("https://user@app.example", None),
        ("https://app.example https://b.example", None),
        ("https://app.example:99999", None),
        ("https://", None),
        ("https://exämple.com", None),
        ("https://app_example", None),
        ("app.example", None),
    ],
)
def test_normalize_origin(value, normalized):
    assert normalize_origin(value) == normalized


@pytest.mark.parametrize(
    "origin, allowed_raw, allowed",
    [
        (OWN, "", True),
        ("https://MCP.test.example:443", "", True),
        ("http://mcp.test.example", "", False),  # another scheme is another origin
        ("http://localhost", "", True),
        ("http://localhost:6274", "", True),
        ("https://localhost:3000", "", True),
        ("http://127.0.0.1:6274", "", True),
        ("http://[::1]:6274", "", True),
        ("http://localhost.evil.example", "", False),
        ("http://127.0.0.2", "", False),
        ("ws://localhost", "", False),
        ("https://app.example", "", False),
        ("https://app.example", "https://app.example", True),
        ("https://app.example", " https://other.example , https://APP.example/ ", True),
        ("https://app.example", "https://other.example", False),
        ("https://app.example", "*", True),
        ("null", "*", False),
        ("https://app.example/x", "*", False),
    ],
)
def test_origin_allowed(origin, allowed_raw, allowed):
    assert origin_allowed(origin, OWN, allowed_raw) is allowed


def test_a_listed_entry_that_is_no_origin_is_refused():
    with pytest.raises(ValueError, match="MCP_ALLOWED_ORIGINS"):
        parse_allowed_origins("https://ok.example, https://bad.example/path")
    assert parse_allowed_origins("") == (frozenset(), False)
    assert parse_allowed_origins("*, https://a.example") == (
        frozenset({"https://a.example"}),
        True,
    )


def test_settings_refuse_a_bad_allowed_origin_when_on():
    pem = (
        ec.generate_private_key(ec.SECP256R1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    with pytest.raises(ValueError, match="MCP_ALLOWED_ORIGINS"):
        Settings(
            mcp_enabled=True,
            mcp_signing_key=pem,
            mcp_public_url=OWN,
            mcp_allowed_origins="not an origin",
        )
    ok = Settings(
        mcp_enabled=True,
        mcp_signing_key=pem,
        mcp_public_url=OWN,
        mcp_allowed_origins="https://a.example, *",
    )
    assert ok.mcp_allowed_origins == "https://a.example, *"


# --- POST /mcp --------------------------------------------------------------------------


def _refused(response) -> None:
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["jsonrpc"] == "2.0" and "id" not in body
    assert body["error"]["code"] == -32600
    assert "MCP_ALLOWED_ORIGINS" in body["error"]["message"]
    assert response.headers["x-reason"] == "origin-not-allowed"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "origin",
    [None, OWN, "http://localhost:6274", "http://127.0.0.1:6274", "http://[::1]:6274"],
)
def test_allowed_origins_reach_the_mcp_in_both_eras(client, token, origin):
    headers = {"Origin": origin} if origin else {}
    assert mcp(client, token, PING, headers).status_code == 200
    modern = mcp(client, token, MODERN_LIST, {**MODERN_HEADERS, **headers})
    assert modern.status_code == 200 and modern.json()["result"]["tools"]


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "null",
        "https://evil.example/path",
        "nonsense",
        "http://mcp.test.example",
    ],
)
def test_other_origins_are_403_with_a_token_or_without(client, token, origin):
    _refused(mcp(client, token, PING, {"Origin": origin}))
    _refused(mcp(client, None, PING, {"Origin": origin}))
    _refused(mcp(client, token, MODERN_LIST, {**MODERN_HEADERS, "Origin": origin}))


def test_two_origin_headers_are_refused(client, token):
    response = client.post(
        "/mcp",
        json=PING,
        headers=[
            ("Authorization", f"Bearer {token}"),
            ("Origin", OWN),
            ("Origin", "https://evil.example"),
        ],
    )
    _refused(response)


def test_a_listed_origin_and_the_wildcard(client, token, monkeypatch):
    monkeypatch.setattr(settings, "mcp_allowed_origins", "https://inspector.example")
    assert (
        mcp(client, token, PING, {"Origin": "https://inspector.example"}).status_code
        == 200
    )
    _refused(mcp(client, token, PING, {"Origin": "https://evil.example"}))
    monkeypatch.setattr(settings, "mcp_allowed_origins", "*")
    assert (
        mcp(client, token, PING, {"Origin": "https://evil.example"}).status_code == 200
    )
    _refused(mcp(client, token, PING, {"Origin": "null"}))


def test_the_origin_is_checked_before_the_limit(client, token, monkeypatch):
    monkeypatch.setattr(settings, "mcp_rate_limit_per_minute", 1)
    for _ in range(3):
        _refused(mcp(client, token, PING, {"Origin": "https://evil.example"}))
    # None of the refusals spent the person's budget.
    assert mcp(client, token, PING).status_code == 200


def test_get_and_delete_on_mcp_check_the_origin_too(client, token):
    for method in ("GET", "DELETE"):
        _refused(
            client.request(method, "/mcp", headers={"Origin": "https://evil.example"})
        )
        plain = client.request(method, "/mcp", headers={"Origin": OWN})
        assert plain.status_code == 405 and plain.headers["allow"] == "POST"


def test_the_server_card_and_the_preflight_are_unaffected(client, token):
    card = client.get("/mcp/server-card", headers={"Origin": "https://evil.example"})
    assert card.status_code == 200
    assert card.headers["access-control-allow-origin"] == "*"
    preflight = client.options(
        "/mcp",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "*"


def test_a_refusal_logs_the_origin_but_never_the_token(client, token, caplog):
    with caplog.at_level("INFO"):
        _refused(mcp(client, token, PING, {"Origin": "https://evil.example"}))
    logged = caplog.text
    assert "https://evil.example" in logged and token not in logged


def test_the_own_origin_is_the_public_urls_scheme_and_host_whatever_its_path():
    # MCP_PUBLIC_URL is a bare origin in every deployment today; one with a path
    # (an MCP mounted under one) must still let its own pages in.
    assert origin_allowed(
        "https://mcp.example.test", "https://mcp.example.test/mcp", ""
    )
    assert origin_allowed(
        "https://mcp.example.test:8443", "https://mcp.example.test:8443/x/", ""
    )
    assert not origin_allowed(
        "https://other.example.test", "https://mcp.example.test/mcp", ""
    )
