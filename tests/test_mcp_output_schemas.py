"""Every tool's outputSchema against its real answers (ADR public-mcp/0001 D21;
story public-mcp/1, handles O*).

The spec: "Servers MUST provide structured results that conform to this
schema." So each tool runs here through `call_tool`, over the real models its
services return, in every shape its answer takes, and the `structuredContent`
it gives is validated with a JSON Schema validator, as draft 2020-12 (what a
2026-07-28 client reads a schema as) and as draft-07 (2025-06-18's SDKs). The
schemas are closed for the test: a key the tool answers with that its schema
doesn't name fails here, so the schemas can stay open for clients.
"""

import asyncio
import copy
import json
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from jsonschema import Draft7Validator, Draft202012Validator

from app.routers.mcp import tools as t
from app.routers.mcp.protocol import ToolContext, call_tool, npub_of
from app.schemas.graperank_schemas import GrapeRankPresetParams
from app.schemas.request_response_schemas import (
    GrapeRankPresetItem,
    GrapeRankPresetsData,
    ShortestPathData,
)
from app.schemas.schemas import (
    AssistantDutyMenuOffer,
    AssistantTreasureMapCheck,
    BrainstormRequestInstance,
    CompromisedStatus,
    ConnectionStats,
    ConnectionTierCounts,
    GrapeRankError,
    PaginatedUserConnections,
    SubscriptionPlanView,
    SubscriptionPolicyView,
    SubscriptionView,
    SupportEventItem,
    SupportMessageItem,
    SupportRequester,
    SupportThread,
    SupportTicketItem,
    TreasureMapDutyLine,
    TrustSignal,
    UserConnectionCounts,
    UserConnectionItem,
    UserHistoryInstance,
    UserOverviewData,
    UserSectionsStats,
)
from app.services.mcp_oauth_service import McpCaller
from app.services.verified_cutoffs import VerifiedCutoffs

ME = "a1" * 32
OTHER = "b2" * 32
THIRD = "c3" * 32
WHEN = datetime(2026, 12, 3, 10, 0, 0, 123456)
CUTOFFS = VerifiedCutoffs(follower=0.02, muter=0.01, reporter=0.1)


def ctx(version: str = "2025-11-25") -> ToolContext:
    return ToolContext(
        caller=McpCaller(pubkey=ME, grant_id="g", client_id="c", client_name="App"),
        db=AsyncMock(),
        protocol_version=version,
    )


def closed(schema: Any) -> Any:
    """`schema` with every object that names its properties closed to others.
    An `anyOf` branch (no `type`) only says which keys are present: left alone."""
    schema = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        kinds = node.get("type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        if "object" in kinds and "properties" in node:
            node.setdefault("additionalProperties", False)
        for value in node.values():
            walk(value)

    walk(schema)
    return schema


def run(name: str, args: dict | None = None, version: str = "2025-11-25") -> dict:
    result = asyncio.run(call_tool(t.TOOLS_BY_NAME, name, args or {}, ctx(version)))
    assert not result.get("isError"), result
    return result


def answer(name: str, shape: str, args: dict | None = None) -> Any:
    result = run(name, args)
    structured = result["structuredContent"]
    # The text is the same object, serialized (the spec's SHOULD).
    assert json.loads(result["content"][0]["text"]) == structured, shape
    return structured


def check(name: str, structured: Any) -> None:
    schema = t.TOOLS_BY_NAME[name].output_schema
    for validator in (Draft202012Validator, Draft7Validator):
        validator.check_schema(schema)
        errors = sorted(
            validator(closed(schema)).iter_errors(structured), key=lambda e: e.path
        )
        assert not errors, f"{name} ({validator.__name__}): " + "; ".join(
            f"{list(e.path)}: {e.message}" for e in errors
        )


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(
        t, "get_pov_availability_fields_on_db", AsyncMock(return_value=(True, True))
    )
    monkeypatch.setattr(t, "resolve_verified_cutoffs", AsyncMock(return_value=CUTOFFS))


def _compromised(pubkeys):
    """OTHER is marked compromised with ME as its successor; THIRD replaces OTHER."""
    rows = []
    for p in pubkeys:
        if p == OTHER:
            rows.append(
                CompromisedStatus(
                    pubkey=p, compromised=True, since=WHEN, successor_pubkey=ME
                )
            )
        elif p == THIRD:
            rows.append(
                CompromisedStatus(
                    pubkey=p,
                    compromised=False,
                    replaces=CompromisedStatus(pubkey=OTHER, compromised=True),
                )
            )
        else:
            rows.append(CompromisedStatus(pubkey=p, compromised=False))
    return rows


# --- the graph tools --------------------------------------------------------------


def test_brainstorm_trust(monkeypatch, ready):
    monkeypatch.setattr(t, "check_compromised", AsyncMock(side_effect=_compromised))
    monkeypatch.setattr(
        t,
        "get_trust_signals",
        AsyncMock(
            return_value=[
                TrustSignal(pubkey=ME, influence=1.0, verified=True, flagged=False),
                TrustSignal(pubkey=OTHER, influence=0.42, verified=True, flagged=True),
                TrustSignal(
                    pubkey=THIRD, influence=None, verified=False, flagged=False
                ),
            ]
        ),
    )
    body = answer("brainstorm_trust", "every row kind", {"pubkeys": [ME, OTHER, THIRD]})
    check("brainstorm_trust", body)
    assert {"compromised", "successor"} <= set(body["results"][1])
    assert "replaces" in body["results"][2]
    assert body["results"][0]["npub"] == npub_of(ME)


def _overview(subject: str, **extra) -> UserOverviewData:
    return UserOverviewData(
        pubkey=subject,
        influence=extra.get("influence", 0.5),
        tier=extra.get("tier", "medium"),
        flagged_by_observer=False,
        flagged_count=2,
        counts=UserConnectionCounts(
            followed_by=5, following=4, muted_by=0, muting=1, reported_by=2, reporting=0
        ),
    )


def _stats() -> UserSectionsStats:
    section = ConnectionStats(
        total=3,
        verified=2,
        tier_counts=ConnectionTierCounts(
            high=1,
            medium_high=0,
            medium=1,
            medium_low=0,
            low=1,
            low_and_reported_by_2_or_more_trusted_pubkeys=0,
        ),
    )
    return UserSectionsStats(
        **{name: section for name in t.CONNECTION_KINDS if name != "flagged"}
    )


@pytest.mark.parametrize(
    "subject, shape",
    [(ME, "plain"), (OTHER, "compromised"), (THIRD, "a successor")],
)
def test_brainstorm_profile(monkeypatch, ready, subject, shape):
    monkeypatch.setattr(t, "check_compromised", AsyncMock(side_effect=_compromised))
    monkeypatch.setattr(t, "get_user_stats", AsyncMock(return_value=_stats()))
    monkeypatch.setattr(
        t,
        "get_user_overview",
        AsyncMock(return_value=_overview(subject, influence=None, tier=None)),
    )
    body = answer("brainstorm_profile", shape, {"pubkey": subject})
    check("brainstorm_profile", body)


@pytest.mark.parametrize("cursor", [None, "next"])
def test_brainstorm_connections(monkeypatch, ready, cursor):
    monkeypatch.setattr(
        t,
        "get_user_connections",
        AsyncMock(
            return_value=PaginatedUserConnections(
                items=[
                    UserConnectionItem(
                        pubkey=OTHER, influence=0.5, tier="high", trusted_reporters=1
                    ),
                    UserConnectionItem(pubkey=THIRD),
                ],
                next_cursor=None if cursor else "next",
                total=None if cursor else 9,
            )
        ),
    )
    args = {"kind": "followed_by", **({"cursor": cursor} if cursor else {})}
    body = answer("brainstorm_connections", f"cursor={cursor}", args)
    check("brainstorm_connections", body)


def _path(**fields) -> ShortestPathData:
    base = {
        "from_pubkey": ME,
        "to_pubkey": OTHER,
        "reachable": True,
        "hops": 3,
        "path_count": 2,
        "layers": [[THIRD, "d4" * 32], ["e5" * 32]],
        "links": [[[0], [0]]],
        "max_hops": 8,
    }
    return ShortestPathData(**{**base, **fields})


@pytest.mark.parametrize(
    "shape, data, only_hops",
    [
        ("a network", _path(), False),
        ("one hop", _path(hops=1, path_count=1, layers=[], links=[]), False),
        (
            "unreachable, hops only",
            _path(reachable=False, hops=None, path_count=None, layers=[], links=[]),
            True,
        ),
    ],
)
def test_brainstorm_path(monkeypatch, shape, data, only_hops):
    monkeypatch.setattr(
        t.graph_service, "get_shortest_follow_path", AsyncMock(return_value=data)
    )
    monkeypatch.setattr(
        t.graph_service, "get_follow_hops", AsyncMock(return_value=data)
    )
    body = answer("brainstorm_path", shape, {"to": OTHER, "only_hops": only_hops})
    check("brainstorm_path", body)


def test_brainstorm_alerts(monkeypatch, ready):
    def item(pubkey, influence, hops):
        return SimpleNamespace(
            pubkey=pubkey,
            influence=influence,
            hops=hops,
            verified_follower_count=10,
            verified_muter_count=1,
            verified_reporter_count=6,
            reporter_threshold=4,
        )

    monkeypatch.setattr(
        t.network_alerts_service,
        "get_network_alerts_for_observer",
        AsyncMock(
            return_value=SimpleNamespace(
                direct_follows=[item(OTHER, 0.1, 1)],
                extended_network=[item(THIRD, None, None)],
                direct_follows_truncated=False,
                extended_network_truncated=True,
            )
        ),
    )
    check("brainstorm_alerts", answer("brainstorm_alerts", "both sections"))


@pytest.mark.parametrize("topic", [None, "coffee"])
def test_brainstorm_merchants(monkeypatch, ready, topic):
    monkeypatch.setattr(
        t,
        "trusted_merchants",
        AsyncMock(return_value=[SimpleNamespace(pubkey=OTHER, rank=0.37)]),
    )
    args = {"topic": topic} if topic else {}
    check("brainstorm_merchants", answer("brainstorm_merchants", f"{topic}", args))


# --- the account tools ------------------------------------------------------------


def _run(count_values: str | None, error: GrapeRankError | None):
    return BrainstormRequestInstance(
        private_id=7,
        status="failure" if error else "success",
        ta_status=None,
        internal_publication_status=None,
        count_values=count_values,
        password="s3cret",
        algorithm="graperank",
        parameters="{}",
        how_many_others_with_priority=0,
        pubkey=ME,
        trigger_source="manual",
        graperank_preset_used="DEFAULT",
        error=error,
        created_at=WHEN,
        updated_at=WHEN,
    )


@pytest.mark.parametrize(
    "shape, exists, latest",
    [
        ("no account", False, None),
        ("no run yet", True, None),
        ("a run with counts", True, _run('{"hop1": 3}', None)),
        ("counts that aren't JSON", True, _run("not json", None)),
        (
            "a failed run",
            True,
            _run(None, GrapeRankError(code="NO_ELIGIBLE_USERS", message="none")),
        ),
    ],
)
def test_my_graperank(monkeypatch, shape, exists, latest):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=exists)
    )
    monkeypatch.setattr(
        t,
        "get_user_history_data",
        AsyncMock(
            return_value=UserHistoryInstance(
                pubkey=ME,
                ta_pubkey=OTHER,
                last_time_calculated_graperank=WHEN if latest else None,
                last_time_triggered_graperank=WHEN,
                created_at=WHEN,
                updated_at=WHEN,
            )
        ),
    )
    monkeypatch.setattr(t, "get_own_latest_graperank", AsyncMock(return_value=latest))
    check("my_graperank", answer("my_graperank", shape))


PARAMS = GrapeRankPresetParams(
    rigor=0.5,
    attenuationFactor=0.85,
    followRating=1.0,
    followConfidence=0.03,
    muteRating=-0.1,
    muteConfidence=0.5,
    reportRating=-0.1,
    reportConfidence=0.5,
    followConfidenceOfObserver=0.5,
    verifiedFollowersInfluenceCutoff=0.02,
    verifiedReportersInfluenceCutoff=0.1,
    verifiedMutersInfluenceCutoff=0.1,
)


@pytest.mark.parametrize(
    "shape, args, stored, custom",
    [
        ("read", {}, "DEFAULT", False),
        ("read with a custom preset", {}, "CUSTOM", True),
        ("set", {"set": "RESTRICTIVE"}, "CUSTOM", True),
    ],
)
def test_my_preset(monkeypatch, shape, args, stored, custom):
    held = {"value": stored}

    async def read(db, pubkey):
        return held["value"]

    async def write(db, pubkey, preset):
        held["value"] = preset

    monkeypatch.setattr(t, "get_graperank_preset_by_pubkey_on_db", read)
    monkeypatch.setattr(t, "set_graperank_preset_by_pubkey_on_db", write)
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        t,
        "list_graperank_presets",
        AsyncMock(
            return_value=GrapeRankPresetsData(
                presets=[
                    GrapeRankPresetItem(id=name, params=PARAMS)
                    for name in t.BUILTIN_PRESETS
                ],
                custom=(
                    GrapeRankPresetItem(id="CUSTOM", params=PARAMS) if custom else None
                ),
            )
        ),
    )
    check("my_preset", answer("my_preset", shape, args))


@pytest.mark.parametrize("subscribed", [False, True])
def test_my_subscription(monkeypatch, subscribed):
    view = SubscriptionView(
        policy=SubscriptionPolicyView(
            id=1,
            name="Free",
            schedule_interval_seconds=86400,
            is_default=not subscribed,
        ),
        plan=(
            SubscriptionPlanView(
                plan_id="p1",
                amount_minor=900,
                currency="USD",
                billing_interval="month",
                is_active=True,
            )
            if subscribed
            else None
        ),
        status="active" if subscribed else "free",
        # A billing date Flash named as a day, and one carrying a time.
        current_period_start=datetime(2026, 12, 1) if subscribed else None,
        current_period_end=WHEN if subscribed else None,
        next_billing_date=None,
        cancel_effective_date=None,
        manage_url="https://pay.example/manage" if subscribed else None,
    )
    monkeypatch.setattr(t, "read_subscription_view", AsyncMock(return_value=view))
    check("my_subscription", answer("my_subscription", f"subscribed={subscribed}"))


TICKET = SupportTicketItem(
    id=3,
    subject="Scores",
    category="graperank",
    status="open",
    created_at=WHEN,
    last_message_at=WHEN,
    last_message_author="user",
    closed_at=None,
)


def test_my_support(monkeypatch):
    monkeypatch.setattr(t, "is_entitled_to_support", AsyncMock(return_value=True))
    monkeypatch.setattr(
        t,
        "get_support_state",
        AsyncMock(
            return_value=SimpleNamespace(
                support_included=True,
                tickets=SimpleNamespace(
                    items=[TICKET, TICKET.model_copy(update={"closed_at": WHEN})],
                    total=2,
                ),
            )
        ),
    )
    check("my_support", answer("my_support", "the list"))
    monkeypatch.setattr(
        t,
        "get_thread",
        AsyncMock(
            return_value=SupportThread(
                ticket=TICKET,
                messages=[
                    SupportMessageItem(id=1, author="user", body="Hi", created_at=WHEN)
                ],
                events=[SupportEventItem(type="opened", at=WHEN, by="user")],
                diagnostics={"version": "1"},
                requester=SupportRequester(pubkey=ME, notify_email="me@example.com"),
            )
        ),
    )
    body = answer("my_support", "one ticket", {"ticket": 3})
    check("my_support", body)
    assert "me@example.com" not in json.dumps(body)


@pytest.mark.parametrize("shape", ["no assistant", "treasure map", "map unreadable"])
def test_my_assistant(monkeypatch, shape):
    monkeypatch.setattr(
        t,
        "brainstorm_nsec_exists_by_pubkey_on_db",
        AsyncMock(return_value=shape != "no assistant"),
    )
    monkeypatch.setattr(
        t,
        "read_assistant_duty_menu_offer",
        AsyncMock(
            return_value=AssistantDutyMenuOffer(
                assistant=OTHER, rows=[["30382:rank", "wss://r.example"]]
            )
        ),
    )
    if shape == "map unreadable":
        reader = AsyncMock(
            side_effect=HTTPException(status_code=502, detail="No relay.")
        )
    else:
        reader = AsyncMock(
            return_value=AssistantTreasureMapCheck(
                assistant=OTHER,
                on=True,
                duties=[
                    TreasureMapDutyLine(
                        key="30382:rank",
                        status="live",
                        relay="wss://r.example",
                        reason=None,
                        last_landed_at=1764756000,
                        entries=[["30382:rank", "wss://r.example"]],
                    )
                ],
                should_say=[["30382:rank", "wss://r.example"]],
                relays=["wss://r.example"],
                writer_relays=["wss://r.example"],
            )
        )
    monkeypatch.setattr(t, "read_assistant_treasure_map", reader)
    check("my_assistant", answer("my_assistant", shape))


# --- across the tools --------------------------------------------------------------


def test_every_tool_declares_an_object_output_schema():
    for tool in t.TOOLS:
        schema = tool.output_schema
        assert schema is not None, tool.name
        # 2025-06-18 and 2025-11-25 require an object at the root.
        assert schema["type"] == "object", tool.name
        assert "$ref" not in json.dumps(schema), tool.name


def test_every_tool_has_its_test_here():
    # A new tool gets its own test_<name> above, with every shape it answers in.
    assert {f"test_{name}" for name in t.TOOLS_BY_NAME} <= set(globals())


def test_2025_03_26_has_no_structured_output(monkeypatch):
    monkeypatch.setattr(t, "read_subscription_view", AsyncMock(return_value=None))
    monkeypatch.setattr(t, "json_ready", lambda view: {"status": "free"})
    old = run("my_subscription", version="2025-03-26")
    assert "structuredContent" not in old
    assert json.loads(old["content"][0]["text"]) == {"status": "free"}
    tool = t.TOOLS_BY_NAME["my_subscription"]
    assert "outputSchema" not in tool.definition(ctx("2025-03-26"))
    for version in ("2025-06-18", "2025-11-25"):
        assert run("my_subscription", version=version)["structuredContent"] == {
            "status": "free"
        }
        assert tool.definition(ctx(version))["outputSchema"] == tool.output_schema


def test_a_tool_error_has_no_structured_content(monkeypatch):
    monkeypatch.setattr(
        t, "get_pov_availability_fields_on_db", AsyncMock(return_value=(True, False))
    )
    monkeypatch.setattr(
        t, "any_request_in_pipeline_for_pubkey_on_db", AsyncMock(return_value=False)
    )
    result = asyncio.run(
        call_tool(t.TOOLS_BY_NAME, "brainstorm_alerts", {}, ctx("2025-11-25"))
    )
    assert result["isError"] is True and "structuredContent" not in result


def test_the_check_refuses_what_a_schema_doesnt_say():
    # The validation above has teeth: an unnamed key, a wrong type, a missing one.
    schema = closed(t.TOOLS_BY_NAME["brainstorm_merchants"].output_schema)
    good = {"observer": npub_of(ME), "topic": None, "merchants": []}
    assert Draft202012Validator(schema).is_valid(good)
    for bad in (
        {**good, "extra": 1},
        {**good, "topic": 3},
        {"observer": npub_of(ME), "merchants": []},
        {**good, "merchants": [{"npub": "n", "pubkey": "p", "rank": 1, "x": 0}]},
    ):
        assert not Draft202012Validator(schema).is_valid(bad), bad
    graperank = closed(t.TOOLS_BY_NAME["my_graperank"].output_schema)
    # The no-account shape can't carry the account's fields' absence as true.
    assert not Draft202012Validator(graperank).is_valid(
        {"has_account": True, "note": "n"}
    )
