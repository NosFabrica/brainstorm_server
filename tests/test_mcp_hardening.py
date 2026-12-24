"""The fixes from the security review and the gate judges of story public-mcp/1,
on fakes (ADR public-mcp/0001 D15-D18; story public-mcp/1, handles H*).

Each test here failed on the code before its fix (the story's Checks record the
run). Names that only exist after the fix are imported inside the tests, so the
module still loads against the earlier code.
"""

import asyncio
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.services import mcp_oauth_service
from tests.mcp_harness import (
    approve,
    authorize,
    connect,
    install,
    mcp,
    pkce,
    query_of,
    refresh,
    register,
    request_id_of,
)

GRACE = 30


@pytest.fixture
def h(monkeypatch):
    monkeypatch.setattr(settings, "mcp_refresh_reuse_grace_seconds", GRACE)
    return install(monkeypatch)


def _ping():
    return {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def _only_grant(h):
    [grant] = h.store.grants.values()
    return grant


# --- 1 and 3: one retry per rotation, a sibling, never forgetting ------------------


def test_a_second_retry_of_one_token_ends_the_grant(client, h):
    """A thief holding the replaced token can't retry it twice: the second
    presentation within the same rotation is reuse, not a lost answer."""
    tokens = connect(client)
    client_id, first = tokens["_client_id"], tokens["refresh_token"]
    rotated = refresh(client, client_id, first)
    sibling = refresh(client, client_id, first)
    assert rotated.status_code == 200 and sibling.status_code == 200
    again = refresh(client, client_id, first)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    grant = _only_grant(h)
    assert grant.ended_reason == "refresh_reuse"
    for answer in (rotated, sibling):
        assert (
            refresh(client, client_id, answer.json()["refresh_token"]).status_code
            == 400
        )
        assert mcp(client, answer.json()["access_token"], _ping()).status_code == 401


def test_a_thief_retrying_twice_cannot_make_the_grant_forget_the_clients_token(
    client, h
):
    """The review's case: the client rotates T0 to T1; a thief presents T0
    twice within the grace. Before the fix the second retry forgot T1, so the
    client's T1 came back as an unknown token and the thief kept the grant."""
    tokens = connect(client)
    client_id, t0 = tokens["_client_id"], tokens["refresh_token"]
    t1 = refresh(client, client_id, t0).json()["refresh_token"]
    thief = [refresh(client, client_id, t0), refresh(client, client_id, t0)]
    client_next = refresh(client, client_id, t1)
    assert client_next.status_code == 400
    grant = _only_grant(h)
    assert grant.ended_at is not None and grant.ended_reason == "refresh_reuse"
    for answer in thief:
        if answer.status_code == 200:
            body = answer.json()
            assert refresh(client, client_id, body["refresh_token"]).status_code == 400
            assert mcp(client, body["access_token"], _ping()).status_code == 401


def test_a_thief_cycling_retries_cannot_make_the_grant_forget_the_clients_token(
    client, h
):
    """Retry, rotate, retry, rotate: every token invalidated on the way is
    remembered, so the client's own token still ends the grant."""
    tokens = connect(client)
    client_id, t0 = tokens["_client_id"], tokens["refresh_token"]
    t1 = refresh(client, client_id, t0).json()["refresh_token"]  # the client
    t2 = refresh(client, client_id, t0).json()["refresh_token"]  # thief's retry
    refresh(client, client_id, t2)  # the thief rotates (T1 invalidated)
    t4 = refresh(client, client_id, t2)  # the thief retries its own previous
    if t4.status_code == 200:
        refresh(client, client_id, t4.json()["refresh_token"])
    assert refresh(client, client_id, t1).status_code == 400
    grant = _only_grant(h)
    assert grant.ended_at is not None and grant.ended_reason == "refresh_reuse"


@pytest.mark.parametrize("keep", ["rotation", "retry"])
def test_keeping_either_answer_of_a_duplicate_refresh_keeps_the_grant(client, h, keep):
    """Two refreshes with one token (a client that sent it twice, serialised
    by the grant lock): whichever answer the client keeps works, and the one it
    dropped ends the grant if it ever comes back."""
    tokens = connect(client)
    client_id, t0 = tokens["_client_id"], tokens["refresh_token"]
    answers = {
        "rotation": refresh(client, client_id, t0).json(),
        "retry": refresh(client, client_id, t0).json(),
    }
    kept, dropped = (
        answers[keep],
        answers["retry" if keep == "rotation" else "rotation"],
    )
    onward = refresh(client, client_id, kept["refresh_token"])
    assert onward.status_code == 200, onward.text
    grant = _only_grant(h)
    assert grant.ended_at is None
    assert mcp(client, onward.json()["access_token"], _ping()).status_code == 200
    assert refresh(client, client_id, dropped["refresh_token"]).status_code == 400
    assert grant.ended_reason == "refresh_reuse"


class _InterleavedGrants:
    """One grant behind a real asyncio lock, held from `lock` until that
    caller's commit (or rollback), as `SELECT ... FOR UPDATE` holds a row."""

    def __init__(self, grant) -> None:
        self.grant = grant
        self.row_lock = asyncio.Lock()
        self.a_locked = asyncio.Event()
        self.b_found_while_a_held = False

    def db(self, name: str):
        outer = self

        class Db:
            holds = False

            async def commit(self):
                if self.holds:
                    self.holds = False
                    outer.row_lock.release()

            rollback = commit

        db = Db()
        db.name = name  # type: ignore[attr-defined]
        return db

    async def find(self, db, refresh_hash):
        if db.name == "B":
            # B looks the token up while A holds the row (before A commits).
            await self.a_locked.wait()
            self.b_found_while_a_held = self.row_lock.locked()
        g = self.grant
        held = (g.refresh_hash, g.sibling_refresh_hash, g.prev_refresh_hash)
        if refresh_hash in held or refresh_hash in g.retired_refresh_hashes:
            return g.id
        return None

    async def lock(self, db, grant_id):
        await self.row_lock.acquire()
        db.holds = True
        if db.name == "A":
            self.a_locked.set()
            await asyncio.sleep(0)  # let B run its lookup now
        return self.grant


@pytest.mark.parametrize("keep", ["A", "B"])
def test_two_refreshes_interleaved_on_the_lock_keep_the_grant(monkeypatch, keep):
    """The review's race, step by step: A and B present T0 together; B finds
    the grant while A holds it, waits, and reads A's rotation once A commits.
    B is then the first retry: a sibling. Whichever answer the client keeps
    works; the other, presented later, ends the grant."""
    from unittest.mock import AsyncMock

    from app.db_models import McpGrant
    from app.utils.datetimes import utc_now
    from tests.mcp_harness import Store

    t0 = mcp_oauth_service.REFRESH_TOKEN_PREFIX + "a" * 43
    grant = McpGrant(
        id="ab" * 16,
        pubkey="cd" * 32,
        client_id="bmc_" + "x" * 22,
        client_name="App",
        redirect_uri="https://app.example/callback",
        refresh_hash=mcp_oauth_service._sha256(t0),
        retired_refresh_hashes=[],
        refresh_expires_at=utc_now() + timedelta(days=30),
        session_version=0,
    )
    rows = _InterleavedGrants(grant)
    store = Store(grants={grant.id: grant})
    for name, value in {
        "find_mcp_grant_id_by_refresh_hash_on_db": rows.find,
        "lock_mcp_grant_on_db": rows.lock,
        "rotate_mcp_refresh_on_db": store.rotate,
        "add_mcp_refresh_sibling_on_db": store.add_sibling,
        "end_mcp_grant_on_db": store.end,
        "select_session_version_on_db": store.session_version,
        "validate_mcp_refresh_allowed": AsyncMock(),
    }.items():
        monkeypatch.setattr(mcp_oauth_service, name, value)
    monkeypatch.setattr(settings, "mcp_refresh_reuse_grace_seconds", GRACE)
    form = {"refresh_token": t0}

    async def race():
        return await asyncio.gather(
            mcp_oauth_service.refresh(rows.db("A"), form, grant.client_id),
            mcp_oauth_service.refresh(rows.db("B"), form, grant.client_id),
        )

    a, b = asyncio.run(race())
    assert rows.b_found_while_a_held
    assert grant.ended_at is None
    assert grant.prev_refresh_hash == mcp_oauth_service._sha256(t0)
    assert grant.refresh_hash == mcp_oauth_service._sha256(a["refresh_token"])
    assert grant.sibling_refresh_hash == mcp_oauth_service._sha256(b["refresh_token"])

    kept, dropped = (a, b) if keep == "A" else (b, a)

    async def then(token):
        return await mcp_oauth_service.refresh(
            rows.db("C"), {"refresh_token": token}, grant.client_id
        )

    onward = asyncio.run(then(kept["refresh_token"]))
    assert onward["refresh_token"] and grant.ended_at is None
    with pytest.raises(mcp_oauth_service.OAuthError):
        asyncio.run(then(dropped["refresh_token"]))
    assert grant.ended_reason == "refresh_reuse"


# --- 4: no open redirector for web callbacks --------------------------------------

EVIL = "https://evil.example/x"


@pytest.mark.parametrize(
    "params",
    [
        {"response_type": None},
        {"response_type": "token"},
        {"code_challenge_method": "plain"},
        {"code_challenge": "short"},
        {"resource": "https://other.example"},
    ],
)
def test_an_authorize_fault_on_a_web_callback_is_a_page_not_a_redirect(
    client, h, params
):
    """RFC 9700 § 4.11.2: anyone may register https://evil/x anonymously, so a
    fault there would make the MCP's domain a redirector. It's a page instead."""
    client_id = register(client, [EVIL])
    _, challenge = pkce()
    response = authorize(client, client_id, challenge, redirect_uri=EVIL, **params)
    assert response.status_code == 400
    assert "location" not in response.headers
    assert response.headers["content-type"].startswith("text/html")
    assert "error=" not in response.text
    assert h.redis.keys_like("oauth:req:") == []


@pytest.mark.parametrize(
    "callback",
    ["http://127.0.0.1:43123/cb", "cursor://anysphere.cursor-retrieval/oauth/callback"],
)
def test_an_authorize_fault_on_a_loopback_or_app_callback_still_goes_back(
    client, h, callback
):
    client_id = register(client, [callback])
    _, challenge = pkce()
    response = authorize(
        client, client_id, challenge, redirect_uri=callback, response_type="token"
    )
    assert response.status_code == 302
    assert response.headers["location"].startswith(callback + "?")
    assert (
        query_of(response.headers["location"])["error"] == "unsupported_response_type"
    )


def test_a_web_callback_still_gets_the_persons_deny(client, h):
    """A Deny is a signed-in person's click, not a stranger's link: it goes back."""
    client_id = register(client, [EVIL])
    _, challenge = pkce()
    request_id = request_id_of(
        authorize(client, client_id, challenge, redirect_uri=EVIL)
    )
    assert approve(client, request_id, approve=False).startswith(
        EVIL + "?error=access_denied"
    )


# --- 5: unauthenticated storage growth --------------------------------------------


def test_registration_is_limited_per_ip_per_hour(client, h, monkeypatch):
    monkeypatch.setattr(settings, "oauth_register_rate_limit_per_hour", 10)
    for _ in range(10):
        register(client)
    over = client.post(
        "/oauth/register", json={"redirect_uris": ["https://app.example/cb"]}
    )
    assert over.status_code == 429
    assert int(over.headers["retry-after"]) > 60
    assert len(h.store.clients) == 10


def test_metadata_document_fetches_are_limited_per_ip(client, h):
    _, challenge = pkce()
    for n in range(30):
        page = authorize(client, f"https://app{n}.example/client.json", challenge)
        assert page.status_code == 400  # the fake answers 404 for each
    over = authorize(client, "https://app30.example/client.json", challenge)
    assert over.status_code == 429
    assert "retry-after" in over.headers
    assert len(h.fetches) == 30


def test_a_cached_metadata_document_is_not_counted(client, h):
    doc_id = "https://app.example/client.json"
    h.documents[doc_id] = {
        "client_id": doc_id,
        "client_name": "App",
        "redirect_uris": ["https://app.example/callback"],
    }
    _, challenge = pkce()
    for _ in range(40):
        request_id_of(authorize(client, doc_id, challenge))
    assert len(h.fetches) == 1


def test_registration_stops_with_503_past_the_unused_cap(client, h, monkeypatch):
    monkeypatch.setattr(settings, "mcp_max_unused_clients", 3)
    for _ in range(3):
        register(client)
    over = client.post(
        "/oauth/register", json={"redirect_uris": ["https://app.example/cb"]}
    )
    assert over.status_code == 503
    assert over.json()["error"] == "temporarily_unavailable"
    assert int(over.headers["retry-after"]) > 0
    assert len(h.store.clients) == 3


def test_a_used_registration_does_not_count_toward_the_cap(client, h, monkeypatch):
    monkeypatch.setattr(settings, "mcp_max_unused_clients", 1)
    connect(client)  # registered, and now used by a grant
    register(client)


def test_registration_refuses_callbacks_over_2kb_in_all(client, h):
    long = "https://app.example/" + "a" * 1100
    response = client.post(
        "/oauth/register", json={"redirect_uris": [long, long + "b"]}
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


def test_a_metadata_document_with_callbacks_over_2kb_gets_a_page(client, h):
    doc_id = "https://app.example/client.json"
    long = "https://app.example/" + "a" * 1100
    h.documents[doc_id] = {
        "client_id": doc_id,
        "redirect_uris": [long, long + "b"],
    }
    _, challenge = pkce()
    page = authorize(client, doc_id, challenge, redirect_uri=long)
    assert page.status_code == 400 and "location" not in page.headers


# --- 6: the app-scheme policy (contract addendum 2) --------------------------------


@pytest.mark.parametrize(
    "uri",
    [
        "microsoft-edge:https://evil.example/",
        "microsoft-edge-holographic:https://evil.example/",
        "x-safari-https://evil.example/",
        "googlechrome://evil.example/",
        "googlechromes://evil.example/",
        "firefox:https://evil.example/",
        "firefox-private://evil.example/",
        "opera-http://evil.example/",
        "brave://settings",
        "edge://settings",
        "ms-msdt:/id",
        "ms-word:ofe|u|https://evil.example/a.docx",
        "search-ms:query=x",
        "search:query=x",
        "itms-services://?action=download-manifest",
        "itms-apps://x",
        "shell:startup",
        "jar:https://evil.example/a.jar!/",
        "res://x.dll/1",
        "facetime://123",
        "facetime-audio://123",
        "skype:echo123?call",
        "steam://run/1",
        "x-apple-reminderkit://x",
        "smb://host/share",
        "nfs://host/x",
        "afp://host/x",
        "ldap://host/x",
        "telnet://host",
        "ssh://host",
        "callto:x",
        "sip:x@example.com",
        "sips:x@example.com",
        "vnc://host",
        "rdp://host",
        "webcal://host/x",
        "irc://host/x",
        "magnet:?xt=urn:btih:x",
        "market://details?id=x",
        "itunes://x",
        # Neither reverse-DNS nor on MCP_APP_SCHEMES:
        "myapp://callback",
        "ab:/x",
    ],
)
def test_an_app_scheme_outside_the_policy_is_refused(uri):
    from app.services.mcp_redirect_uris import redirect_kind

    assert redirect_kind(uri) is None


@pytest.mark.parametrize(
    "uri",
    [
        "cursor://anysphere.cursor-retrieval/oauth/callback",
        "vscode://vscode.github-authentication/did-authenticate",
        "vscode-insiders://x/cb",
        "windsurf://codeium.windsurf/cb",
        "zed://oauth/callback",
        "com.example.app:/oauth2redirect",
        "io.github.someone.tool://cb",
    ],
)
def test_an_app_scheme_inside_the_policy_is_taken(uri):
    from app.services.mcp_redirect_uris import redirect_kind

    assert redirect_kind(uri) == "app"


@pytest.mark.parametrize(
    "uri",
    ["research.example.app:/cb", "shell.example.tool://cb", "steamy.example:/cb"],
)
def test_exact_blocked_names_do_not_refuse_a_longer_reverse_dns_scheme(uri):
    """`search`, `shell`, `res`, `steam` ... are exact names, as Brainstorm-UI
    reads the list (only `ms-`, `itms`, `x-apple` and the browser launchers are
    families), so the page never refuses a scheme the server accepted."""
    from app.services.mcp_redirect_uris import redirect_kind

    assert redirect_kind(uri) == "app"


def test_the_allow_list_is_a_setting(monkeypatch):
    from app.services.mcp_redirect_uris import redirect_kind

    assert redirect_kind("myapp://callback") is None
    monkeypatch.setattr(settings, "mcp_app_schemes", "cursor, myapp")
    assert redirect_kind("myapp://callback") == "app"
    assert redirect_kind("vscode://x/cb") is None
    # The blocklist wins over the allow-list.
    monkeypatch.setattr(settings, "mcp_app_schemes", "ms-word,shell")
    assert redirect_kind("ms-word:x") is None
    assert redirect_kind("shell:x") is None


@pytest.mark.parametrize(
    "uri, shown",
    [
        ("com.example.app:/oauth2redirect", "com.example.app:/oauth2redirect"),
        ("com.example.app:/cb?tenant=a", "com.example.app:/cb"),
        ("com.example.app:oauth2redirect", "com.example.app:oauth2redirect"),
        (
            "cursor://anysphere.cursor-retrieval/oauth/callback",
            "cursor://anysphere.cursor-retrieval",
        ),
        ("zed:///oauth/callback", "zed://"),
    ],
)
def test_an_opaque_app_callback_is_shown_whole(uri, shown):
    """No `//`: the host shown is the whole callback without its query, so a
    URI like `scheme:https://evil/` could never show as a bare `scheme:`."""
    from app.services.mcp_redirect_uris import redirect_host

    assert redirect_host(uri) == shown
    assert uri == shown or uri.startswith(shown + "/") or uri.startswith(shown + "?")


# --- 8: the consent request id stays out of the logs ------------------------------


def test_the_request_logger_never_writes_a_consent_request_id(client, h, monkeypatch):
    from app.core import request_log

    logger = MagicMock()
    monkeypatch.setattr(request_log, "logger", logger)
    client_id = register(client)
    _, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    assert client.get(f"/oauth/requests/{request_id}").status_code == 200
    logged = " ".join(str(c) for c in logger.mock_calls)
    assert "/oauth/requests/" in logged
    assert request_id not in logged


def test_the_access_log_redacts_the_request_id_and_secret_query_values():
    import logging

    from app.utils.log_redaction import redact_access_log

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        (
            "10.0.0.1:5555",
            "GET",
            "/oauth/requests/SECRETID?code=SECRETCODE&state=SECRETSTATE&x=1",
            "1.1",
            200,
        ),
        None,
    )
    assert redact_access_log(record) is True
    line = record.getMessage()
    assert "SECRETID" not in line and "SECRETCODE" not in line
    assert "SECRETSTATE" not in line and "x=1" in line


# --- J2: PostgreSQL down -----------------------------------------------------------


def _db_down(*args, **kwargs):
    raise OperationalError("SELECT 1", {}, ConnectionRefusedError("refused"))


def test_the_token_endpoint_answers_503_and_mints_nothing_while_postgres_is_down(
    client, h, monkeypatch
):
    client_id = register(client)
    verifier, challenge = pkce()
    request_id = request_id_of(authorize(client, client_id, challenge))
    code = query_of(approve(client, request_id))["code"]
    monkeypatch.setattr(mcp_oauth_service, "select_session_version_on_db", _db_down)
    from tests.mcp_harness import exchange

    response = exchange(client, client_id, code, verifier)
    assert response.status_code == 503
    assert response.json()["error"] == "temporarily_unavailable"
    assert "access_token" not in response.text
    assert "retry-after" in response.headers
    assert h.store.grants == {}


def test_a_refresh_answers_503_while_postgres_is_down(client, h, monkeypatch):
    tokens = connect(client)
    grant = _only_grant(h)
    hash_before = grant.refresh_hash
    monkeypatch.setattr(mcp_oauth_service, "select_session_version_on_db", _db_down)
    response = refresh(client, tokens["_client_id"], tokens["refresh_token"])
    assert response.status_code == 503
    assert "refresh_token" not in response.json()
    assert grant.refresh_hash == hash_before


def test_the_mcp_answers_503_while_postgres_is_down(client, h, monkeypatch):
    tokens = connect(client)
    monkeypatch.setattr(
        mcp_oauth_service, "select_mcp_grant_with_account_on_db", _db_down
    )
    response = mcp(client, tokens["access_token"], _ping())
    assert response.status_code == 503
    assert "retry-after" in response.headers
    assert "result" not in response.json()


# --- J2: the sweep cronjob's DB error path ------------------------------------------


def test_the_sweep_logs_a_db_error_and_keeps_going(monkeypatch):
    from contextlib import asynccontextmanager

    from app.cronjobs import mcp_oauth_sweep

    class Stop(Exception):
        pass

    @asynccontextmanager
    async def broken_session():
        raise OperationalError("DELETE", {}, ConnectionRefusedError("refused"))
        yield  # pragma: no cover

    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise Stop

    logger = MagicMock()
    monkeypatch.setattr(settings, "mcp_enabled", True)
    monkeypatch.setattr(mcp_oauth_sweep, "db_session", broken_session)
    monkeypatch.setattr(mcp_oauth_sweep.asyncio, "sleep", sleep)
    monkeypatch.setattr(mcp_oauth_sweep, "logger", logger)
    with pytest.raises(Stop):
        asyncio.run(mcp_oauth_sweep.mcp_oauth_sweep_cronjob())
    # Two rounds, each failed and logged, and the loop slept on after each.
    assert sleeps == [mcp_oauth_sweep.INTERVAL_SECONDS] * 2
    assert logger.error.call_count == 2
    assert "errored" in str(logger.error.call_args)


def test_registration_default_leaves_room_for_an_app_on_shared_egress():
    # A hosted app registers per user from a few addresses: the default must not be a per-hour trickle.
    assert settings.oauth_register_rate_limit_per_hour >= 600
