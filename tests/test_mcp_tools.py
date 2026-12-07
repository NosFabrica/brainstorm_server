"""The v1 tools over mocked services (story public-mcp/1, handles T*): each
ranks through the signed-in person, maps service failures to tool errors, and
shows nothing it shouldn't."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.core.search_relay import SearchRelayUnavailable
from app.routers.mcp import tools as t
from app.routers.mcp.protocol import ToolContext, call_tool, npub_of
from app.schemas.schemas import (
    BrainstormRequestInstance,
    CompromisedStatus,
    ConnectionStats,
    ConnectionTierCounts,
    PaginatedUserConnections,
    TrustSignal,
    UserConnectionCounts,
    UserConnectionItem,
    UserOverviewData,
    UserSectionsStats,
)
from app.services.mcp_oauth_service import McpCaller
from app.services.verified_cutoffs import VerifiedCutoffs

ME = "a1" * 32
OTHER = "b2" * 32
CUTOFFS = VerifiedCutoffs(follower=0.02, muter=0.01, reporter=0.1)


def ctx() -> ToolContext:
    return ToolContext(
        caller=McpCaller(pubkey=ME, grant_id="g", client_id="c", client_name="App"),
        db=AsyncMock(),
    )


def call(name: str, args: dict | None = None) -> tuple[bool, object]:
    result = asyncio.run(call_tool(t.TOOLS_BY_NAME, name, args or {}, ctx()))
    text = result["content"][0]["text"]
    if result.get("isError"):
        return True, text
    return False, json.loads(text)


@pytest.fixture
def ready(monkeypatch):
    """The person's scores are ready; cutoffs come from their preset."""
    monkeypatch.setattr(
        t, "get_pov_availability_fields_on_db", AsyncMock(return_value=(True, True))
    )
    cutoffs = AsyncMock(return_value=CUTOFFS)
    monkeypatch.setattr(t, "resolve_verified_cutoffs", cutoffs)
    monkeypatch.setattr(t, "check_compromised", AsyncMock(side_effect=_clean))
    return cutoffs


async def _clean(pubkeys):
    return [CompromisedStatus(pubkey=p, compromised=False) for p in pubkeys]


# --- the scores gate -------------------------------------------------------------


def test_no_scores_yet_says_how_to_get_them(monkeypatch):
    monkeypatch.setattr(
        t, "get_pov_availability_fields_on_db", AsyncMock(return_value=(True, False))
    )
    monkeypatch.setattr(
        t, "any_request_in_pipeline_for_pubkey_on_db", AsyncMock(return_value=False)
    )
    error, text = call("brainstorm_trust", {"pubkeys": [OTHER]})
    assert error and "hasn't computed your web of trust" in text
    assert "http://localhost:3000" in text


def test_scores_on_the_way_say_so(monkeypatch):
    monkeypatch.setattr(
        t, "get_pov_availability_fields_on_db", AsyncMock(return_value=(True, False))
    )
    monkeypatch.setattr(
        t, "any_request_in_pipeline_for_pubkey_on_db", AsyncMock(return_value=True)
    )
    error, text = call("brainstorm_alerts")
    assert error and "still being computed" in text


# --- brainstorm_trust -------------------------------------------------------------


def test_trust_ranks_through_the_person_and_takes_npubs(monkeypatch, ready):
    signals = AsyncMock(
        return_value=[
            TrustSignal(pubkey=OTHER, influence=0.42, verified=True, flagged=False)
        ]
    )
    monkeypatch.setattr(t, "get_trust_signals", signals)
    monkeypatch.setattr(
        t,
        "check_compromised",
        AsyncMock(
            return_value=[
                CompromisedStatus(pubkey=OTHER, compromised=True, successor_pubkey=ME)
            ]
        ),
    )
    error, body = call("brainstorm_trust", {"pubkeys": [npub_of(OTHER), OTHER]})
    assert not error
    assert signals.await_args.args == ([OTHER], ME)
    assert signals.await_args.kwargs == {"verified_line": 0.02, "reporter_cutoff": 0.1}
    [row] = body["results"]
    assert row["npub"] == npub_of(OTHER) and row["rank"] == 42
    assert row["compromised"] is True and row["successor"] == npub_of(ME)
    assert body["observer"] == npub_of(ME)


def test_trust_names_the_pubkey_it_cannot_read(ready):
    error, text = call("brainstorm_trust", {"pubkeys": [OTHER, "npub1nope"]})
    assert error and "pubkeys[1]" in text


# --- brainstorm_profile ------------------------------------------------------------


def _stats() -> UserSectionsStats:
    section = ConnectionStats(
        total=3,
        verified=2,
        tier_counts=ConnectionTierCounts(
            high=1,
            medium_high=0,
            medium=1,
            medium_low=0,
            low=0,
            low_and_reported_by_2_or_more_trusted_pubkeys=0,
        ),
    )
    return UserSectionsStats(
        **{
            k: section
            for k in (
                "followed_by",
                "following",
                "muted_by",
                "muting",
                "reported_by",
                "reporting",
            )
        }
    )


def test_profile_defaults_to_the_person_and_carries_every_section(monkeypatch, ready):
    overview = AsyncMock(
        return_value=UserOverviewData(
            pubkey=ME,
            influence=1.0,
            tier="high",
            flagged_by_observer=False,
            flagged_count=0,
            counts=UserConnectionCounts(
                followed_by=5,
                following=4,
                muted_by=0,
                muting=1,
                reported_by=0,
                reporting=0,
            ),
        )
    )
    stats = AsyncMock(return_value=_stats())
    monkeypatch.setattr(t, "get_user_overview", overview)
    monkeypatch.setattr(t, "get_user_stats", stats)
    error, body = call("brainstorm_profile")
    assert not error
    assert overview.await_args.args == (ME,)
    assert overview.await_args.kwargs["observer"] == ME
    assert stats.await_args.args == (ME, CUTOFFS, ME)
    assert body["rank"] == 100 and body["counts"]["followed_by"] == 5
    assert set(body["sections"]) == {
        "followed_by",
        "following",
        "muted_by",
        "muting",
        "reported_by",
        "reporting",
    }
    assert body["sections"]["muting"]["tiers"]["high"] == 1


# --- brainstorm_connections ------------------------------------------------------


def test_connections_pages_with_the_persons_cutoffs(monkeypatch, ready):
    page = AsyncMock(
        return_value=PaginatedUserConnections(
            items=[UserConnectionItem(pubkey=OTHER, influence=0.5, tier="high")],
            next_cursor="next",
            total=9,
        )
    )
    monkeypatch.setattr(t, "get_user_connections", page)
    error, body = call(
        "brainstorm_connections", {"pubkey": OTHER, "kind": "followed_by", "limit": 10}
    )
    assert not error
    kwargs = page.await_args.kwargs
    assert kwargs["pubkey"] == OTHER and kwargs["observer"] == ME
    assert kwargs["cutoffs"] == CUTOFFS and kwargs["with_total"] is True
    assert kwargs["limit"] == 10 and kwargs["kind"] == "followed_by"
    assert body["items"][0]["rank"] == 50 and body["next_cursor"] == "next"
    call("brainstorm_connections", {"kind": "following", "cursor": "next"})
    assert page.await_args.kwargs["with_total"] is False


def test_a_bad_cursor_is_the_services_own_sentence(monkeypatch, ready):
    monkeypatch.setattr(
        t,
        "get_user_connections",
        AsyncMock(side_effect=HTTPException(status_code=400, detail="invalid cursor")),
    )
    assert call("brainstorm_connections", {"kind": "following", "cursor": "x"}) == (
        True,
        "invalid cursor",
    )


# --- brainstorm_path -------------------------------------------------------------


def test_path_defaults_from_the_person_and_shows_one_example(monkeypatch):
    c1, c2, c3 = "c1" * 32, "c2" * 32, "c3" * 32
    data = SimpleNamespace(
        reachable=True,
        hops=3,
        max_hops=8,
        path_count=2,
        layers=[[c1, c2], [c3]],
        links=[[[0], [0]]],
    )
    full = AsyncMock(return_value=data)
    monkeypatch.setattr(t.graph_service, "get_shortest_follow_path", full)
    error, body = call("brainstorm_path", {"to": npub_of(OTHER)})
    assert not error
    assert full.await_args.args == (ME, OTHER, 8)
    assert body["example_path"] == [npub_of(p) for p in (ME, c1, c3, OTHER)]
    assert body["connectors_by_hop"][0]["count"] == 2


def test_path_only_hops_and_a_timeout(monkeypatch):
    hops = AsyncMock(
        return_value=SimpleNamespace(
            reachable=False, hops=None, max_hops=4, path_count=None, layers=[], links=[]
        )
    )
    monkeypatch.setattr(t.graph_service, "get_follow_hops", hops)
    error, body = call(
        "brainstorm_path", {"to": OTHER, "only_hops": True, "max_hops": 4}
    )
    assert not error and body["reachable"] is False
    monkeypatch.setattr(
        t.graph_service,
        "get_shortest_follow_path",
        AsyncMock(
            side_effect=HTTPException(
                status_code=504,
                detail="This path network is too large to compute right now.",
            )
        ),
    )
    assert call("brainstorm_path", {"to": OTHER}) == (
        True,
        "This path network is too large to compute right now.",
    )


# --- brainstorm_alerts ----------------------------------------------------------


def test_alerts_rank_through_the_person(monkeypatch, ready):
    item = SimpleNamespace(
        pubkey=OTHER,
        influence=0.1,
        hops=2,
        verified_follower_count=10,
        verified_muter_count=1,
        verified_reporter_count=6,
        reporter_threshold=4,
    )
    alerts = AsyncMock(
        return_value=SimpleNamespace(
            direct_follows=[item],
            extended_network=[],
            direct_follows_truncated=False,
            extended_network_truncated=True,
        )
    )
    monkeypatch.setattr(
        t.network_alerts_service, "get_network_alerts_for_observer", alerts
    )
    error, body = call("brainstorm_alerts", {"limit": 5})
    assert not error
    assert alerts.await_args.kwargs == {"observer": ME, "cutoffs": CUTOFFS, "limit": 5}
    assert body["direct_follows"][0]["verified_reporters"] == 6
    assert body["extended_network_truncated"] is True


# --- brainstorm_merchants ---------------------------------------------------------


def test_merchants_rank_through_the_person_and_strip_lens_tokens(monkeypatch, ready):
    merchants = AsyncMock(return_value=[SimpleNamespace(pubkey=OTHER, rank=0.37)])
    monkeypatch.setattr(t, "trusted_merchants", merchants)
    error, body = call(
        "brainstorm_merchants", {"topic": 'coffee "beans observer:abc', "limit": 3}
    )
    assert not error
    assert merchants.await_args.args == (ME, "coffee beans", 3)
    assert body["merchants"][0]["rank"] == 37


def test_merchants_when_the_search_relay_is_down(monkeypatch, ready):
    monkeypatch.setattr(
        t, "trusted_merchants", AsyncMock(side_effect=SearchRelayUnavailable("down"))
    )
    error, text = call("brainstorm_merchants")
    assert error and "search relay is unavailable" in text


# --- my_graperank ----------------------------------------------------------------


def test_my_graperank_never_shows_the_runs_password(monkeypatch):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        t,
        "get_user_history_data",
        AsyncMock(
            return_value=SimpleNamespace(
                ta_pubkey=OTHER,
                last_time_calculated_graperank=datetime(2026, 12, 1),
                last_time_triggered_graperank=None,
            )
        ),
    )
    run = BrainstormRequestInstance(
        private_id=7,
        status="success",
        ta_status="success",
        internal_publication_status=None,
        count_values='{"hop1": 3}',
        password="s3cret-webhook-password",
        algorithm="graperank",
        parameters="{}",
        how_many_others_with_priority=0,
        pubkey=ME,
        created_at=datetime(2026, 12, 1),
        updated_at=datetime(2026, 12, 1),
    )
    monkeypatch.setattr(t, "get_own_latest_graperank", AsyncMock(return_value=run))
    error, body = call("my_graperank")
    assert not error
    assert "s3cret-webhook-password" not in json.dumps(body)
    assert body["latest_run"]["counts"] == {"hop1": 3}
    assert body["scores_ready"] is True and body["assistant"] == npub_of(OTHER)


def test_my_graperank_without_an_account(monkeypatch):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=False)
    )
    assert call("my_graperank")[1]["has_account"] is False


# --- my_preset ------------------------------------------------------------------


@pytest.fixture
def presets(monkeypatch):
    stored = {"value": "DEFAULT"}

    async def read(db, pubkey):
        return stored["value"]

    async def write(db, pubkey, preset):
        stored["value"] = preset

    monkeypatch.setattr(t, "get_graperank_preset_by_pubkey_on_db", read)
    monkeypatch.setattr(t, "set_graperank_preset_by_pubkey_on_db", write)
    monkeypatch.setattr(
        t,
        "list_graperank_presets",
        AsyncMock(return_value=SimpleNamespace(presets=[], custom=None)),
    )
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=True)
    )
    return stored


def test_my_preset_reads_without_writing(presets):
    error, body = call("my_preset")
    assert not error and body["current"] == "DEFAULT" and "changed" not in body


def test_my_preset_sets_a_builtin_and_commits_before_answering(presets):
    context = ctx()
    result = asyncio.run(
        call_tool(t.TOOLS_BY_NAME, "my_preset", {"set": "RESTRICTIVE"}, context)
    )
    body = json.loads(result["content"][0]["text"])
    assert body["changed"] == {"from": "DEFAULT", "to": "RESTRICTIVE"}
    assert body["current"] == "RESTRICTIVE"
    context.db.commit.assert_awaited_once()


def test_my_preset_never_sets_custom(presets):
    error, _ = call("my_preset", {"set": "CUSTOM"})
    assert error and presets["value"] == "DEFAULT"


# --- my_subscription, my_support ------------------------------------------------


def test_my_subscription_is_the_view(monkeypatch):
    view = SimpleNamespace(model_dump=lambda mode: {"status": "active"})
    reader = AsyncMock(return_value=view)
    monkeypatch.setattr(t, "read_subscription_view", reader)
    assert call("my_subscription") == (False, {"status": "active"})
    assert reader.await_args.args[1] == ME


def test_my_support_lists_and_reads_only_the_persons_own(monkeypatch):
    monkeypatch.setattr(t, "is_entitled_to_support", AsyncMock(return_value=True))
    state = SimpleNamespace(
        support_included=True, tickets=SimpleNamespace(items=[], total=0)
    )
    lister = AsyncMock(return_value=state)
    monkeypatch.setattr(t, "get_support_state", lister)
    error, body = call("my_support")
    assert not error and body["support_included"] is True
    assert lister.await_args.args[1] == ME
    monkeypatch.setattr(
        t,
        "get_thread",
        AsyncMock(side_effect=HTTPException(status_code=404, detail="No such ticket.")),
    )
    assert call("my_support", {"ticket": 3}) == (True, "No such ticket.")
    assert t.get_thread.await_args.kwargs == {"pubkey": ME}


# --- my_assistant ---------------------------------------------------------------


def test_my_assistant_never_creates_an_assistant(monkeypatch):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=False)
    )
    offer = AsyncMock()
    monkeypatch.setattr(t, "read_assistant_duty_menu_offer", offer)
    error, body = call("my_assistant")
    assert not error and body["has_assistant"] is False
    offer.assert_not_awaited()


def test_my_assistant_keeps_the_offer_when_the_treasure_map_cannot_be_read(
    monkeypatch,
):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        t,
        "read_assistant_duty_menu_offer",
        AsyncMock(
            return_value=SimpleNamespace(
                assistant=OTHER, rows=[["30382:rank", "wss://r"]]
            )
        ),
    )
    monkeypatch.setattr(
        t,
        "read_assistant_treasure_map",
        AsyncMock(
            side_effect=HTTPException(status_code=502, detail="Couldn't read it.")
        ),
    )
    error, body = call("my_assistant")
    assert not error
    assert body["duty_menu_offer"] == [["30382:rank", "wss://r"]]
    assert body["treasure_map_error"] == "Couldn't read it."


# --- failures in general ----------------------------------------------------------


def test_a_500s_detail_is_never_shown(monkeypatch, ready):
    monkeypatch.setattr(
        t,
        "get_trust_signals",
        AsyncMock(
            side_effect=HTTPException(status_code=500, detail="SQLAlchemyError(secret)")
        ),
    )
    error, text = call("brainstorm_trust", {"pubkeys": [OTHER]})
    assert error and "secret" not in text and "try again" in text


def test_an_unexpected_exception_is_a_tool_error(monkeypatch, ready):
    monkeypatch.setattr(
        t, "get_trust_signals", AsyncMock(side_effect=RuntimeError("neo4j: /etc/x"))
    )
    error, text = call("brainstorm_trust", {"pubkeys": [OTHER]})
    assert error and "/etc/x" not in text


def test_a_slow_tool_is_cut_off(monkeypatch, ready):
    async def slow(*a, **k):
        await asyncio.sleep(5)

    monkeypatch.setattr(t, "get_trust_signals", slow)
    monkeypatch.setattr("app.routers.mcp.protocol.TOOL_TIMEOUT_SECONDS", 0.05)
    error, text = call("brainstorm_trust", {"pubkeys": [OTHER]})
    assert error and "took too long" in text
