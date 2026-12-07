"""The MCP's JSON-RPC layer, by hand (ADR public-mcp/0001 D9; no `mcp` SDK).

Streamable HTTP, stateless, JSON answers: one JSON-RPC message per POST, no
session, no SSE. Dual-era (ADR D21): a request is served as MCP 2026-07-28
("modern") when its `MCP-Protocol-Version` header or its
`_meta["io.modelcontextprotocol/protocolVersion"]` names a version that isn't
one of the 2025 ones; otherwise as 2025-11-25, 2025-06-18 or 2025-03-26
("legacy", with an `initialize` handshake), with what ADR D21 lists as new for
each 2025 version (structured output from 2025-06-18, a richer serverInfo on
2025-11-25, -32022 for an unknown version).

Legacy methods: `initialize`, `ping`, `tools/list`, `tools/call`. Modern
methods: `server/discover`, `tools/list`, `tools/call`; every modern request
carries its version and capabilities in `_meta` and its method (and a tool
call's name) in `Mcp-Method` / `Mcp-Name`, and every modern result carries
`resultType` and the server's identity in `_meta`. A notification (or a
client's response) gets 202 and no body.

A tool's failure is a result with `isError: true` and a sentence saying what
to do, never a JSON-RPC error: those are for protocol faults only. Arguments
are checked against the tool's own input schema first, so a guessed name is
refused with the names it takes.
"""

import asyncio
import base64
import binascii
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from neo4j.exceptions import Neo4jError
from nostr_sdk import PublicKey
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.core.config import settings
from app.core.loggr import loggr
from app.core.search_relay import SearchRelayUnavailable
from app.neo4j_db.query_timeout import is_transaction_timeout, neo4j_query_timeout
from app.routers.mcp.metadata import server_info
from app.routers.open_ranking.availability import PovComputing
from app.services.mcp_oauth_service import McpCaller
from app.utils.datetimes import iso_utc_z
from app.utils.observer import default_observer_pubkey

logger = loggr.get_logger(__name__)

# Stateless: version and capabilities ride on every request (2026-07-28).
MODERN_PROTOCOL_VERSIONS = ("2026-07-28",)
# Negotiated by `initialize`, which echoes the client's when it is one of these.
LEGACY_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
# Every version this server speaks, newest first: `server/discover`'s
# supportedVersions and an UnsupportedProtocolVersion error's `supported`.
PROTOCOL_VERSIONS = MODERN_PROTOCOL_VERSIONS + LEGACY_PROTOCOL_VERSIONS
# Assumed for a request without the header (the transport spec's rule).
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
# The first version whose schema has a tool's outputSchema and a result's
# structuredContent (2025-03-26's has neither): versions are dates, so they
# compare as text.
STRUCTURED_OUTPUT_SINCE = "2025-06-18"
CAPABILITIES = {"tools": {"listChanged": False}}
TOOL_TIMEOUT_SECONDS = 40.0
# Neo4j stops a tool's graph reads itself after this (ADR D20): under the tool
# deadline, so the server, not only this process, gives up first.
NEO4J_QUERY_TIMEOUT_SECONDS = 35.0

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
# 2026-07-28's own codes (basic/index § Error Codes).
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022

# 2026-07-28's per-request and per-result `_meta` keys.
META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"
# How long a modern client may keep `server/discover`'s and `tools/list`'s
# answers (`ttlMs`). Both change only with a deploy; a client that meets an
# unknown tool re-fetches early (server/utilities/caching).
LIST_TTL_MS = 3_600_000
# Both name the signed-in person (the instructions their npub and Relay MCP
# URL, the graph tools' descriptions their Relay MCP URL), so neither is "public".
LIST_CACHE_SCOPE = "private"


class ToolError(Exception):
    """A tool's refusal, said so the agent can fix the call or tell the person."""


def has_structured_output(version: str) -> bool:
    return version >= STRUCTURED_OUTPUT_SINCE


def is_modern(version: str) -> bool:
    return version in MODERN_PROTOCOL_VERSIONS


@dataclass
class ToolContext:
    caller: McpCaller
    db: AsyncDBSession
    # The request's protocol version: what a tool's definition and result may carry.
    protocol_version: str = LEGACY_PROTOCOL_VERSIONS[0]

    @property
    def npub(self) -> str:
        return npub_of(self.caller.pubkey)

    @property
    def relay_url(self) -> str:
        return relay_url_for(self.caller.pubkey)

    @property
    def house_relay_url(self) -> str:
        """Brainstorm's own view on the Relay MCP. The relay knows no House: every
        read there names its lens, so this server, which does, hands it out."""
        return relay_url_for(default_observer_pubkey())


def relay_url_for(pubkey: str) -> str:
    return f"{settings.mcp_relay_url.rstrip('/')}/{npub_of(pubkey)}"


ToolRun = Callable[[dict[str, Any], ToolContext], Awaitable[Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    # Gets the context so it can name the person's own Relay MCP URL.
    description: Callable[[ToolContext], str]
    input_schema: dict[str, Any]
    run: ToolRun
    # The object the tool answers with (`structuredContent`), ADR D21.
    output_schema: dict[str, Any] | None = None
    read_only: bool = True
    idempotent: bool = True
    open_world: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def definition(self, ctx: ToolContext) -> dict[str, Any]:
        definition: dict[str, Any] = {
            "name": self.name,
            "title": self.title,
            "description": self.description(ctx),
            "inputSchema": self.input_schema,
        }
        if self.output_schema is not None and has_structured_output(
            ctx.protocol_version
        ):
            definition["outputSchema"] = self.output_schema
        definition["annotations"] = {
            "title": self.title,
            "readOnlyHint": self.read_only,
            "destructiveHint": False,
            "idempotentHint": self.idempotent,
            "openWorldHint": self.open_world,
        }
        return definition


def npub_of(pubkey: str) -> str:
    return PublicKey.parse(pubkey).to_bech32()


def instructions(ctx: ToolContext) -> str:
    return (
        f"People, trust and your Brainstorm account, as the signed-in person "
        f"({ctx.npub}). To search, count or export nostr events ranked through "
        f"you, use the Brainstorm Relay MCP at {ctx.relay_url}; if it isn't "
        "connected, tell the person to add that URL. For Brainstorm's own view "
        f"instead (the House's web of trust), use {ctx.house_relay_url}. Every search there "
        "reads through the npub in its URL or an observer: in the query; it has no "
        "default.\n\n"
        "Graph answers (brainstorm_*) rank through the signed-in person's web of "
        "trust: influence is 0..1 and rank is influence as 0..100. Account tools "
        "(my_*) read the person's own Brainstorm account; only my_preset can "
        "change anything, and only when asked to. Nothing here publishes or "
        f"signs. Each person may make {settings.mcp_rate_limit_per_minute} "
        "requests a minute, shared by every app connected as them; a refused "
        "call says how long to wait."
    )


# --- argument checking --------------------------------------------------------


def _names(names: list[str]) -> str:
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def args_problem(tool: str, schema: dict[str, Any], args: Any) -> str | None:
    """Why `args` don't fit `schema`, said so the agent can fix the call; None
    when they fit. An argument sent as null counts as not given."""
    props: dict[str, Any] = schema.get("properties", {})
    takes = f"It takes {_names(list(props))}." if props else "It takes no arguments."
    if not isinstance(args, dict):
        return f"{tool}'s arguments are an object of named values. {takes}"
    given = {k: v for k, v in args.items() if v is not None}
    unknown = [k for k in given if k not in props]
    if unknown:
        return f"{tool} doesn't take {_names(unknown)}. {takes}"
    missing = [k for k in schema.get("required", []) if k not in given]
    if missing:
        return f"{tool} needs {_names(missing)}. {takes}"
    for name, value in given.items():
        problem = _value_problem(name, props[name], value)
        if problem:
            return f"{tool}: {problem}."
    return None


def _without_blank_optionals(schema: dict[str, Any], args: Any) -> Any:
    """`args` without the optional ones sent as empty or blank text: an agent
    that fills every field it sees (`cursor: ""`, `pubkey: ""`) means "not
    given", as null does. A required one stays, for its own refusal."""
    if not isinstance(args, dict):
        return args
    required = set(schema.get("required", []))
    return {
        k: v
        for k, v in args.items()
        if k in required or not (isinstance(v, str) and not v.strip())
    }


def _value_problem(path: str, s: dict[str, Any], v: Any) -> str | None:
    kind = s.get("type")
    if kind == "string":
        if not isinstance(v, str):
            return f"{path} is text"
        if "maxLength" in s and len(v) > s["maxLength"]:
            return f"{path} is at most {s['maxLength']} characters"
        if "minLength" in s and len(v) < s["minLength"]:
            return f"{path} is at least {s['minLength']} characters"
    elif kind == "integer":
        if isinstance(v, bool) or not isinstance(v, int):
            return f"{path} is a whole number"
    elif kind == "boolean":
        if not isinstance(v, bool):
            return f"{path} is true or false"
    elif kind == "array":
        if not isinstance(v, list):
            return f"{path} is a list"
        if "minItems" in s and len(v) < s["minItems"]:
            return f"{path} has at least {s['minItems']} item(s)"
        if "maxItems" in s and len(v) > s["maxItems"]:
            return f"{path} has at most {s['maxItems']} items"
        for i, item in enumerate(v):
            problem = _value_problem(f"{path}[{i}]", s.get("items", {}), item)
            if problem:
                return problem
    if "enum" in s and v not in s["enum"]:
        return f"{path} is one of {_names([str(e) for e in s['enum']])}"
    if isinstance(v, int) and not isinstance(v, bool):
        if "minimum" in s and v < s["minimum"]:
            return f"{path} is {s['minimum']} or more"
        if "maximum" in s and v > s["maximum"]:
            return f"{path} is at most {s['maximum']}"
    return None


# --- results ------------------------------------------------------------------


def text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    return result


def error_text(exc: BaseException) -> str:
    """The sentence an agent gets for a service's failure. A 4xx's detail is
    written for people; a 500's may carry internals, so it is never shown."""
    if isinstance(exc, ToolError):
        return str(exc)
    if isinstance(exc, PovComputing):
        return (
            "Your scores are still being computed; try again in a few minutes. "
            "my_graperank shows the run's progress."
        )
    if isinstance(exc, SearchRelayUnavailable):
        return "Brainstorm's search relay is unavailable right now; try again later."
    if isinstance(exc, HTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else None
        if exc.status_code < 500 or exc.status_code in (502, 503, 504):
            if detail:
                return detail
    return "Brainstorm couldn't answer that just now; try again in a minute."


async def call_tool(
    tools: dict[str, Tool], name: str, args: Any, ctx: ToolContext
) -> dict[str, Any]:
    tool = tools.get(name)
    if tool is None:
        if name.startswith("events_"):
            return text_result(
                f"{name} is a tool of the Brainstorm Relay MCP, not this server: "
                f"use the Brainstorm Relay MCP at {ctx.relay_url} (add that URL if "
                "it isn't connected).",
                is_error=True,
            )
        return text_result(
            f"This server has no tool {name}. Its tools: {_names(sorted(tools))}.",
            is_error=True,
        )
    args = _without_blank_optionals(tool.input_schema, args)
    problem = args_problem(name, tool.input_schema, args if args is not None else {})
    if problem:
        return text_result(problem, is_error=True)
    given = {k: v for k, v in (args or {}).items() if v is not None}
    too_long = text_result(
        f"{name} took too long to answer; try again with a narrower question.",
        is_error=True,
    )
    try:
        with neo4j_query_timeout(NEO4J_QUERY_TIMEOUT_SECONDS):
            answer = await asyncio.wait_for(tool.run(given, ctx), TOOL_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning("mcp tool %s timed out grant_id=%s", name, ctx.caller.grant_id)
        return too_long
    except Neo4jError as e:
        if not is_transaction_timeout(e):
            logger.exception("mcp tool %s failed", name)
            return text_result(error_text(e), is_error=True)
        logger.warning("mcp tool %s: Neo4j stopped a read for its timeout", name)
        return too_long
    except (ToolError, PovComputing, SearchRelayUnavailable, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code >= 500:
            logger.warning("mcp tool %s failed: %s", name, e.status_code)
        return text_result(error_text(e), is_error=True)
    except Exception:
        logger.exception("mcp tool %s failed", name)
        return text_result(error_text(Exception()), is_error=True)
    if isinstance(answer, str):
        return text_result(answer)
    return answer_result(answer, ctx)


def answer_result(answer: Any, ctx: ToolContext) -> dict[str, Any]:
    """A tool's answer as its result: the JSON as text, as every version reads
    it, and, where the version has it, the same object as `structuredContent`
    (the spec: a tool returning structured content SHOULD also return it as
    text). Parsed back from the text, so the two are the same JSON, datetimes
    and all."""
    text = _json(answer)
    result = text_result(text)
    if has_structured_output(ctx.protocol_version):
        result["structuredContent"] = json.loads(text)
    return result


def _json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), default=_json_default
    )


def _json_default(value: Any) -> Any:
    """Every datetime in an answer is ISO-8601 UTC with Z, to the second (as
    Connected apps'): naive is UTC by the columns' convention, an aware one
    (production's timestamptz drift) is converted."""
    if isinstance(value, datetime):
        return iso_utc_z(value)
    return str(value)


def json_ready(model: BaseModel, **dump: Any) -> Any:
    """A model as JSON, pydantic's own JSON form for everything but a field
    that is a datetime, which is `iso_utc_z`'s: pydantic writes a naive one
    without Z and an aware one with +00:00. A field with its own serializer
    (a billing date Flash named as a day stays that day) keeps it."""
    return _datetimes_as_utc(
        model.model_dump(mode="python", **dump), model.model_dump(mode="json", **dump)
    )


def _datetimes_as_utc(python: Any, as_json: Any) -> Any:
    if isinstance(python, datetime):
        return iso_utc_z(python)
    if isinstance(python, dict) and isinstance(as_json, dict):
        return {k: _datetimes_as_utc(python.get(k), v) for k, v in as_json.items()}
    if (
        isinstance(python, (list, tuple))
        and isinstance(as_json, list)
        and len(python) == len(as_json)
    ):
        return [_datetimes_as_utc(p, j) for p, j in zip(python, as_json)]
    return as_json


# --- messages -----------------------------------------------------------------


def rpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def rpc_error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": error}


def check_message(message: Any) -> dict[str, Any] | None:
    """A JSON-RPC error for a message that isn't one we can take; None if fine."""
    if isinstance(message, list):
        return rpc_error(
            None,
            INVALID_REQUEST,
            "Send one JSON-RPC message per request; batches are not supported.",
        )
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return rpc_error(None, INVALID_REQUEST, "Not a JSON-RPC 2.0 message.")
    msg_id = message.get("id")
    if "id" in message and (
        isinstance(msg_id, bool) or not isinstance(msg_id, (str, int))
    ):
        return rpc_error(None, INVALID_REQUEST, "id is a string or a number.")
    if "method" not in message:
        if "result" in message or "error" in message:
            return None  # a client's response: nothing to say
        return rpc_error(msg_id, INVALID_REQUEST, "A request names a method.")
    if not isinstance(message["method"], str):
        return rpc_error(msg_id, INVALID_REQUEST, "method is a string.")
    params = message.get("params")
    if params is not None and not isinstance(params, dict):
        return rpc_error(msg_id, INVALID_PARAMS, "params is an object.")
    return None


def needs_answer(message: dict[str, Any]) -> bool:
    """A request (method and id) gets an answer; notifications and responses get 202."""
    return "method" in message and "id" in message


# --- the protocol version of a request (ADR D21) -------------------------------


@dataclass(frozen=True)
class Negotiated:
    """The version a message is served as, or, in `refusal`, the JSON-RPC error
    that answers it, with its HTTP status (always 400)."""

    version: str
    refusal: dict[str, Any] | None = None


def negotiate(message: dict[str, Any], headers: Mapping[str, str]) -> Negotiated:
    """Which era and version `message` is served as (`headers` read without
    regard to case, as Starlette's are).

    Modern when the `MCP-Protocol-Version` header names 2026-07-28, or the
    request's `_meta` names a version that isn't a 2025 one; a modern request
    must then carry what that revision requires: `_meta` with its version and
    capabilities (else -32602), a version this server speaks (else -32022), the
    version header matching it, and `Mcp-Method` (and, for `tools/call`,
    `Mcp-Name`) matching the body (else -32020; transports/streamable-http §
    Server Validation). Anything else is legacy: the header's version, or
    2025-03-26 without one, served as ADR D21 says each 2025 version is. An unknown version header
    is refused in either era with the supported versions."""
    msg_id = message.get("id")
    header = headers.get("mcp-protocol-version")
    meta = _request_meta(message)
    claimed = meta.get(META_PROTOCOL_VERSION) if meta is not None else None
    if header is not None and header not in PROTOCOL_VERSIONS:
        return _unsupported(msg_id, header)
    modern = header in MODERN_PROTOCOL_VERSIONS or (
        isinstance(claimed, str) and claimed not in LEGACY_PROTOCOL_VERSIONS
    )
    if not modern:
        return Negotiated(header or DEFAULT_PROTOCOL_VERSION)
    answered = header or (claimed if claimed in PROTOCOL_VERSIONS else None)
    answered = answered or MODERN_PROTOCOL_VERSIONS[0]
    if not needs_answer(message):
        # 2026-07-28 defines no client notification over HTTP, nor headers for one.
        return Negotiated(answered)
    if (
        meta is None
        or not isinstance(claimed, str)
        or not isinstance(meta.get(META_CLIENT_CAPABILITIES), dict)
    ):
        return Negotiated(
            answered,
            rpc_error(
                msg_id,
                INVALID_PARAMS,
                f"An MCP {MODERN_PROTOCOL_VERSIONS[0]} request carries params._meta "
                f"with {META_PROTOCOL_VERSION} and {META_CLIENT_CAPABILITIES}.",
            ),
        )
    if claimed not in PROTOCOL_VERSIONS:
        return _unsupported(msg_id, claimed)
    method = message["method"]
    mismatch = _header_mismatch(
        "MCP-Protocol-Version", header, claimed
    ) or _header_mismatch("Mcp-Method", headers.get("mcp-method"), method)
    if mismatch is None and method == "tools/call":
        name = (message.get("params") or {}).get("name")
        try:
            sent = _header_text(headers.get("mcp-name"))
        except ValueError as e:
            mismatch = f"Header mismatch: the Mcp-Name header {e}."
        else:
            mismatch = _header_mismatch("Mcp-Name", sent, name)
    if mismatch is not None:
        return Negotiated(answered, rpc_error(msg_id, HEADER_MISMATCH, mismatch))
    return Negotiated(claimed)


def _request_meta(message: dict[str, Any]) -> dict[str, Any] | None:
    params = message.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    return meta if isinstance(meta, dict) else None


def _unsupported(msg_id: Any, requested: Any) -> Negotiated:
    return Negotiated(
        PROTOCOL_VERSIONS[0],
        rpc_error(
            msg_id,
            UNSUPPORTED_PROTOCOL_VERSION,
            f"Unsupported protocol version: this server speaks MCP "
            f"{', '.join(PROTOCOL_VERSIONS)}.",
            {"supported": list(PROTOCOL_VERSIONS), "requested": requested},
        ),
    )


def _header_mismatch(name: str, header: str | None, body: Any) -> str | None:
    if header is None:
        return f"Header mismatch: the {name} header is required."
    if header != body:
        return (
            f"Header mismatch: {name} header value {header!r} does not match "
            f"body value {body!r}."
        )
    return None


def _header_text(value: str | None) -> str | None:
    """A header's value as the body would have it: a `=?base64?…?=` one
    decoded (transports/streamable-http § Value Encoding). ValueError for a
    character a header may not carry or a sentinel that doesn't decode."""
    if value is None:
        return None
    if any(not (c == "\t" or " " <= c <= "~") for c in value):
        raise ValueError("carries a character a header may not")
    if value.startswith("=?base64?") and value.endswith("?=") and len(value) >= 11:
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            raise ValueError("is not valid base64 of UTF-8 text")
    return value


def for_version(answer: dict[str, Any], version: str) -> dict[str, Any]:
    """A modern result says it is complete and who answered it (basic/index:
    `resultType` MUST, `_meta` serverInfo SHOULD); a legacy one is unchanged."""
    result = answer.get("result")
    if is_modern(version) and isinstance(result, dict):
        result.setdefault("resultType", "complete")
        result["_meta"] = {
            **result.get("_meta", {}),
            META_SERVER_INFO: server_info(version),
        }
    return answer


async def handle_request(
    message: dict[str, Any], ctx: ToolContext, tools: dict[str, Tool]
) -> dict[str, Any]:
    """The answer to a request in its era (`ctx.protocol_version`). Modern ones
    have no `initialize` or `ping` (removed in 2026-07-28) and have
    `server/discover`; legacy ones the reverse."""
    msg_id, method = message["id"], message["method"]
    params: dict[str, Any] = message.get("params") or {}
    modern = is_modern(ctx.protocol_version)
    if method == "server/discover" and modern:
        # Where 2026-07-28 puts what `initialize` answered: the instructions too.
        return rpc_result(
            msg_id,
            {
                "supportedVersions": list(PROTOCOL_VERSIONS),
                "capabilities": CAPABILITIES,
                "instructions": instructions(ctx),
                "ttlMs": LIST_TTL_MS,
                "cacheScope": LIST_CACHE_SCOPE,
            },
        )
    if method == "initialize" and not modern:
        asked = params.get("protocolVersion")
        version = (
            asked if asked in LEGACY_PROTOCOL_VERSIONS else LEGACY_PROTOCOL_VERSIONS[0]
        )
        return rpc_result(
            msg_id,
            {
                "protocolVersion": version,
                "capabilities": CAPABILITIES,
                "serverInfo": server_info(version),
                "instructions": instructions(ctx),
            },
        )
    if method == "ping" and not modern:
        return rpc_result(msg_id, {})
    if method == "tools/list":
        # In TOOLS' order, the same on every call (server/tools: SHOULD).
        listing: dict[str, Any] = {
            "tools": [tool.definition(ctx) for tool in tools.values()]
        }
        if modern:
            listing.update(ttlMs=LIST_TTL_MS, cacheScope=LIST_CACHE_SCOPE)
        return rpc_result(msg_id, listing)
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return rpc_error(msg_id, INVALID_PARAMS, "tools/call names a tool.")
        return rpc_result(
            msg_id, await call_tool(tools, name, params.get("arguments"), ctx)
        )
    return rpc_error(msg_id, METHOD_NOT_FOUND, f"This server has no method {method}.")
