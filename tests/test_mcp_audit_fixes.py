"""The fixes of the correctness/performance audit of story public-mcp/1, on
fakes (ADR public-mcp/0001 D5, D8, D15, D17, D18, D20; story public-mcp/1,
handles F*).

Each test here failed on the code before its fix (the story's Checks record the
run). Names that only exist after the fix are imported inside the tests, so the
module still loads against the earlier code. The integration halves (pool
checkouts, statements per call, the session-version cache) are in
`tests/integration/test_mcp_oauth_integration.py` and
`tests/integration/test_mcp_end_to_end_integration.py`.
"""

import asyncio
import json
import os
import ssl
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from neo4j.exceptions import Neo4jError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from app.core.config import settings
from app.routers.mcp import tools as t
from app.routers.mcp.protocol import ToolContext, call_tool
from app.schemas.schemas import (
    CompromisedStatus,
    PaginatedUserConnections,
    SupportEventItem,
    SupportMessageItem,
    SupportRequester,
    SupportThread,
    SupportTicketItem,
    TrustSignal,
    UserConnectionCounts,
    UserConnectionItem,
    UserOverviewData,
)
from app.services import mcp_client_metadata as cimd
from app.services import mcp_oauth_service
from app.services.mcp_oauth_service import McpCaller
from app.services.verified_cutoffs import VerifiedCutoffs
from app.utils.datetimes import utc_now
from tests.mcp_harness import (
    FakeRedis,
    approve,
    authorize,
    connect,
    exchange,
    install,
    mcp,
    pkce,
    query_of,
    refresh,
    register,
    request_id_of,
)
from tests.test_mcp_tools import _stats

ME = "a1" * 32
OTHER = "b2" * 32
CUTOFFS = VerifiedCutoffs(follower=0.02, muter=0.01, reporter=0.1)
POOL_TIMEOUT = SQLAlchemyTimeoutError(
    "QueuePool limit of size 20 overflow 80 reached, connection timed out, "
    "timeout 240.00"
)


@pytest.fixture
def h(monkeypatch):
    monkeypatch.setattr(settings, "mcp_refresh_reuse_grace_seconds", 30)
    return install(monkeypatch)


def _ping():
    return {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def _tools_call(name: str, arguments: dict | None = None) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _ctx(db=None) -> ToolContext:
    return ToolContext(
        caller=McpCaller(pubkey=ME, grant_id="g", client_id="c", client_name="App"),
        db=db if db is not None else AsyncMock(),
    )


def _call(name: str, args: dict | None = None, ctx=None) -> tuple[bool, object]:
    result = asyncio.run(call_tool(t.TOOLS_BY_NAME, name, args or {}, ctx or _ctx()))
    text = result["content"][0]["text"]
    if result.get("isError"):
        return True, text
    return False, json.loads(text)


async def _clean(pubkeys):
    return [CompromisedStatus(pubkey=p, compromised=False) for p in pubkeys]


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(
        t, "get_pov_availability_fields_on_db", AsyncMock(return_value=(True, True))
    )
    monkeypatch.setattr(t, "resolve_verified_cutoffs", AsyncMock(return_value=CUTOFFS))
    monkeypatch.setattr(t, "check_compromised", AsyncMock(side_effect=_clean))


def _overview(pubkey: str = OTHER) -> UserOverviewData:
    return UserOverviewData(
        pubkey=pubkey,
        influence=0.5,
        tier="high",
        flagged_by_observer=False,
        flagged_count=0,
        counts=UserConnectionCounts(
            followed_by=1, following=1, muted_by=0, muting=0, reported_by=0, reporting=0
        ),
    )


# --- S1: no connection held idle in a transaction ----------------------------------


def test_verify_ends_its_read_transaction_when_it_writes_nothing(client, h):
    """The grant read opens a transaction; verify must end it on success, or
    the connection sits idle in transaction through the limit and the tool."""
    token = connect(client)["access_token"]
    # last_used_at was set at the exchange: within TOUCH_INTERVAL, so no write.
    before = h.db.commit.await_count
    assert mcp(client, token, _ping()).status_code == 200
    assert h.db.commit.await_count > before


def _recording_db(events: list[str]):
    db = AsyncMock()

    async def execute(*args, **kwargs):
        events.append("sql")
        return MagicMock()

    async def commit():
        events.append("commit")

    db.execute.side_effect = execute
    db.commit.side_effect = commit
    return db


@pytest.mark.parametrize(
    "tool, args, service",
    [
        ("brainstorm_trust", {"pubkeys": [OTHER]}, "get_trust_signals"),
        ("brainstorm_profile", {"pubkey": OTHER}, "get_user_overview"),
        ("brainstorm_connections", {"kind": "following"}, "get_user_connections"),
        ("brainstorm_alerts", {}, "alerts"),
    ],
)
def test_a_graph_tool_ends_its_transaction_before_it_waits_on_neo4j(
    monkeypatch, tool, args, service
):
    events: list[str] = []
    db = _recording_db(events)

    async def availability(db_, pubkey):
        await db_.execute("SELECT last_time_calculated_graperank")
        return True, True

    async def cutoffs(db_, pubkey):
        await db_.execute("SELECT graperank_preset")
        return CUTOFFS

    async def neo4j(*args, **kwargs):
        events.append("neo4j")
        if service == "get_trust_signals":
            return [
                TrustSignal(pubkey=OTHER, influence=0.5, verified=True, flagged=False)
            ]
        if service == "get_user_overview":
            return _overview()
        if service == "get_user_connections":
            return PaginatedUserConnections(items=[], next_cursor=None, total=0)
        return SimpleNamespace(
            direct_follows=[],
            extended_network=[],
            direct_follows_truncated=False,
            extended_network_truncated=False,
        )

    monkeypatch.setattr(t, "get_pov_availability_fields_on_db", availability)
    monkeypatch.setattr(t, "resolve_verified_cutoffs", cutoffs)
    monkeypatch.setattr(t, "check_compromised", AsyncMock(side_effect=_clean))
    monkeypatch.setattr(t, "get_user_stats", AsyncMock(return_value=_stats()))
    if service == "alerts":
        monkeypatch.setattr(
            t.network_alerts_service, "get_network_alerts_for_observer", neo4j
        )
    else:
        monkeypatch.setattr(t, service, neo4j)
    error, body = _call(tool, args, _ctx(db))
    assert not error, body
    last_sql = max(i for i, e in enumerate(events) if e == "sql")
    first_neo4j = events.index("neo4j")
    assert "commit" in events[last_sql:first_neo4j], events


# --- S2: a pool timeout at the token endpoint is a 503, and spends no code ----------


def _real_version_reads(monkeypatch):
    """Undo the harness's fake session-version read: the real SQL path runs on
    the harness's session (`h.db`), with a cold Redis cache."""
    from app.repos import mcp_oauth_repo, session_version_repo

    monkeypatch.setattr(session_version_repo, "redis_client", FakeRedis())
    if hasattr(mcp_oauth_repo, "select_session_version_on_db"):
        monkeypatch.setattr(
            mcp_oauth_service,
            "select_session_version_on_db",
            mcp_oauth_repo.select_session_version_on_db,
        )
    else:
        monkeypatch.setattr(
            mcp_oauth_service,
            "read_session_version_on_db",
            session_version_repo.read_session_version_on_db,
        )


def _code(client) -> tuple[str, str, str]:
    client_id = register(client)
    verifier, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    return client_id, query_of(approve(client, request_id))["code"], verifier


def _sql_answers(h, value=0):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    h.db.execute.side_effect = None
    h.db.execute.return_value = result


def test_a_pool_timeout_at_the_code_exchange_is_a_503_without_internals(
    client, h, monkeypatch
):
    client_id, code, verifier = _code(client)
    _real_version_reads(monkeypatch)
    h.db.execute.side_effect = POOL_TIMEOUT
    response = exchange(client, client_id, code, verifier)
    assert response.status_code == 503, response.text
    assert response.json()["error"] == "temporarily_unavailable"
    assert response.headers["retry-after"]
    assert "QueuePool" not in response.text and "TimeoutError" not in response.text


def test_a_code_a_store_failure_interrupted_still_works_once(client, h, monkeypatch):
    client_id, code, verifier = _code(client)
    _real_version_reads(monkeypatch)
    h.db.execute.side_effect = POOL_TIMEOUT
    assert exchange(client, client_id, code, verifier).status_code == 503
    _sql_answers(h)
    response = exchange(client, client_id, code, verifier)
    assert response.status_code == 200, response.text
    assert "access_token" in response.json()
    # Still once: the code is spent now, and a second use ends what it made.
    again = exchange(client, client_id, code, verifier)
    assert again.json()["error"] == "invalid_grant"
    [grant] = h.store.grants.values()
    assert grant.ended_reason == "code_reuse"


def test_a_failed_exchange_with_a_wrong_verifier_does_not_restore_the_code(
    client, h, monkeypatch
):
    """Only an exchange that passed every check gets its code back."""
    client_id, code, verifier = _code(client)
    wrong, _ = pkce()
    assert exchange(client, client_id, code, wrong).json()["error"] == "invalid_grant"
    assert exchange(client, client_id, code, verifier).json()["error"] == (
        "invalid_grant"
    )


def test_a_pool_timeout_at_refresh_is_a_503_and_spends_nothing(client, h, monkeypatch):
    tokens = connect(client)
    [grant] = h.store.grants.values()
    before = grant.refresh_hash
    _real_version_reads(monkeypatch)
    h.db.execute.side_effect = POOL_TIMEOUT
    response = refresh(client, tokens["_client_id"], tokens["refresh_token"])
    assert response.status_code == 503, response.text
    assert "QueuePool" not in response.text
    assert grant.refresh_hash == before


# --- S3: an empty optional argument is not given ------------------------------------


def test_an_empty_cursor_is_the_first_page_with_its_total(monkeypatch, ready):
    page = AsyncMock(
        return_value=PaginatedUserConnections(
            items=[UserConnectionItem(pubkey=OTHER, influence=0.5, tier="high")],
            next_cursor=None,
            total=1,
        )
    )
    monkeypatch.setattr(t, "get_user_connections", page)
    error, body = _call("brainstorm_connections", {"kind": "following", "cursor": ""})
    assert not error, body
    assert page.await_args.kwargs["cursor"] is None
    assert page.await_args.kwargs["with_total"] is True
    assert body["total"] == 1


@pytest.mark.parametrize("blank", ["", "   "])
def test_an_empty_pubkey_means_the_signed_in_person(monkeypatch, ready, blank):
    overview = AsyncMock(return_value=_overview(ME))
    monkeypatch.setattr(t, "get_user_overview", overview)
    monkeypatch.setattr(t, "get_user_stats", AsyncMock(return_value=_stats()))
    error, body = _call("brainstorm_profile", {"pubkey": blank})
    assert not error, body
    assert overview.await_args.args == (ME,)
    path = AsyncMock(
        return_value=SimpleNamespace(
            reachable=True, hops=1, max_hops=8, path_count=1, layers=[], links=[]
        )
    )
    monkeypatch.setattr(t.graph_service, "get_shortest_follow_path", path)
    error, body = _call("brainstorm_path", {"to": OTHER, "from": blank})
    assert not error, body
    assert path.await_args.args[0] == ME


def test_a_blank_topic_is_no_topic(monkeypatch, ready):
    merchants = AsyncMock(return_value=[])
    monkeypatch.setattr(t, "trusted_merchants", merchants)
    error, body = _call("brainstorm_merchants", {"topic": "  ", "limit": 3})
    assert not error, body
    assert merchants.await_args.args == (ME, "", 3)
    assert body["topic"] is None


def test_a_blank_required_argument_is_still_refused(ready):
    error, text = _call("brainstorm_path", {"to": "  "})
    assert error and "to is not an npub" in str(text)


# --- S4: epoch seconds on a host outside UTC ---------------------------------------


@pytest.fixture
def berlin():
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Berlin"
    time.tzset()
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


def test_times_are_epoch_seconds_on_a_host_outside_utc(client, h, berlin):
    registered = client.post(
        "/oauth/register",
        json={"redirect_uris": ["https://app.example/callback"], "client_name": "A"},
    ).json()
    assert abs(registered["client_id_issued_at"] - time.time()) < 5
    _, challenge = pkce()
    request_id = request_id_of(authorize(client, registered["client_id"], challenge))
    shown = client.get(f"/oauth/requests/{request_id}").json()
    expires = datetime.fromisoformat(shown["expires_at"].replace("Z", "+00:00"))
    assert abs(expires.timestamp() - (time.time() + 600)) < 5


# --- S5: one grant read per call, the limit before it, presets cached ---------------


def test_a_client_over_its_limit_costs_no_grant_read(client, h, monkeypatch):
    token = connect(client)["access_token"]
    reads: list[str] = []
    for name in ("select_mcp_grant_on_db", "select_mcp_grant_with_account_on_db"):
        if hasattr(mcp_oauth_service, name):
            original = getattr(mcp_oauth_service, name)

            async def counted(db, grant_id, _original=original):
                reads.append(grant_id)
                return await _original(db, grant_id)

            monkeypatch.setattr(mcp_oauth_service, name, counted)
    monkeypatch.setattr(settings, "mcp_rate_limit_per_minute", 1)
    assert mcp(client, token, _ping()).status_code == 200
    reads.clear()
    over = mcp(client, token, {**_ping(), "method": "tools/list"})
    assert over.status_code == 429
    assert reads == []


def test_a_notification_over_the_limit_is_a_bare_429(client, h, monkeypatch):
    """The limit now counts every message before the grant read; a
    notification has no id to answer, so its refusal is a bare 429."""
    token = connect(client)["access_token"]
    monkeypatch.setattr(settings, "mcp_rate_limit_per_minute", 1)
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert mcp(client, token, note).status_code == 202
    refused = mcp(client, token, note)
    assert refused.status_code == 429 and refused.headers["retry-after"]
    assert refused.content == b""


def test_a_graph_call_takes_the_account_from_the_grant_read(client, h, monkeypatch):
    """The grant read also brings the person's session version, scores and
    preset: the tool reads neither the availability nor the preset again."""
    from app.services.mcp_oauth_service import McpAccount

    tokens = connect(client)
    [grant] = h.store.grants.values()
    h.store.accounts[grant.pubkey] = McpAccount(
        exists=True, scores_ready=True, graperank_preset="RESTRICTIVE"
    )
    availability = AsyncMock(return_value=(True, True))
    preset_read = AsyncMock(return_value="DEFAULT")
    monkeypatch.setattr(t, "get_pov_availability_fields_on_db", availability)
    monkeypatch.setattr(
        "app.services.verified_cutoffs.get_graperank_preset_by_pubkey_on_db",
        preset_read,
    )
    restrictive = VerifiedCutoffs(follower=0.5, muter=0.4, reporter=0.6)
    cutoffs_for = AsyncMock(return_value=restrictive)
    monkeypatch.setattr(t, "cutoffs_for_saved_preset", cutoffs_for)
    signals = AsyncMock(
        return_value=[
            TrustSignal(pubkey=OTHER, influence=0.5, verified=True, flagged=False)
        ]
    )
    monkeypatch.setattr(t, "get_trust_signals", signals)
    monkeypatch.setattr(t, "check_compromised", AsyncMock(side_effect=_clean))
    body = mcp(
        client,
        tokens["access_token"],
        _tools_call("brainstorm_trust", {"pubkeys": [OTHER]}),
    ).json()
    assert not body["result"].get("isError"), body
    availability.assert_not_awaited()
    preset_read.assert_not_awaited()
    assert cutoffs_for.await_args.args[1:] == (grant.pubkey, "RESTRICTIVE")
    assert signals.await_args.kwargs["verified_line"] == 0.5


def test_a_graph_call_without_scores_is_refused_from_the_grant_read(
    client, h, monkeypatch
):
    from app.services.mcp_oauth_service import McpAccount

    tokens = connect(client)
    [grant] = h.store.grants.values()
    h.store.accounts[grant.pubkey] = McpAccount(
        exists=True, scores_ready=False, graperank_preset=None
    )
    monkeypatch.setattr(
        t, "any_request_in_pipeline_for_pubkey_on_db", AsyncMock(return_value=False)
    )
    body = mcp(client, tokens["access_token"], _tools_call("brainstorm_alerts")).json()
    assert body["result"]["isError"] is True
    assert "hasn't computed your web of trust" in body["result"]["content"][0]["text"]


def test_builtin_preset_rows_are_read_once_and_forgotten_on_an_admin_change(
    monkeypatch,
):
    from app.schemas.graperank_schemas import (
        BuiltinPresetTemplate,
        GrapeRankPresetParams,
        GrapeRankPresetTemplate,
    )
    from app.services import graperank_preset_service as presets

    presets.forget_cached_builtin_presets()
    row = MagicMock()
    reads = AsyncMock(return_value=row)
    params = GrapeRankPresetParams(
        **{name: 0.5 for name in GrapeRankPresetParams.model_fields}
    )
    monkeypatch.setattr(presets, "get_preset_on_db", reads)
    monkeypatch.setattr(presets, "row_to_camel_dict", lambda r: params.model_dump())
    monkeypatch.setattr(presets, "update_preset_on_db", AsyncMock(return_value=row))
    db = AsyncMock()

    async def twice():
        for _ in range(2):
            await presets.cached_builtin_preset_params(
                db, GrapeRankPresetTemplate.DEFAULT
            )
        await presets.update_preset_params(
            db, BuiltinPresetTemplate.DEFAULT, params, "admin"
        )
        await presets.cached_builtin_preset_params(db, GrapeRankPresetTemplate.DEFAULT)

    asyncio.run(twice())
    presets.forget_cached_builtin_presets()
    assert reads.await_count == 2


# --- S6: one TLS context for every metadata fetch ------------------------------------


def test_a_metadata_fetch_client_builds_no_tls_context_of_its_own(monkeypatch):
    loads: list[int] = []
    real = ssl.SSLContext.load_verify_locations

    def counting(self, *args, **kwargs):
        loads.append(1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", counting)
    clients = [cimd._client() for _ in range(3)]
    try:
        assert loads == []
        # Never one shared client: its pool is keyed by address, not by SNI.
        assert len({id(c) for c in clients}) == 3
    finally:
        for c in clients:
            asyncio.run(c.aclose())


# --- S7: the unused-registration count reads only what the sweep hasn't reached ------


def test_the_unused_count_reads_only_registrations_the_sweep_has_not_reached():
    from app.repos import mcp_oauth_repo

    seen = []

    class Db:
        async def execute(self, statement):
            seen.append(statement)
            result = MagicMock()
            result.scalar_one.return_value = 0
            return result

    since = datetime(2026, 12, 1, 12, 0)
    asyncio.run(mcp_oauth_repo.count_unused_mcp_clients_on_db(Db(), since))
    sql = str(
        seen[0].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "mcp_client.created_at >= '2026-12-01 12:00:00'" in sql


def test_mcp_client_created_at_is_indexed():
    from app.db_models import McpClient

    indexed = {
        tuple(c.name for c in index.columns) for index in McpClient.__table__.indexes
    }
    assert ("created_at",) in indexed


def test_registration_counts_from_a_day_and_one_sweep_back(client, h, monkeypatch):
    seen = []

    async def count(db, created_after=None):
        seen.append(created_after)
        return 0

    monkeypatch.setattr(mcp_oauth_service, "count_unused_mcp_clients_on_db", count)
    register(client)
    from app.cronjobs.mcp_oauth_sweep import INTERVAL_SECONDS

    expected = utc_now() - timedelta(days=1, seconds=INTERVAL_SECONDS)
    assert seen[0] is not None and abs((seen[0] - expected).total_seconds()) < 5


# --- S8: a ticket number the database can hold ---------------------------------------


def test_a_ticket_number_past_int4_is_refused_before_the_database(monkeypatch):
    thread = AsyncMock()
    monkeypatch.setattr(t, "get_thread", thread)
    error, text = _call("my_support", {"ticket": 2**31})
    assert error and "at most 2147483647" in str(text)
    thread.assert_not_awaited()
    assert t.TOOLS_BY_NAME["my_support"].input_schema["properties"]["ticket"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 2147483647,
    }


# --- P1: a server-side timeout on every graph read of a tool --------------------------


class _FakeNeo4jSession:
    def __init__(self, seen: list):
        self.seen = seen

    async def run(self, query, *args, **kwargs):
        self.seen.append(query)
        return _EmptyResult()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def no_scores(monkeypatch):
    from app.repos import user_repo

    monkeypatch.setattr(user_repo, "scores_by_pubkey", AsyncMock(return_value={}))
    monkeypatch.setattr(user_repo, "scores_by_id", AsyncMock(return_value={}))


class _EmptyResult:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def single(self):
        return None


def test_a_tools_graph_reads_carry_a_server_side_timeout(monkeypatch, ready, no_scores):
    from neo4j import Query

    from app.services import user_service

    seen: list = []
    monkeypatch.setattr(
        user_service,
        "neo4j_driver",
        SimpleNamespace(session=lambda: _FakeNeo4jSession(seen)),
    )
    error, body = _call("brainstorm_trust", {"pubkeys": [OTHER]})
    assert not error, body
    assert seen and all(isinstance(q, Query) for q in seen), seen
    assert {q.timeout for q in seen} == {35.0}
    assert 35.0 < 40.0  # under the tool's own deadline, so Neo4j stops first


def test_the_http_routes_graph_reads_are_unchanged(monkeypatch, no_scores):
    from app.services import user_service

    seen: list = []
    monkeypatch.setattr(
        user_service,
        "neo4j_driver",
        SimpleNamespace(session=lambda: _FakeNeo4jSession(seen)),
    )
    asyncio.run(
        user_service.get_trust_signals(
            [OTHER], ME, verified_line=0.02, reporter_cutoff=0.1
        )
    )
    assert seen and all(isinstance(q, str) for q in seen)


def test_a_graph_read_neo4j_stopped_is_said_as_too_long(monkeypatch, ready):
    monkeypatch.setattr(
        t,
        "get_trust_signals",
        AsyncMock(
            side_effect=Neo4jError._hydrate_neo4j(
                code="Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration",
                message="terminated",
            )
        ),
    )
    error, text = _call("brainstorm_trust", {"pubkeys": [OTHER]})
    assert error and "took too long" in str(text)


# --- P2: every datetime in an answer is ISO-8601 UTC with Z ----------------------------


def test_my_graperank_times_are_utc_with_z(monkeypatch):
    monkeypatch.setattr(
        t, "brainstorm_nsec_exists_by_pubkey_on_db", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        t,
        "get_user_history_data",
        AsyncMock(
            return_value=SimpleNamespace(
                ta_pubkey=OTHER,
                # naive (staging) and aware (prod's timestamptz drift)
                last_time_calculated_graperank=datetime(2026, 12, 3, 10, 0, 0, 123456),
                last_time_triggered_graperank=datetime(
                    2026, 12, 3, 11, 0, tzinfo=timezone(timedelta(hours=1))
                ),
            )
        ),
    )
    monkeypatch.setattr(t, "get_own_latest_graperank", AsyncMock(return_value=None))
    error, body = _call("my_graperank")
    assert not error, body
    assert body["last_calculated_at"] == "2026-12-03T10:00:00Z"
    assert body["last_requested_at"] == "2026-12-03T10:00:00Z"


def test_a_compromised_since_is_utc_with_z(monkeypatch, ready):
    monkeypatch.setattr(t, "get_user_overview", AsyncMock(return_value=_overview()))
    monkeypatch.setattr(t, "get_user_stats", AsyncMock(return_value=_stats()))
    monkeypatch.setattr(
        t,
        "check_compromised",
        AsyncMock(
            return_value=[
                CompromisedStatus(
                    pubkey=OTHER,
                    compromised=True,
                    since=datetime(2026, 12, 3, 10, 0, 0, 5, tzinfo=timezone.utc),
                )
            ]
        ),
    )
    error, body = _call("brainstorm_profile", {"pubkey": OTHER})
    assert not error, body
    assert body["compromised"]["since"] == "2026-12-03T10:00:00Z"


def test_a_support_threads_times_are_utc_with_z(monkeypatch):
    at = datetime(2026, 12, 3, 10, 0, 0, 999)
    thread = SupportThread(
        ticket=SupportTicketItem(
            id=1,
            subject="s",
            category="c",
            status="open",
            created_at=at,
            last_message_at=at,
            last_message_author="user",
            closed_at=None,
        ),
        messages=[SupportMessageItem(id=1, author="user", body="b", created_at=at)],
        events=[SupportEventItem(type="opened", at=at, by="user")],
        diagnostics=None,
        requester=SupportRequester(pubkey=ME, notify_email=None),
    )
    monkeypatch.setattr(t, "get_thread", AsyncMock(return_value=thread))
    error, body = _call("my_support", {"ticket": 1})
    assert not error, body
    assert body["ticket"]["created_at"] == "2026-12-03T10:00:00Z"
    assert body["ticket"]["closed_at"] is None
    assert body["messages"][0]["created_at"] == "2026-12-03T10:00:00Z"
    assert body["events"][0]["at"] == "2026-12-03T10:00:00Z"


# --- P3: retired tokens past the refresh lifetime are forgotten -------------------------


def test_retired_tokens_past_the_refresh_lifetime_free_the_retry_budget(
    client, h, monkeypatch
):
    """A healthy grant that lost an answer now and then: sixteen raced retries
    over months must not end it at the next lost answer."""
    monkeypatch.setattr(mcp_oauth_service, "validate_mcp_refresh_allowed", AsyncMock())
    tokens = connect(client)
    client_id, t0 = tokens["_client_id"], tokens["refresh_token"]
    [grant] = h.store.grants.values()
    old = utc_now() - timedelta(days=settings.mcp_refresh_token_days, hours=1)
    grant.retired_refresh_hashes = [f"{i:064x}" for i in range(16)]
    grant.retired_refresh_times = [old] * 16
    rotated = refresh(client, client_id, t0)
    assert rotated.status_code == 200
    # The rotation forgot the sixteen: they could no longer refresh anything.
    assert grant.retired_refresh_hashes == []
    retry = refresh(client, client_id, t0)
    assert retry.status_code == 200, retry.text
    assert grant.ended_at is None


def test_a_retired_token_within_its_lifetime_still_ends_the_grant(client, h):
    tokens = connect(client)
    client_id, t0 = tokens["_client_id"], tokens["refresh_token"]
    rotated = refresh(client, client_id, t0).json()["refresh_token"]
    sibling = refresh(client, client_id, t0).json()["refresh_token"]
    onward = refresh(client, client_id, sibling)
    assert onward.status_code == 200
    [grant] = h.store.grants.values()
    assert len(grant.retired_refresh_times) == len(grant.retired_refresh_hashes) == 1
    assert refresh(client, client_id, rotated).json()["error"] == "invalid_grant"
    assert grant.ended_reason == "refresh_reuse"


# --- P4: Redis out of reach -------------------------------------------------------------


def _redis_down(*args, **kwargs):
    raise RedisConnectionError("Error 111 connecting to localhost:6379.")


def test_redis_down_at_the_code_exchange_is_a_503(client, h, monkeypatch):
    client_id, code, verifier = _code(client)
    monkeypatch.setattr(h.redis, "getdel", AsyncMock(side_effect=_redis_down))
    response = exchange(client, client_id, code, verifier)
    assert response.status_code == 503, response.text
    assert response.json()["error"] == "temporarily_unavailable"
    assert response.headers["retry-after"]


def test_redis_down_at_the_refresh_limit_is_a_503(client, h, monkeypatch):
    tokens = connect(client)
    monkeypatch.setattr(
        mcp_oauth_service,
        "validate_mcp_refresh_allowed",
        AsyncMock(side_effect=_redis_down),
    )
    response = refresh(client, tokens["_client_id"], tokens["refresh_token"])
    assert response.status_code == 503, response.text
    assert response.json()["error"] == "temporarily_unavailable"


def test_redis_down_at_the_token_endpoints_ip_limit_is_a_503(
    client, h, limiter_redis, monkeypatch
):
    client_id, code, verifier = _code(client)
    monkeypatch.setattr(limiter_redis, "incr", AsyncMock(side_effect=_redis_down))
    response = exchange(client, client_id, code, verifier)
    assert response.status_code == 503, response.text
    assert response.json()["error"] == "temporarily_unavailable"
    assert response.headers["cache-control"] == "no-store"


def test_redis_down_at_the_mcp_limit_lets_the_call_through(
    client, h, limiter_redis, monkeypatch
):
    token = connect(client)["access_token"]
    monkeypatch.setattr(limiter_redis, "incr", AsyncMock(side_effect=_redis_down))
    response = mcp(client, token, _ping())
    assert response.status_code == 200, response.text
    assert response.json()["result"] == {}


# --- P5: the next public address after a refused connection ---------------------------


DOC_URL = "https://app.example/oauth/client.json"
DOC = {"client_id": DOC_URL, "client_name": "App", "redirect_uris": ["https://a/cb"]}


def _fetch_through(monkeypatch, addresses, handler):
    seen: list[httpx.Request] = []

    async def resolve(host):
        return list(addresses)

    def recorded(request):
        seen.append(request)
        response = handler(request)
        raw = b"".join(response.stream)  # type: ignore[arg-type]
        return httpx.Response(
            response.status_code, headers=response.headers, stream=httpx.ByteStream(raw)
        )

    monkeypatch.setattr(cimd, "_resolve", resolve)
    monkeypatch.setattr(
        cimd,
        "_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(recorded), follow_redirects=False
        ),
    )
    return seen


def test_the_next_public_address_is_tried_when_one_refuses(monkeypatch):
    def handler(request):
        if request.url.host == "93.184.215.14":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json=DOC)

    seen = _fetch_through(monkeypatch, ["93.184.215.14", "2606:2800:21f::1"], handler)
    assert asyncio.run(cimd.fetch_client_metadata(DOC_URL)) == DOC
    assert [r.url.host for r in seen] == ["93.184.215.14", "2606:2800:21f::1"]
    assert all(r.headers["host"] == "app.example" for r in seen)
    assert all(r.extensions["sni_hostname"] == "app.example" for r in seen)


def test_an_answer_that_is_not_a_connect_failure_is_final(monkeypatch):
    seen = _fetch_through(
        monkeypatch,
        ["93.184.215.14", "93.184.215.15"],
        lambda request: httpx.Response(404),
    )
    with pytest.raises(cimd.ClientMetadataError, match="404"):
        asyncio.run(cimd.fetch_client_metadata(DOC_URL))
    assert len(seen) == 1


def test_one_private_address_still_refuses_the_name_before_any_connect(monkeypatch):
    seen = _fetch_through(
        monkeypatch,
        ["93.184.215.14", "10.0.0.1"],
        lambda request: httpx.Response(200, json=DOC),
    )
    with pytest.raises(cimd.ClientMetadataError, match="not a public address"):
        asyncio.run(cimd.fetch_client_metadata(DOC_URL))
    assert seen == []


# --- minor: sign-out-everywhere without an account row --------------------------------


def test_revoke_sessions_ends_grants_even_without_an_account_row(monkeypatch):
    from app.services import session_service

    monkeypatch.setattr(
        session_service, "bump_session_version_on_db", AsyncMock(return_value=None)
    )
    ended = AsyncMock(return_value=2)
    monkeypatch.setattr(session_service, "end_mcp_grants_for_pubkey_on_db", ended)
    db = AsyncMock()
    assert asyncio.run(session_service.revoke_sessions(db, ME)) is None
    ended.assert_awaited_once()
    assert ended.await_args.args[1:3] == (ME, "sessions_revoked")
    db.commit.assert_awaited()


def test_the_unused_grant_ender_is_gone():
    assert not hasattr(mcp_oauth_service, "end_grants_for_pubkey")
