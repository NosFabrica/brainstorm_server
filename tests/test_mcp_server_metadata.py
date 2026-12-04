"""What the Brainstorm MCP says about itself (ADR public-mcp/0001 D23; story
public-mcp/1, handles K*): `server.json` (its MCP Registry entry), `serverInfo`
in each protocol version, and the server card at `GET /mcp/server-card`.

The two JSON Schemas are vendored in `tests/fixtures/mcp/` (fetched 2026-12-04):
the registry's 2025-12-11 `server.schema.json`, and the server-card
extension's generated `schema.json` (modelcontextprotocol/
experimental-ext-server-card), whose `$schema` URL doesn't resolve yet.
"""

import fnmatch
import json
from pathlib import Path

import pytest
from jsonschema import Draft7Validator, Draft202012Validator

from app.core.config import settings
from app.routers.mcp import router as mcp_router
from app.routers.mcp.metadata import (
    REGISTRY_ENTRY,
    SERVER_CARD_SCHEMA,
    SERVER_INFO,
    SERVER_INFO_DESCRIBED,
    SERVER_JSON_PATH,
    server_info,
)
from app.routers.mcp.protocol import PROTOCOL_VERSIONS
from tests.mcp_harness import connect, install, mcp

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "mcp"
CARD = "/mcp/server-card"


def _schema(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))


@pytest.fixture
def token(client, monkeypatch):
    install(monkeypatch)
    return connect(client)["access_token"]


# --- server.json --------------------------------------------------------------------


def test_server_json_is_a_valid_registry_entry():
    schema = _schema("registry-server.schema-2025-12-11.json")
    entry = json.loads(SERVER_JSON_PATH.read_text("utf-8"))
    assert entry["$schema"] == schema["$id"]
    Draft7Validator.check_schema(schema)
    errors = [e.message for e in Draft7Validator(schema).iter_errors(entry)]
    assert errors == []
    assert len(entry["description"]) <= 100


def test_server_json_is_at_the_root_and_in_the_image():
    assert SERVER_JSON_PATH == ROOT / "server.json"
    patterns = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert not any(fnmatch.fnmatch("server.json", p) for p in patterns)
    assert "COPY . ." in (ROOT / "Dockerfile").read_text()


# --- serverInfo, by the version's schema --------------------------------------------


def test_server_info_reads_server_json():
    assert SERVER_INFO == {
        "name": "brainstorm",
        "title": REGISTRY_ENTRY["title"],
        "version": REGISTRY_ENTRY["version"],
    }
    assert SERVER_INFO_DESCRIBED == {
        **SERVER_INFO,
        "description": REGISTRY_ENTRY["description"],
        "websiteUrl": REGISTRY_ENTRY["websiteUrl"],
        "icons": REGISTRY_ENTRY["icons"],
    }


@pytest.mark.parametrize(
    "version, described",
    [
        ("2025-03-26", False),
        ("2025-06-18", False),
        ("2025-11-25", True),
        ("2026-07-28", True),
    ],
)
def test_description_website_and_icons_only_where_the_schema_has_them(
    version, described
):
    assert server_info(version) == (SERVER_INFO_DESCRIBED if described else SERVER_INFO)


@pytest.mark.parametrize(
    "asked, described",
    [("2025-03-26", False), ("2025-06-18", False), ("2025-11-25", True)],
)
def test_initialize_gives_the_negotiated_versions_server_info(
    client, token, asked, described
):
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": asked, "capabilities": {}},
    }
    result = mcp(client, token, message).json()["result"]
    assert result["serverInfo"] == (SERVER_INFO_DESCRIBED if described else SERVER_INFO)


def test_server_discover_gives_the_described_server_info(client, token):
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "server/discover",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    }
    headers = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "server/discover"}
    result = mcp(client, token, message, headers).json()["result"]
    info = result["_meta"]["io.modelcontextprotocol/serverInfo"]
    assert info == SERVER_INFO_DESCRIBED
    assert info["icons"][0]["src"] == "https://brainstorm.world/favicon-192.png"


# --- the server card ------------------------------------------------------------------


@pytest.fixture
def card(client):
    mcp_router._card.cache_clear()
    yield client
    mcp_router._card.cache_clear()


def test_the_card_needs_no_token_and_says_what_server_json_says(card):
    response = card.get(CARD)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/mcp-server-card+json"
    body = response.json()
    assert body["$schema"] == SERVER_CARD_SCHEMA
    for key in (
        "name",
        "version",
        "description",
        "title",
        "websiteUrl",
        "repository",
        "icons",
    ):
        assert body[key] == REGISTRY_ENTRY[key]
    assert body["remotes"] == [
        {
            "type": "streamable-http",
            "url": f"{settings.mcp_public_url}/mcp",
            "supportedProtocolVersions": list(PROTOCOL_VERSIONS),
        }
    ]
    # A card lists no primitives; nothing here is about a person.
    assert not {"tools", "capabilities", "instructions"} & set(body)


def test_the_card_names_this_deployments_url(card, monkeypatch):
    monkeypatch.setattr(
        settings, "mcp_public_url", "https://brainstorm-staging.nosfabrica.com"
    )
    mcp_router._card.cache_clear()
    remote = card.get(CARD).json()["remotes"][0]
    assert remote["url"] == "https://brainstorm-staging.nosfabrica.com/mcp"


def test_the_card_is_valid_against_the_extensions_schema(card):
    schema = {**_schema("server-card.schema.json"), "$ref": "#/$defs/ServerCard"}
    Draft202012Validator.check_schema(schema)
    errors = [
        e.message
        for e in Draft202012Validator(schema).iter_errors(card.get(CARD).json())
    ]
    assert errors == []


def test_the_card_carries_cors_and_caching(card):
    response = card.get(CARD, headers={"Origin": "https://inspector.example"})
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["access-control-allow-methods"] == "GET"
    assert (
        response.headers["access-control-allow-headers"]
        == "Content-Type, If-None-Match"
    )
    assert "etag" in response.headers["access-control-expose-headers"].lower()
    assert response.headers["cache-control"] == "public, max-age=3600"
    assert response.headers["etag"].startswith('"')


@pytest.mark.parametrize("form", ["{etag}", "W/{etag}", '"x", {etag}', "*"])
def test_a_matching_if_none_match_is_304(card, form):
    etag = card.get(CARD).headers["etag"]
    response = card.get(CARD, headers={"If-None-Match": form.format(etag=etag)})
    assert response.status_code == 304 and response.content == b""
    assert response.headers["etag"] == etag
    assert response.headers["cache-control"] == "public, max-age=3600"


def test_another_etag_gets_the_card(card):
    response = card.get(CARD, headers={"If-None-Match": '"stale"'})
    assert response.status_code == 200 and response.json()["name"]


def test_the_cors_preflight_is_answered(card):
    preflight = card.options(
        CARD,
        headers={
            "Origin": "https://inspector.example",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "content-type, if-none-match",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "*"
    assert "GET" in preflight.headers["access-control-allow-methods"]
    allowed = preflight.headers["access-control-allow-headers"].lower()
    assert "if-none-match" in allowed and "content-type" in allowed
    plain = card.options(CARD)
    assert plain.status_code == 204
    assert plain.headers["access-control-allow-methods"] == "GET"


def test_the_card_is_get_only_and_get_mcp_is_unchanged(card):
    assert card.post(CARD, json={}).status_code == 405
    assert card.delete(CARD).status_code == 405
    mcp_get = card.get("/mcp")
    assert mcp_get.status_code == 405 and mcp_get.headers["allow"] == "POST"


def test_the_card_is_built_once(card, monkeypatch):
    first = card.get(CARD)
    monkeypatch.setattr(mcp_router, "server_card", lambda *a: pytest.fail("rebuilt"))
    assert card.get(CARD).content == first.content


def test_the_card_is_at_its_remotes_url_plus_server_card(card):
    # ADR D25: the endpoint is <base>/mcp, so GET /mcp/server-card is exactly
    # <endpoint>/server-card, the extension's reserved place, with no rewrite.
    remote = card.get(CARD).json()["remotes"][0]["url"]
    assert remote.removeprefix(settings.mcp_public_url) + "/server-card" == CARD


def test_server_json_names_the_production_endpoint():
    remotes = json.loads(SERVER_JSON_PATH.read_text("utf-8"))["remotes"]
    assert remotes == [
        {"type": "streamable-http", "url": "https://brainstorm.world/mcp"}
    ]
