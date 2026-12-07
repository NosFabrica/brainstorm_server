"""Each MCP tool's `outputSchema`: the object its `structuredContent` is (ADR
public-mcp/0001 D21).

The spec says a server MUST return structured results that conform to the
schema it declared, so `tests/test_mcp_output_schemas.py` validates every
tool's real answers, in every shape it has, against these with a JSON Schema
validator, and refuses a key a schema doesn't name.

The tools' own objects are written here by hand; the parts that are a model's
dump (`json_ready`) are pydantic's serialization schema of that model, with its
`$defs` inlined and its titles, docstrings, defaults and formats left out: the
docstrings are written for this codebase, not for agents, and a reference or a
format keyword is one more thing a client's validator has to support. Only
keywords JSON Schema draft-07 and 2020-12 read alike are used, so a 2025-06-18
client (which reads draft-07) and a 2026-07-28 one (2020-12) validate the same.

Every schema is open (no `additionalProperties: false` unless the model itself
forbids extras): a client that validates must not fail a call over a key added
later. The test closes them, so a key added without its schema fails here.
"""

from typing import Any

from pydantic import BaseModel

from app.schemas.graperank_schemas import (
    BuiltinPresetTemplate,
    GrapeRankPresetParams,
    GrapeRankPresetTemplate,
)
from app.schemas.schemas import (
    AssistantTreasureMapCheck,
    ConnectionTierCounts,
    GrapeRankError,
    SubscriptionView,
    SupportEventItem,
    SupportMessageItem,
    SupportTicketItem,
    UserConnectionCounts,
)

# Left out of a model's generated schema (the module docstring says why).
_DROPPED = frozenset(
    {"title", "description", "format", "default", "examples", "readOnly"}
)


def model_schema(model: type[BaseModel], *, by_alias: bool = False) -> dict[str, Any]:
    """`model`'s JSON as `json_ready(…, by_alias=by_alias)` writes it."""
    raw = model.model_json_schema(by_alias=by_alias, mode="serialization")
    defs = raw.pop("$defs", {})
    return _inline(raw, defs)


def _inline(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [_inline(item, defs) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return _inline(defs[node["$ref"].removeprefix("#/$defs/")], defs)
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED:
            continue
        if key == "properties":
            # Property names are data: one may be called "title".
            out[key] = {name: _inline(s, defs) for name, s in value.items()}
        else:
            out[key] = _inline(value, defs)
    return out


# --- building blocks --------------------------------------------------------------


def _obj(
    properties: dict[str, Any],
    required: list[str] | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """An object; every property is required unless `required` says otherwise."""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
    }
    if description:
        schema["description"] = description
    return schema


def _array(items: dict[str, Any], description: str | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "array", "items": items}
    if description:
        schema["description"] = description
    return schema


def _or_null(schema: dict[str, Any]) -> dict[str, Any]:
    kind = schema.get("type")
    if isinstance(kind, str):
        return {**schema, "type": [kind, "null"]}
    return {"anyOf": [schema, {"type": "null"}]}


STRING: dict[str, Any] = {"type": "string"}
INTEGER: dict[str, Any] = {"type": "integer"}
BOOLEAN: dict[str, Any] = {"type": "boolean"}
NPUB: dict[str, Any] = {"type": "string", "description": "bech32 npub."}
OBSERVER: dict[str, Any] = {
    "type": "string",
    "description": "The signed-in person's npub: the web of trust ranked through.",
}
INFLUENCE: dict[str, Any] = {
    "type": ["number", "null"],
    "description": "0..1; null when the person has no score.",
}
RANK: dict[str, Any] = {"type": "integer", "description": "Influence as 0..100."}
UTC_TIME: dict[str, Any] = {
    "type": "string",
    "description": "ISO-8601 UTC, ending Z.",
}
PERSON_PROPERTIES: dict[str, Any] = {
    "npub": NPUB,
    "pubkey": {"type": "string", "description": "64-character hex pubkey."},
}
PERSON = _obj(PERSON_PROPERTIES)


def _person_and(
    properties: dict[str, Any], required: list[str] | None = None
) -> dict[str, Any]:
    """An object about one person: their npub and hex, then `properties`."""
    every = {**PERSON_PROPERTIES, **properties}
    return _obj(every, None if required is None else [*PERSON_PROPERTIES, *required])


def _variants(*branches: dict[str, Any]) -> list[dict[str, Any]]:
    """`anyOf` branches that only say which keys an answer's shape carries
    (and a discriminating `const`), the types staying in the root's
    `properties`: the form the spec recommends for composition."""
    return [
        {
            "required": branch["required"],
            **({"properties": branch["const"]} if "const" in branch else {}),
        }
        for branch in branches
    ]


# --- the graph tools --------------------------------------------------------------

TRUST = _obj(
    {
        "observer": OBSERVER,
        "results": _array(
            _person_and(
                {
                    "influence": INFLUENCE,
                    "rank": RANK,
                    "verified": {
                        "type": "boolean",
                        "description": "Above the observer's preset's line.",
                    },
                    "flagged": {
                        "type": "boolean",
                        "description": "Reported by people the observer trusts.",
                    },
                    "compromised": {
                        "type": "boolean",
                        "description": "Present, true, when the key is marked compromised.",
                    },
                    "successor": {**NPUB, "description": "The owner's new key."},
                    "replaces": {
                        **NPUB,
                        "description": "The compromised key this one replaces.",
                    },
                },
                ["influence", "rank", "verified", "flagged"],
            ),
            "One row per distinct person asked about.",
        ),
    }
)

TIER = _or_null(STRING)
SECTION_NAMES = [
    "followed_by",
    "following",
    "muted_by",
    "muting",
    "reported_by",
    "reporting",
]
SECTION = _obj(
    {
        "total": INTEGER,
        "verified": INTEGER,
        "tiers": model_schema(ConnectionTierCounts),
    }
)

PROFILE = _person_and(
    {
        "observer": OBSERVER,
        "influence": INFLUENCE,
        "rank": RANK,
        "tier": TIER,
        "flagged_by_you": BOOLEAN,
        "flagged_count": INTEGER,
        "counts": model_schema(UserConnectionCounts),
        "sections": _obj({name: SECTION for name in SECTION_NAMES}),
        "compromised": _obj(
            {"since": _or_null(UTC_TIME), "successor": _or_null(NPUB)},
            description="Present when the key is marked compromised.",
        ),
        "replaces": {**NPUB, "description": "The compromised key this one replaces."},
    },
    [
        "observer",
        "influence",
        "rank",
        "tier",
        "flagged_by_you",
        "flagged_count",
        "counts",
        "sections",
    ],
)


def connections(kinds: list[str]) -> dict[str, Any]:
    return _person_and(
        {
            "observer": OBSERVER,
            "kind": {"type": "string", "enum": kinds},
            "total": {
                "type": ["integer", "null"],
                "description": "On the first page only; null on a cursor's page.",
            },
            "items": _array(
                _person_and(
                    {
                        "influence": INFLUENCE,
                        "rank": RANK,
                        "tier": TIER,
                        "trusted_reporters": _or_null(INTEGER),
                    }
                )
            ),
            "next_cursor": {
                "type": ["string", "null"],
                "description": "Pass back as cursor for the next page; null at the end.",
            },
        }
    )


PATH = _obj(
    {
        "from": PERSON,
        "to": PERSON,
        "reachable": BOOLEAN,
        "hops": _or_null(INTEGER),
        "max_hops": INTEGER,
        "path_count": {
            "type": "integer",
            "description": "How many shortest paths; absent with only_hops.",
        },
        "example_path": _array(NPUB, "One shortest path, from first to last."),
        "connectors_by_hop": _array(
            _obj({"count": INTEGER, "shown": _array(NPUB)}),
            "The people on each hop between the two.",
        ),
    },
    ["from", "to", "reachable", "hops", "max_hops"],
)

ALERT_ROW = _person_and(
    {
        "influence": INFLUENCE,
        "rank": RANK,
        "hops": _or_null(INTEGER),
        "verified_followers": INTEGER,
        "verified_muters": INTEGER,
        "verified_reporters": INTEGER,
        "reporter_threshold": INTEGER,
    }
)
ALERTS = _obj(
    {
        "observer": OBSERVER,
        "rule": STRING,
        "direct_follows": _array(ALERT_ROW),
        "direct_follows_truncated": BOOLEAN,
        "extended_network": _array(ALERT_ROW),
        "extended_network_truncated": BOOLEAN,
    }
)

MERCHANTS = _obj(
    {
        "observer": OBSERVER,
        "topic": _or_null(STRING),
        "merchants": _array(_person_and({"rank": RANK}), "Most trusted first."),
    }
)

# --- the account tools ------------------------------------------------------------

NOTE = STRING

GRAPERANK = {
    **_obj(
        {
            "has_account": BOOLEAN,
            "assistant": {**NPUB, "description": "The person's Assistant's key."},
            "scores_ready": BOOLEAN,
            "last_calculated_at": _or_null(UTC_TIME),
            "last_requested_at": _or_null(UTC_TIME),
            "latest_run": _or_null(
                _obj(
                    {
                        "status": STRING,
                        "publishing_status": _or_null(STRING),
                        "trigger": _or_null(STRING),
                        "preset": _or_null(STRING),
                        "requested_at": UTC_TIME,
                        "updated_at": UTC_TIME,
                        "runs_ahead_in_queue": INTEGER,
                        "counts": {
                            "description": "The run's counts as the worker wrote them."
                        },
                        "error": _or_null(model_schema(GrapeRankError)),
                    }
                )
            ),
            "note": NOTE,
        },
        ["has_account", "note"],
    ),
    "anyOf": _variants(
        {
            "required": ["has_account", "note"],
            "const": {"has_account": {"const": False}},
        },
        {
            "required": [
                "has_account",
                "assistant",
                "scores_ready",
                "last_calculated_at",
                "last_requested_at",
                "latest_run",
                "note",
            ],
            "const": {"has_account": {"const": True}},
        },
    ),
}

PRESET_PARAMS = model_schema(GrapeRankPresetParams)
PRESET = _obj(
    {
        "current": {
            "type": "string",
            "enum": [p.value for p in GrapeRankPresetTemplate],
        },
        "presets": {
            "type": "object",
            "additionalProperties": PRESET_PARAMS,
            "description": "Each built-in preset's parameters, by name.",
        },
        "custom": _or_null(PRESET_PARAMS),
        "changed": _obj(
            {
                "from": {
                    "type": "string",
                    "enum": [p.value for p in GrapeRankPresetTemplate],
                },
                "to": {
                    "type": "string",
                    "enum": [p.value for p in BuiltinPresetTemplate],
                },
            },
            description="Present when set changed it.",
        ),
        "note": NOTE,
    },
    ["current", "presets", "custom"],
)

SUBSCRIPTION = model_schema(SubscriptionView)

TICKET = model_schema(SupportTicketItem)
SUPPORT = {
    **_obj(
        {
            "support_included": BOOLEAN,
            "tickets": _array(TICKET, "Newest activity first."),
            "total_tickets": _or_null(INTEGER),
            "note": NOTE,
            "ticket": TICKET,
            "messages": _array(model_schema(SupportMessageItem)),
            "events": _array(model_schema(SupportEventItem)),
        },
        [],
    ),
    "anyOf": _variants(
        {"required": ["support_included", "tickets", "total_tickets", "note"]},
        {"required": ["ticket", "messages", "events"]},
    ),
}

ASSISTANT = {
    **_obj(
        {
            "has_assistant": BOOLEAN,
            "note": NOTE,
            "assistant": PERSON,
            "duty_menu_offer": _array(
                _array(STRING), "[Treasure Map key, relay], one per duty."
            ),
            "treasure_map": model_schema(AssistantTreasureMapCheck, by_alias=True),
            "treasure_map_error": {
                "type": "string",
                "description": "Why the Treasure Map couldn't be checked.",
            },
        },
        ["has_assistant"],
    ),
    "anyOf": _variants(
        {
            "required": ["has_assistant", "note"],
            "const": {"has_assistant": {"const": False}},
        },
        {
            "required": ["has_assistant", "assistant", "duty_menu_offer"],
            "const": {"has_assistant": {"const": True}},
        },
    ),
}
