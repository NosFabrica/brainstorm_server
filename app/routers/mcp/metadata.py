"""What the Brainstorm MCP says about itself, from one place: `server.json` at
the repository root, its MCP Registry entry (ADR public-mcp/0001 D23).

The registry entry, `serverInfo` (`initialize`'s and every 2026-07-28 result's)
and the server card (`GET /mcp/server-card`) all read their title,
description, version, website and icons from it, so the three can't drift.
Read once, at import: the file ships in the image (`COPY . .`; not in
`.dockerignore`).
"""

import json
from pathlib import Path
from typing import Any

# The repository root: app/routers/mcp/metadata.py → four levels up.
SERVER_JSON_PATH = Path(__file__).resolve().parents[3] / "server.json"

REGISTRY_ENTRY: dict[str, Any] = json.loads(SERVER_JSON_PATH.read_text("utf-8"))

# `serverInfo.name` stays the short name it has always had; the registry's
# reverse-DNS `name` (world.brainstorm/brainstorm) is the card's and the
# registry's identifier.
SERVER_NAME = "brainstorm"

# Every version's Implementation has name and version; 2025-06-18 adds title,
# 2025-11-25 description, websiteUrl and icons (each version's schema.ts).
# 2025-03-26's has only name and version, but it has always been sent the
# title too: left as it was.
SERVER_INFO: dict[str, Any] = {
    "name": SERVER_NAME,
    "title": REGISTRY_ENTRY["title"],
    "version": REGISTRY_ENTRY["version"],
}
DESCRIBED_SINCE = "2025-11-25"
SERVER_INFO_DESCRIBED: dict[str, Any] = {
    **SERVER_INFO,
    "description": REGISTRY_ENTRY["description"],
    "websiteUrl": REGISTRY_ENTRY["websiteUrl"],
    "icons": REGISTRY_ENTRY["icons"],
}


def server_info(version: str) -> dict[str, Any]:
    """`serverInfo` as `version`'s schema has it (versions are dates: they
    compare as text)."""
    return SERVER_INFO_DESCRIBED if version >= DESCRIBED_SINCE else SERVER_INFO


# The MCP endpoint, always MCP_PUBLIC_URL + /mcp (ADR D25): the URL clients
# connect to, the protected resource they meet in the 401's metadata, the card's
# remote. The bare origin stays an accepted resource indicator (D12).
MCP_PATH = "/mcp"


def endpoint_url(public_url: str) -> str:
    return f"{public_url.rstrip('/')}{MCP_PATH}"


# --- the server card (MCP server-card extension, SEP-2127; ADR D23) -----------

SERVER_CARD_SCHEMA = (
    "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
)
SERVER_CARD_MEDIA_TYPE = "application/mcp-server-card+json"


def server_card(public_url: str, protocol_versions: list[str]) -> dict[str, Any]:
    """The card for the deployment at `public_url` (MCP_PUBLIC_URL: staging's
    names staging): the registry entry's identity, and one remote, this
    deployment's endpoint (`<public_url>/mcp`), with the versions it
    speaks. No tools or capabilities: a card
    lists none (they are listed at runtime)."""
    card: dict[str, Any] = {"$schema": SERVER_CARD_SCHEMA}
    for key in (
        "name",
        "version",
        "description",
        "title",
        "websiteUrl",
        "repository",
        "icons",
    ):
        card[key] = REGISTRY_ENTRY[key]
    card["remotes"] = [
        {
            "type": "streamable-http",
            "url": endpoint_url(public_url),
            "supportedProtocolVersions": protocol_versions,
        }
    ]
    return card
