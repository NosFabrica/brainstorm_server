"""Native-app callbacks (RFC 8252 private-use schemes) and the redirect URI
rules for every kind, on fakes (ADR public-mcp/0001 D7, D13; story
public-mcp/1, handles N*)."""

import pytest

from app.core.config import settings
from app.services.mcp_redirect_uris import (
    BLOCKED_SCHEMES,
    is_allowed_redirect_uri,
    redirect_host,
    redirect_kind,
    redirect_uri_matches,
    with_params,
)
from tests.mcp_harness import (
    approve,
    authorize,
    exchange,
    install,
    mcp,
    pkce,
    query_of,
    register,
    request_id_of,
)

CURSOR = "cursor://anysphere.cursor-retrieval/oauth/callback"
VSCODE = "vscode://vscode.github-authentication/did-authenticate"
ANDROID = "com.example.app:/oauth2redirect"


@pytest.fixture
def h(monkeypatch):
    return install(monkeypatch)


def _ping():
    return {"jsonrpc": "2.0", "id": 1, "method": "ping"}


# --- the rules, pure ----------------------------------------------------------------


@pytest.mark.parametrize(
    "uri, kind, host",
    [
        ("https://app.example/callback", "web", "app.example"),
        ("https://app.example:8443/cb?x=1", "web", "app.example:8443"),
        ("http://localhost/callback", "loopback", "localhost"),
        ("http://127.0.0.1:53682/callback", "loopback", "127.0.0.1:53682"),
        ("http://[::1]/callback", "loopback", "[::1]"),
        ("http://[::1]:8080/cb", "loopback", "[::1]:8080"),
        (CURSOR, "app", "cursor://anysphere.cursor-retrieval"),
        (VSCODE, "app", "vscode://vscode.github-authentication"),
        # Opaque (no `//`): the whole callback without its query (review fix 6).
        (ANDROID, "app", ANDROID),
        ("com.example.app:oauth2redirect", "app", "com.example.app:oauth2redirect"),
        ("com.example.app:/cb?x=1", "app", "com.example.app:/cb"),
        ("my-app+x.y://cb", "app", "my-app+x.y://cb"),
        ("a.b:/x", "app", "a.b:/x"),
    ],
)
def test_each_kind_of_callback_and_how_it_is_shown(uri, kind, host):
    assert redirect_kind(uri) == kind
    assert redirect_host(uri) == host


REFUSED = [
    # Schemes a browser, the OS or an extension handles itself: every one of
    # the contract's list, in a shape that would otherwise pass.
    *[
        f"{scheme}://host/callback"
        for scheme in sorted(BLOCKED_SCHEMES - {"https"})  # https is `web`
    ],
    *[f"{scheme}:payload" for scheme in sorted(BLOCKED_SCHEMES)],
    "javascript:alert(1)",
    "javascript://%0aalert(1)",
    "data:text/html,<script>alert(1)</script>",
    "file:///etc/passwd",
    "vbscript:msgbox(1)",
    "view-source:https://app.example/",
    # Uppercase and mixed-case tricks: refused, never lowercased into a match.
    "JavaScript:alert(1)",
    "JAVASCRIPT:alert(1)",
    "Cursor://anysphere.cursor-retrieval/oauth/callback",
    "HTTPS://app.example/callback",
    "Https://app.example/callback",
    "HTTP://localhost/callback",
    # http(s) lookalikes: no host, http off loopback, a loopback lookalike.
    "https:app.example/callback",
    "https:/app.example/callback",
    "https:///app.example/callback",
    "http:/localhost/callback",
    "http://app.example/callback",
    "http://localhost.evil.example/callback",
    "http://127.0.0.2/callback",
    "http://[::2]/callback",
    "http://0.0.0.0/callback",
    # Whitespace and controls anywhere.
    " cursor://x/cb",
    "cursor://x/cb ",
    "cursor://x/c b",
    "cursor://x/cb\t",
    "cursor://x/cb\n",
    "java\tscript:alert(1)",
    "java\nscript:alert(1)",
    "cursor://x/cb\x00",
    "cursor://x/cb\x7f",
    # Fragments, even empty ones.
    "cursor://x/cb#frag",
    "cursor://x/cb#",
    "https://app.example/cb#",
    "com.example.app:/oauth2redirect#x",
    # Userinfo, backslashes, non-ASCII.
    "cursor://user@x/cb",
    "cursor://user:pw@x/cb",
    "https://app.example\\@evil.example/cb",
    "cursor://x/cb\\..\\",
    "cursor://x/café",
    "cursor://xn--caf-dma/caf\u00e9",
    # Scheme shapes outside ^[a-z][a-z0-9+.-]{1,63}$.
    "a://x/cb",
    "1app://x/cb",
    "my_app://x/cb",
    "-app://x/cb",
    "+app://x/cb",
    "a" * 65 + "://x/cb",
    # Nothing after the scheme, relative, schemeless.
    "cursor:",
    "cursor://",
    "/relative/callback",
    "//app.example/callback",
    "javascript%3Aalert(1)",
    "",
    "x" * 2049,
]


@pytest.mark.parametrize("uri", REFUSED)
def test_a_callback_outside_the_rules_is_refused(uri):
    assert redirect_kind(uri) is None
    assert not is_allowed_redirect_uri(uri)


def test_non_strings_are_refused():
    for value in (None, 1, ["https://app.example/cb"], {"u": 1}):
        assert not is_allowed_redirect_uri(value)


def test_the_longest_scheme_allowed_is_64_characters():
    # Reverse-DNS, so the length is all that is tested.
    assert redirect_kind("a." + "a" * 62 + "://x/cb") == "app"
    assert redirect_kind("a." + "a" * 63 + "://x/cb") is None


def test_an_app_callback_matches_exactly_and_loopback_on_any_port():
    registered = (CURSOR, ANDROID, "http://[::1]/callback")
    assert redirect_uri_matches(registered, CURSOR)
    assert redirect_uri_matches(registered, ANDROID)
    for near in (
        CURSOR + "/",
        CURSOR + "?x=1",
        CURSOR.replace("callback", "Callback"),
        "cursor://anysphere.cursor-retrieval:1234/oauth/callback",
        "cursor://anysphere.cursor-retrieval/oauth/callback/../callback",
        "com.example.app://oauth2redirect",
        "com.example.app:/oauth2redirect/",
    ):
        assert not redirect_uri_matches(registered, near), near
    assert redirect_uri_matches(registered, "http://[::1]:53682/callback")
    assert not redirect_uri_matches(registered, "http://[::1]:53682/other")
    assert not redirect_uri_matches(registered, "http://localhost:53682/callback")


def test_params_follow_the_callback_byte_for_byte():
    params = [("code", "c d"), ("state", "s&t")]
    assert with_params(CURSOR, params) == f"{CURSOR}?code=c+d&state=s%26t"
    with_query = "https://app.example/cb?tenant=a%20b&flag"
    assert with_params(with_query, params).startswith(with_query + "&code=")
    assert with_params(ANDROID + "?from=x", params).startswith(ANDROID + "?from=x&")


# --- over HTTP ----------------------------------------------------------------------


@pytest.mark.parametrize("uri", [CURSOR, VSCODE, ANDROID, "http://[::1]/callback"])
def test_registration_takes_native_app_callbacks(client, h, uri):
    response = client.post(
        "/oauth/register", json={"redirect_uris": [uri], "client_name": "Native"}
    )
    assert response.status_code == 201, response.text
    assert response.json()["redirect_uris"] == [uri]


@pytest.mark.parametrize(
    "uri",
    [
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "data:text/html,x",
        "file:///etc/passwd",
        "HTTPS://app.example/cb",
        "https:app.example/cb",
        "intent://x#Intent;end",
        "chrome-extension://abc/cb",
        "cursor://x/cb#frag",
        " cursor://x/cb",
        "cursor://x/c b",
    ],
)
def test_registration_refuses_a_dangerous_scheme_or_shape(client, h, uri):
    response = client.post("/oauth/register", json={"redirect_uris": [CURSOR, uri]})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"
    assert "app's own scheme" in response.json()["error_description"]
    assert h.store.clients == {}


def test_an_app_callback_is_shown_with_its_kind_and_exact_uri(client, h):
    client_id = register(client, [CURSOR])
    _, challenge = pkce()
    request_id = request_id_of(
        authorize(client, client_id, challenge, redirect_uri=CURSOR)
    )
    body = client.get(f"/oauth/requests/{request_id}").json()
    assert body["redirect_kind"] == "app"
    assert body["redirect_uri"] == CURSOR
    assert body["redirect_host"] == "cursor://anysphere.cursor-retrieval"


@pytest.mark.parametrize(
    "registered, used, kind, host",
    [
        ("https://app.example/callback", None, "web", "app.example"),
        (
            "http://127.0.0.1/callback",
            "http://127.0.0.1:53682/callback",
            "loopback",
            "127.0.0.1:53682",
        ),
        (
            "http://[::1]/callback",
            "http://[::1]:53682/callback",
            "loopback",
            "[::1]:53682",
        ),
        (ANDROID, None, "app", ANDROID),
    ],
)
def test_the_request_names_the_callback_it_will_use(
    client, h, registered, used, kind, host
):
    used = used or registered
    client_id = register(client, [registered])
    _, challenge = pkce()
    request_id = request_id_of(
        authorize(client, client_id, challenge, redirect_uri=used)
    )
    body = client.get(f"/oauth/requests/{request_id}").json()
    assert (body["redirect_kind"], body["redirect_uri"], body["redirect_host"]) == (
        kind,
        used,
        host,
    )
    # And the approval goes exactly there.
    assert approve(client, request_id).startswith(used + "?code=")


@pytest.mark.parametrize(
    "used",
    [
        CURSOR + "/",
        CURSOR + "?x=1",
        "Cursor://anysphere.cursor-retrieval/oauth/callback",
        "cursor://anysphere.cursor-retrieval:1234/oauth/callback",
        "cursor://ANYSPHERE.cursor-retrieval/oauth/callback",
        "cursor://anysphere.cursor-retrieval/oauth/callback#x",
    ],
)
def test_an_app_callback_not_registered_exactly_gets_a_page(client, h, used):
    client_id = register(client, [CURSOR])
    _, challenge = pkce()
    response = authorize(client, client_id, challenge, redirect_uri=used)
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/html")
    assert "location" not in response.headers


def test_pkce_is_still_required_for_an_app(client, h):
    client_id = register(client, [CURSOR])
    for params in (
        {"code_challenge": None},
        {"code_challenge_method": "plain"},
        {"code_challenge_method": None},
    ):
        _, challenge = pkce()
        response = authorize(
            client, client_id, challenge, redirect_uri=CURSOR, **params
        )
        assert response.status_code == 302
        location = response.headers["location"]
        assert location.startswith(CURSOR + "?")
        assert query_of(location)["error"] == "invalid_request"


def test_an_app_code_needs_its_verifier_and_its_exact_callback(client, h):
    client_id = register(client, [CURSOR])
    verifier, challenge = pkce()

    def code() -> str:
        request_id = request_id_of(
            authorize(client, client_id, challenge, redirect_uri=CURSOR)
        )
        return query_of(approve(client, request_id))["code"]

    no_verifier = exchange(client, client_id, code(), None, redirect_uri=CURSOR)
    assert no_verifier.json()["error"] == "invalid_request"
    wrong, _ = pkce()
    assert (
        exchange(client, client_id, code(), wrong, redirect_uri=CURSOR).json()["error"]
        == "invalid_grant"
    )
    other_callback = exchange(
        client, client_id, code(), verifier, redirect_uri=CURSOR + "/"
    )
    assert other_callback.json()["error"] == "invalid_grant"
    good = exchange(client, client_id, code(), verifier, redirect_uri=CURSOR)
    assert good.status_code == 200, good.text
    assert mcp(client, good.json()["access_token"], _ping()).status_code == 200


def test_decide_appends_to_a_callback_that_already_has_a_query(client, h):
    registered = "https://app.example/cb?tenant=a%20b&flag"
    client_id = register(client, [registered])
    _, challenge = pkce()
    request_id = request_id_of(
        authorize(client, client_id, challenge, redirect_uri=registered)
    )
    redirect_to = approve(client, request_id)
    assert redirect_to.startswith(registered + "&code=")
    params = query_of(redirect_to)
    assert params["state"] == "st-123" and params["iss"] == settings.mcp_public_url

    request_id = request_id_of(
        authorize(client, client_id, challenge, redirect_uri=registered)
    )
    denied = approve(client, request_id, approve=False)
    assert denied.startswith(registered + "&error=access_denied")


def test_an_app_denial_and_a_refusal_go_back_to_the_app(client, h):
    client_id = register(client, [ANDROID])
    _, challenge = pkce()
    request_id = request_id_of(
        authorize(client, client_id, challenge, redirect_uri=ANDROID)
    )
    assert approve(client, request_id, approve=False).startswith(
        ANDROID + "?error=access_denied"
    )
    refused = authorize(
        client, client_id, challenge, redirect_uri=ANDROID, response_type="token"
    )
    assert refused.headers["location"].startswith(
        ANDROID + "?error=unsupported_response_type"
    )


def test_a_metadata_document_may_name_app_callbacks(client, h):
    doc_id = "https://cursor.example/oauth/client.json"
    h.documents[doc_id] = {
        "client_id": doc_id,
        "client_name": "Cursor",
        "redirect_uris": [CURSOR],
    }
    _, challenge = pkce()
    request_id = request_id_of(
        authorize(client, doc_id, challenge, redirect_uri=CURSOR)
    )
    assert client.get(f"/oauth/requests/{request_id}").json()["redirect_kind"] == "app"


def test_a_metadata_document_naming_a_blocked_scheme_gets_a_page(client, h):
    doc_id = "https://evil.example/client.json"
    h.documents[doc_id] = {
        "client_id": doc_id,
        "redirect_uris": ["javascript:alert(1)"],
    }
    _, challenge = pkce()
    response = authorize(client, doc_id, challenge, redirect_uri="javascript:alert(1)")
    assert response.status_code == 400
    assert "location" not in response.headers
