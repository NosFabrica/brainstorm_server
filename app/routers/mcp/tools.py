"""The Brainstorm MCP's v1 tools, over the services the HTTP routes already use.

Graph tools (`brainstorm_*`) rank through the signed-in person: their saved
preset's cutoffs and their own GrapeRank scores, never a client-chosen
observer. Account tools (`my_*`) read the person's own account; `my_preset` is
the one that can write, and only among the built-in presets.

Every answer is bounded by the tool's own limits. Pubkeys go in as hex or npub
and come back as both. Nothing here publishes, signs, starts a run or touches
sessions, passkeys, admin or billing writes (ADR public-mcp/0001 D9).
"""

import asyncio
import json
from typing import Any

from fastapi import HTTPException
from fastapi_pagination import Params

from app.core.config import settings
from app.core.search_relay import SearchRelayUnavailable
from app.repos.brainstorm_nsec import (
    brainstorm_nsec_exists_by_pubkey_on_db,
    get_graperank_preset_by_pubkey_on_db,
    get_pov_availability_fields_on_db,
    set_graperank_preset_by_pubkey_on_db,
)
from app.repos.brainstorm_request_repo import any_request_in_pipeline_for_pubkey_on_db
from app.routers.mcp import output_schemas as out
from app.routers.mcp.protocol import Tool, ToolContext, ToolError, json_ready, npub_of
from app.routers.open_ranking.recommend import _topic_terms, trusted_merchants
from app.services import graph_service, network_alerts_service
from app.services.compromised_service import check_compromised
from app.services.duty_menu_service import read_assistant_duty_menu_offer
from app.services.graperank_preset_service import (
    list_graperank_presets,
    normalize_preset,
)
from app.services.self_map_service import read_assistant_treasure_map
from app.services.subscription_view_service import read_subscription_view
from app.services.support_entitlement import is_entitled_to_support
from app.services.support_service import get_support_state, get_thread
from app.services.user_service import (
    get_own_latest_graperank,
    get_trust_signals,
    get_user_connections,
    get_user_history_data,
    get_user_overview,
    get_user_stats,
)
from app.services.verified_cutoffs import (
    VerifiedCutoffs,
    cutoffs_for_saved_preset,
    resolve_verified_cutoffs,
)
from app.utils.nostr import to_hex_pubkey
from app.utils.observer import default_observer_pubkey

MAX_TRUST_PUBKEYS = 200
MAX_CONNECTIONS = 100
MAX_ALERTS = 100
MAX_MERCHANTS = 50
MAX_PATH_HOPS = 30
PATH_LAYER_SHOWN = 20
SUPPORT_PAGE_SIZE = 20
MAX_TICKET_ID = 2**31 - 1
BUILTIN_PRESETS = ["DEFAULT", "PERMISSIVE", "RESTRICTIVE"]
CONNECTION_KINDS = [
    "followed_by",
    "following",
    "muted_by",
    "muting",
    "reported_by",
    "reporting",
    "flagged",
]
TIERS = [
    "high",
    "medium_high",
    "medium",
    "medium_low",
    "low",
    "low_and_reported_by_2_or_more_trusted_pubkeys",
]

PUBKEY_SCHEMA = {
    "type": "string",
    "maxLength": 200,
    "description": "A person: npub or 64-character hex pubkey.",
}


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


def _pubkey(value: str, name: str) -> str:
    try:
        return to_hex_pubkey(value.strip().removeprefix("nostr:"))
    except ValueError:
        raise ToolError(
            f"{name} is not an npub or a 64-character hex pubkey: {value!r}."
        )


def _person(pubkey: str) -> dict[str, str]:
    return {"npub": npub_of(pubkey), "pubkey": pubkey}


def _rank(influence: float | None) -> int:
    return round((influence or 0.0) * 100)


def _relay_hint(ctx: ToolContext) -> str:
    return (
        f" Events (notes, posts, lists, search): use the Brainstorm Relay MCP at "
        f"{ctx.relay_url}."
    )


async def _require_scores(ctx: ToolContext) -> None:
    """The person's own scores exist, or a refusal saying how to get them.
    Read with the grant (`ctx.caller.account`) when it was."""
    pubkey = ctx.caller.pubkey
    if pubkey == default_observer_pubkey():
        return
    account = ctx.caller.account
    if account is not None:
        exists, ready = account.exists, account.scores_ready
    else:
        exists, ready = await get_pov_availability_fields_on_db(ctx.db, pubkey)
    if ready:
        return
    if exists and await any_request_in_pipeline_for_pubkey_on_db(ctx.db, pubkey):
        raise ToolError(
            "Your scores are still being computed; try again in a few minutes. "
            "my_graperank shows the run's progress."
        )
    raise ToolError(
        "Brainstorm hasn't computed your web of trust yet, so there are no scores "
        f"to rank through. Sign in at {settings.frontend_url} and start a "
        "GrapeRank run, then try again."
    )


async def _cutoffs(ctx: ToolContext) -> VerifiedCutoffs:
    """The person's preset cutoffs (their saved preset came with the grant; a
    built-in one's row is cached), then the session's transaction is ended:
    what follows is Neo4j, and a pooled connection mustn't wait on it."""
    account = ctx.caller.account
    if account is None:
        cutoffs = await resolve_verified_cutoffs(ctx.db, ctx.caller.pubkey)
    else:
        cutoffs = await cutoffs_for_saved_preset(
            ctx.db, ctx.caller.pubkey, account.graperank_preset
        )
    await ctx.db.commit()
    return cutoffs


# --- brainstorm_trust -----------------------------------------------------------


async def _trust(args: dict[str, Any], ctx: ToolContext) -> Any:
    pubkeys = list(
        dict.fromkeys(
            _pubkey(p, f"pubkeys[{i}]") for i, p in enumerate(args["pubkeys"])
        )
    )
    await _require_scores(ctx)
    cutoffs = await _cutoffs(ctx)
    signals, compromised = await asyncio.gather(
        get_trust_signals(
            pubkeys,
            ctx.caller.pubkey,
            verified_line=cutoffs.verified_line,
            reporter_cutoff=cutoffs.reporter,
        ),
        check_compromised(pubkeys),
    )
    marked = {c.pubkey: c for c in compromised}
    results = []
    for s in signals:
        row: dict[str, Any] = {
            **_person(s.pubkey),
            "influence": s.influence,
            "rank": _rank(s.influence),
            "verified": s.verified,
            "flagged": s.flagged,
        }
        status = marked.get(s.pubkey)
        if status is not None and status.compromised:
            row["compromised"] = True
            if status.successor_pubkey:
                row["successor"] = npub_of(status.successor_pubkey)
        if status is not None and status.replaces is not None:
            row["replaces"] = npub_of(status.replaces.pubkey)
        results.append(row)
    return {"observer": ctx.npub, "results": results}


# --- brainstorm_profile ---------------------------------------------------------


async def _profile(args: dict[str, Any], ctx: ToolContext) -> Any:
    subject = (
        _pubkey(args["pubkey"], "pubkey") if "pubkey" in args else ctx.caller.pubkey
    )
    await _require_scores(ctx)
    observer = ctx.caller.pubkey
    cutoffs = await _cutoffs(ctx)
    overview, stats, compromised = await asyncio.gather(
        get_user_overview(
            subject,
            verified_line=cutoffs.verified_line,
            reporter_cutoff=cutoffs.reporter,
            observer=observer,
        ),
        get_user_stats(subject, cutoffs, observer),
        check_compromised([subject]),
    )
    sections = {
        name: {
            "total": section.total,
            "verified": section.verified,
            "tiers": section.tier_counts.model_dump(),
        }
        for name, section in stats
    }
    answer: dict[str, Any] = {
        **_person(subject),
        "observer": ctx.npub,
        "influence": overview.influence,
        "rank": _rank(overview.influence),
        "tier": overview.tier,
        "flagged_by_you": overview.flagged_by_observer,
        "flagged_count": overview.flagged_count,
        "counts": overview.counts.model_dump(),
        "sections": sections,
    }
    status = compromised[0]
    if status.compromised:
        answer["compromised"] = {
            "since": status.since,
            "successor": (
                npub_of(status.successor_pubkey) if status.successor_pubkey else None
            ),
        }
    if status.replaces is not None:
        answer["replaces"] = npub_of(status.replaces.pubkey)
    return answer


# --- brainstorm_connections -----------------------------------------------------


async def _connections(args: dict[str, Any], ctx: ToolContext) -> Any:
    subject = (
        _pubkey(args["pubkey"], "pubkey") if "pubkey" in args else ctx.caller.pubkey
    )
    await _require_scores(ctx)
    cutoffs = await _cutoffs(ctx)
    cursor = args.get("cursor")
    page = await get_user_connections(
        pubkey=subject,
        cutoffs=cutoffs,
        observer=ctx.caller.pubkey,
        kind=args["kind"],
        limit=args.get("limit", 25),
        cursor=cursor,
        order=args.get("order", "desc"),
        tier=args.get("tier"),
        verified_only=args.get("verified_only", False),
        with_total=cursor is None,
    )
    return {
        **_person(subject),
        "observer": ctx.npub,
        "kind": args["kind"],
        "total": page.total,
        "items": [
            {
                **_person(item.pubkey),
                "influence": item.influence,
                "rank": _rank(item.influence),
                "tier": item.tier,
                "trusted_reporters": item.trusted_reporters,
            }
            for item in page.items
        ],
        "next_cursor": page.next_cursor,
    }


# --- brainstorm_path ------------------------------------------------------------


def _example_path(layers: list[list[str]], links: list[list[list[int]]]) -> list[str]:
    """One shortest path through the network: first of each layer it can reach."""
    if not layers:
        return []
    path, j = [layers[0][0]], 0
    for i in range(len(links)):
        j = links[i][j][0]
        path.append(layers[i + 1][j])
    return path


async def _path(args: dict[str, Any], ctx: ToolContext) -> Any:
    source = _pubkey(args["from"], "from") if "from" in args else ctx.caller.pubkey
    target = _pubkey(args["to"], "to")
    max_hops = args.get("max_hops", 8)
    if args.get("only_hops"):
        data = await graph_service.get_follow_hops(source, target, max_hops)
    else:
        data = await graph_service.get_shortest_follow_path(source, target, max_hops)
    answer: dict[str, Any] = {
        "from": _person(source),
        "to": _person(target),
        "reachable": data.reachable,
        "hops": data.hops,
        "max_hops": data.max_hops,
    }
    if data.path_count is not None:
        answer["path_count"] = data.path_count
    if data.layers:
        middle = _example_path(data.layers, data.links)
        answer["example_path"] = [npub_of(pk) for pk in [source, *middle, target]]
        answer["connectors_by_hop"] = [
            {
                "count": len(layer),
                "shown": [npub_of(pk) for pk in layer[:PATH_LAYER_SHOWN]],
            }
            for layer in data.layers
        ]
    elif data.reachable and data.hops == 1:
        answer["example_path"] = [npub_of(source), npub_of(target)]
    return answer


# --- brainstorm_alerts ----------------------------------------------------------


async def _alerts(args: dict[str, Any], ctx: ToolContext) -> Any:
    await _require_scores(ctx)
    cutoffs = await _cutoffs(ctx)
    data = await network_alerts_service.get_network_alerts_for_observer(
        observer=ctx.caller.pubkey, cutoffs=cutoffs, limit=args.get("limit", 25)
    )

    def rows(items: list) -> list[dict[str, Any]]:
        return [
            {
                **_person(item.pubkey),
                "influence": item.influence,
                "rank": _rank(item.influence),
                "hops": item.hops,
                "verified_followers": item.verified_follower_count,
                "verified_muters": item.verified_muter_count,
                "verified_reporters": item.verified_reporter_count,
                "reporter_threshold": item.reporter_threshold,
            }
            for item in items
        ]

    return {
        "observer": ctx.npub,
        "rule": (
            "Flagged when verified reporters reach 4 + one per 500 verified "
            "followers (reporter_threshold)."
        ),
        "direct_follows": rows(data.direct_follows),
        "direct_follows_truncated": data.direct_follows_truncated,
        "extended_network": rows(data.extended_network),
        "extended_network_truncated": data.extended_network_truncated,
    }


# --- brainstorm_merchants -------------------------------------------------------


async def _merchants(args: dict[str, Any], ctx: ToolContext) -> Any:
    topic = _topic_terms(args["topic"]) if args.get("topic") else ""
    await _require_scores(ctx)
    try:
        results = await trusted_merchants(
            ctx.caller.pubkey, topic, args.get("limit", 20)
        )
    except SearchRelayUnavailable:
        raise ToolError(
            "Brainstorm's search relay is unavailable right now; try again later."
        )
    return {
        "observer": ctx.npub,
        "topic": topic or None,
        "merchants": [
            {**_person(r.pubkey), "rank": round(r.rank * 100)} for r in results
        ],
    }


# --- my_graperank ---------------------------------------------------------------


async def _my_graperank(args: dict[str, Any], ctx: ToolContext) -> Any:
    pubkey = ctx.caller.pubkey
    if not await brainstorm_nsec_exists_by_pubkey_on_db(ctx.db, pubkey):
        return {
            "has_account": False,
            "note": f"No Brainstorm account yet: sign in at {settings.frontend_url}.",
        }
    history = await get_user_history_data(ctx.db, pubkey)
    latest = await get_own_latest_graperank(ctx.db, pubkey)
    run: dict[str, Any] | None = None
    if latest is not None:
        counts: Any = latest.count_values
        try:
            counts = json.loads(counts) if counts else None
        except ValueError:
            pass
        run = {
            "status": latest.status,
            "publishing_status": latest.ta_status,
            "trigger": latest.trigger_source,
            "preset": latest.graperank_preset_used,
            "requested_at": latest.created_at,
            "updated_at": latest.updated_at,
            "runs_ahead_in_queue": latest.how_many_others_with_priority,
            "counts": counts,
            "error": latest.error.model_dump() if latest.error else None,
        }
    return {
        "has_account": True,
        "assistant": npub_of(history.ta_pubkey),
        "scores_ready": history.last_time_calculated_graperank is not None,
        "last_calculated_at": history.last_time_calculated_graperank,
        "last_requested_at": history.last_time_triggered_graperank,
        "latest_run": run,
        "note": f"Runs are started from {settings.frontend_url}, not from here.",
    }


# --- my_preset ------------------------------------------------------------------


async def _my_preset(args: dict[str, Any], ctx: ToolContext) -> Any:
    pubkey = ctx.caller.pubkey
    changed = None
    if "set" in args:
        if not await brainstorm_nsec_exists_by_pubkey_on_db(ctx.db, pubkey):
            raise ToolError(
                f"No Brainstorm account yet: sign in at {settings.frontend_url} first."
            )
        before = normalize_preset(
            await get_graperank_preset_by_pubkey_on_db(ctx.db, pubkey)
        )
        await set_graperank_preset_by_pubkey_on_db(ctx.db, pubkey, args["set"])
        # Committed before the answer says it changed (services/CLAUDE.md Transactions).
        await ctx.db.commit()
        changed = {"from": before.value, "to": args["set"]}
    current = normalize_preset(
        await get_graperank_preset_by_pubkey_on_db(ctx.db, pubkey)
    )
    presets = await list_graperank_presets(ctx.db, pubkey)
    answer: dict[str, Any] = {
        "current": current.value,
        "presets": {p.id.value: p.params.model_dump() for p in presets.presets},
        "custom": presets.custom.params.model_dump() if presets.custom else None,
    }
    if changed is not None:
        answer["changed"] = changed
        answer["note"] = (
            "Verified counts and tiers follow the new preset now; your scores "
            "follow it from your next GrapeRank run."
        )
    return answer


# --- my_subscription ------------------------------------------------------------


async def _my_subscription(args: dict[str, Any], ctx: ToolContext) -> Any:
    view = await read_subscription_view(ctx.db, ctx.caller.pubkey)
    return json_ready(view)


# --- my_support -----------------------------------------------------------------


async def _my_support(args: dict[str, Any], ctx: ToolContext) -> Any:
    pubkey = ctx.caller.pubkey
    if "ticket" in args:
        thread = await get_thread(ctx.db, args["ticket"], pubkey=pubkey)
        return {
            "ticket": json_ready(thread.ticket),
            "messages": [json_ready(m) for m in thread.messages],
            "events": [json_ready(e) for e in thread.events],
        }
    included = await is_entitled_to_support(ctx.db, pubkey)
    state = await get_support_state(
        ctx.db,
        pubkey,
        Params(page=1, size=SUPPORT_PAGE_SIZE),
        support_included=included,
    )
    return {
        "support_included": state.support_included,
        "tickets": [json_ready(t) for t in state.tickets.items],
        "total_tickets": state.tickets.total,
        "note": f"Tickets are filed and answered at {settings.frontend_url}.",
    }


# --- my_assistant ---------------------------------------------------------------


async def _my_assistant(args: dict[str, Any], ctx: ToolContext) -> Any:
    pubkey = ctx.caller.pubkey
    if not await brainstorm_nsec_exists_by_pubkey_on_db(ctx.db, pubkey):
        return {
            "has_assistant": False,
            "note": f"No Brainstorm Assistant yet: set one up at {settings.frontend_url}.",
        }
    offer = await read_assistant_duty_menu_offer(ctx.db, pubkey)
    answer: dict[str, Any] = {
        "has_assistant": True,
        "assistant": _person(offer.assistant),
        "duty_menu_offer": offer.rows,
    }
    try:
        check = await read_assistant_treasure_map(ctx.db, pubkey)
    except HTTPException as e:
        answer["treasure_map_error"] = (
            e.detail
            if isinstance(e.detail, str) and e.status_code != 500
            else "The Treasure Map couldn't be checked just now."
        )
    else:
        answer["treasure_map"] = json_ready(check, by_alias=True)
    return answer


def _pubkey_list_schema() -> dict:
    return {
        "type": "array",
        "items": PUBKEY_SCHEMA,
        "minItems": 1,
        "maxItems": MAX_TRUST_PUBKEYS,
        "description": f"People to check, npub or hex; 1 to {MAX_TRUST_PUBKEYS}.",
    }


TOOLS: list[Tool] = [
    Tool(
        name="brainstorm_trust",
        title="Trust in people",
        description=lambda ctx: (
            "How much the signed-in person's web of trust trusts each of these "
            "people: influence (0..1), rank (0..100), verified (above their "
            "preset's line), flagged (reported by people they trust), and "
            "whether the key is marked compromised." + _relay_hint(ctx)
        ),
        input_schema=_schema({"pubkeys": _pubkey_list_schema()}, ["pubkeys"]),
        output_schema=out.TRUST,
        run=_trust,
    ),
    Tool(
        name="brainstorm_profile",
        title="A person's standing",
        description=lambda ctx: (
            "One person's standing in the signed-in person's web of trust: rank, "
            "tier, whether they are flagged, follower/muter/reporter counts with "
            "how many are verified, and compromised-key status. Leave pubkey out "
            "for the signed-in person." + _relay_hint(ctx)
        ),
        input_schema=_schema({"pubkey": PUBKEY_SCHEMA}),
        output_schema=out.PROFILE,
        run=_profile,
    ),
    Tool(
        name="brainstorm_connections",
        title="Followers, follows, mutes, reports",
        description=lambda ctx: (
            "A page of one person's connections of one kind, most trusted first "
            "by the signed-in person's ranking: who follows, mutes or reports "
            "them, whom they follow, mute or report, or the flagged ones. Pass "
            "next_cursor back as cursor for the next page." + _relay_hint(ctx)
        ),
        input_schema=_schema(
            {
                "pubkey": PUBKEY_SCHEMA,
                "kind": {"type": "string", "enum": CONNECTION_KINDS},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_CONNECTIONS,
                    "description": "Rows per page (default 25).",
                },
                "cursor": {"type": "string", "maxLength": 500},
                "order": {"type": "string", "enum": ["desc", "asc"]},
                "tier": {"type": "string", "enum": TIERS},
                "verified_only": {"type": "boolean"},
            },
            ["kind"],
        ),
        output_schema=out.connections(CONNECTION_KINDS),
        run=_connections,
    ),
    Tool(
        name="brainstorm_path",
        title="Follow path between two people",
        description=lambda ctx: (
            "The shortest follow path from one person to another: whether they "
            "are reachable, in how many hops, how many shortest paths there are, "
            "one example path and the people on each hop. from defaults to the "
            "signed-in person. only_hops answers faster with just the hop count."
            + _relay_hint(ctx)
        ),
        input_schema=_schema(
            {
                "to": PUBKEY_SCHEMA,
                "from": PUBKEY_SCHEMA,
                "max_hops": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_PATH_HOPS,
                    "description": "Give up beyond this many hops (default 8).",
                },
                "only_hops": {"type": "boolean"},
            },
            ["to"],
        ),
        output_schema=out.PATH,
        run=_path,
    ),
    Tool(
        name="brainstorm_alerts",
        title="Network alerts",
        description=lambda ctx: (
            "People in the signed-in person's network who carry more verified "
            "reports than their reach justifies: those they follow directly, and "
            "those their trusted network vouches for." + _relay_hint(ctx)
        ),
        input_schema=_schema(
            {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_ALERTS,
                    "description": "Rows per section (default 25).",
                }
            }
        ),
        output_schema=out.ALERTS,
        run=_alerts,
    ),
    Tool(
        name="brainstorm_merchants",
        title="Trusted merchants",
        description=lambda ctx: (
            "Sellers of nostr product listings (kind 30402) whom the signed-in "
            "person's web of trust trusts, most trusted first, optionally on a "
            "topic. For the listings themselves, search the Brainstorm Relay MCP at "
            f"{ctx.relay_url}."
        ),
        input_schema=_schema(
            {
                "topic": {"type": "string", "maxLength": 512},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_MERCHANTS,
                    "description": "How many sellers (default 20).",
                },
            }
        ),
        output_schema=out.MERCHANTS,
        run=_merchants,
        open_world=True,
    ),
    Tool(
        name="my_graperank",
        title="My GrapeRank",
        description=lambda ctx: (
            "The signed-in person's GrapeRank: whether their scores are ready, "
            "when they were last computed, and their latest run's status, queue "
            "position and counts. Runs are started at Brainstorm, not here."
        ),
        input_schema=_schema({}),
        output_schema=out.GRAPERANK,
        run=_my_graperank,
    ),
    Tool(
        name="my_preset",
        title="My GrapeRank preset",
        description=lambda ctx: (
            "The signed-in person's GrapeRank preset and the parameters of each "
            "built-in one. Pass set (DEFAULT, PERMISSIVE or RESTRICTIVE) only "
            "when the person asks to change it; custom values can't be set here."
        ),
        input_schema=_schema({"set": {"type": "string", "enum": BUILTIN_PRESETS}}),
        output_schema=out.PRESET,
        run=_my_preset,
        read_only=False,
    ),
    Tool(
        name="my_subscription",
        title="My subscription",
        description=lambda ctx: (
            "The signed-in person's Brainstorm plan: what it includes, its "
            "status, billing dates and where to manage it."
        ),
        input_schema=_schema({}),
        output_schema=out.SUBSCRIPTION,
        run=_my_subscription,
    ),
    Tool(
        name="my_support",
        title="My support tickets",
        description=lambda ctx: (
            "The signed-in person's support tickets, newest activity first, and "
            "whether their plan includes support; with ticket, that ticket's "
            "whole conversation. Reading only: tickets are filed at Brainstorm."
        ),
        # A ticket id is a PostgreSQL integer: past it, asyncpg fails the query.
        input_schema=_schema(
            {"ticket": {"type": "integer", "minimum": 1, "maximum": MAX_TICKET_ID}}
        ),
        output_schema=out.SUPPORT,
        run=_my_support,
    ),
    Tool(
        name="my_assistant",
        title="My Brainstorm Assistant",
        description=lambda ctx: (
            "The signed-in person's Brainstorm Assistant: its key, what its Duty "
            "Menu offers, and what its Treasure Map should list now and why."
        ),
        input_schema=_schema({}),
        output_schema=out.ASSISTANT,
        run=_my_assistant,
        open_world=True,
    ),
]

TOOLS_BY_NAME: dict[str, Tool] = {tool.name: tool for tool in TOOLS}
