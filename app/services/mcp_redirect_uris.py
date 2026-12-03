"""The MCP's OAuth callbacks: which ones a client may register, how one is
matched, and how it is shown (ADR public-mcp/0001 D7, D13). Pure, no I/O.

Three kinds, each compared to the client's list exactly:

- `web`: `https://host/...`.
- `loopback`: `http://localhost|127.0.0.1|[::1][:port]/...`, matching a
  registered one on any port (RFC 8252 § 7.3: a native app picks its port when
  it listens).
- `app`: a private-use scheme (RFC 8252 § 7.1), `<scheme>:...`, where the
  scheme is lowercase, 2 to 64 characters, not one a browser or the OS handles
  itself (`is_blocked_scheme`), and either reverse-DNS (it has a `.`, like
  `com.example.app`) or named in `MCP_APP_SCHEMES` (contract addendum 2).
  Anything in an uppercase or otherwise unusual spelling is refused rather
  than normalised, so what is stored is what the person was shown and what
  the code is sent to.

Every kind: ASCII only, no whitespace, controls or backslash, no fragment, no
userinfo, at most `MAX_URI_LENGTH` characters.
"""

import re
from typing import Any, Literal
from urllib.parse import SplitResult, urlencode, urlsplit, urlunsplit

from app.core.config import settings

MAX_URI_LENGTH = 2048
LOOPBACK_REDIRECT_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
APP_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]{1,63}$")
# The contract's lists (addenda of 2026-12-03): schemes a browser, the OS or an
# extension handles itself, so a code sent there doesn't reach one app. Exact
# names, then prefix families: every scheme starting with one is refused too.
BLOCKED_SCHEMES = frozenset(
    {
        "http",
        "https",
        "javascript",
        "data",
        "file",
        "vbscript",
        "about",
        "blob",
        "filesystem",
        "ftp",
        "ws",
        "wss",
        "mailto",
        "tel",
        "sms",
        "intent",
        "content",
        "view-source",
        "chrome",
        "chrome-extension",
        "moz-extension",
        "ms-browser-extension",
        # Addendum 2: OS handlers, by exact name (Brainstorm-UI reads the list
        # the same way, so the page never refuses a scheme accepted here).
        "search",
        "search-ms",
        "shell",
        "jar",
        "res",
        "facetime",
        "facetime-audio",
        "skype",
        "steam",
        "smb",
        "nfs",
        "afp",
        "ldap",
        "telnet",
        "ssh",
        "callto",
        "sip",
        "sips",
        "vnc",
        "rdp",
        "webcal",
        "irc",
        "magnet",
        "market",
        "itunes",
    }
)
BLOCKED_SCHEME_PREFIXES = (
    # Addendum 2: OS handler families (`ms-msdt`, `ms-word`, `itms-services`,
    # `x-apple-reminderkit`, ...), as Brainstorm-UI reads them.
    "ms-",
    "itms",
    "x-apple",
    # The security review: schemes that open a browser on a URL of their own
    # (`microsoft-edge:https://...`, `x-safari-https://...`). Stricter than the
    # page, which is fine: the page never sees a scheme refused here.
    "microsoft-edge",
    "x-safari-",
    "googlechrome",
    "firefox",
    "opera",
    "brave",
    "edge",
)


def is_blocked_scheme(scheme: str) -> bool:
    return scheme in BLOCKED_SCHEMES or scheme.startswith(BLOCKED_SCHEME_PREFIXES)


def allowed_app_schemes() -> frozenset[str]:
    """`MCP_APP_SCHEMES`, read per call (a setting)."""
    return frozenset(
        name.strip().lower()
        for name in settings.mcp_app_schemes.split(",")
        if name.strip()
    )


def _is_app_scheme(scheme: str) -> bool:
    if not APP_SCHEME.match(scheme) or is_blocked_scheme(scheme):
        return False
    return "." in scheme or scheme in allowed_app_schemes()


RedirectKind = Literal["web", "loopback", "app"]
RULES = (
    "each https, http on localhost/127.0.0.1/[::1], or an app's own scheme "
    "(reverse-DNS like com.example.app:/, or one this server lists, like "
    "cursor://), with no fragment"
)
_DEFAULT_PORTS = {"https": 443, "http": 80}


def _split(uri: Any) -> SplitResult | None:
    """`uri` split, if it is a string free of anything a URI can't hold."""
    if not isinstance(uri, str) or not uri or len(uri) > MAX_URI_LENGTH:
        return None
    if not uri.isascii() or any(
        ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F or ch in "\\#" for ch in uri
    ):
        return None
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018 — raises on a bad port
    except ValueError:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    # urlsplit lowercases the scheme; the URI must already have been lowercase
    # for an app's scheme, and for http(s) too, so nothing is matched loosely.
    if not uri.startswith(f"{parts.scheme}:"):
        return None
    return parts


def redirect_kind(uri: Any) -> RedirectKind | None:
    """The kind of callback `uri` is, or None when it can't be registered."""
    parts = _split(uri)
    if parts is None:
        return None
    if parts.scheme == "https":
        return "web" if parts.hostname else None
    if parts.scheme == "http":
        return "loopback" if parts.hostname in LOOPBACK_REDIRECT_HOSTS else None
    if not _is_app_scheme(parts.scheme):
        return None
    rest = uri[len(parts.scheme) + 1 :]
    if not rest or rest == "//":
        return None
    return "app"


def is_allowed_redirect_uri(uri: Any) -> bool:
    return redirect_kind(uri) is not None


def _host_port(parts: SplitResult) -> str:
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None and parts.port != _DEFAULT_PORTS.get(parts.scheme):
        return f"{host}:{parts.port}"
    return host


def _loopback_without_port(uri: str) -> str | None:
    if redirect_kind(uri) != "loopback":
        return None
    parts = urlsplit(uri)
    host = parts.hostname or ""
    netloc = f"[{host}]" if ":" in host else host
    return urlunsplit(("http", netloc, parts.path, parts.query, ""))


def redirect_uri_matches(registered: tuple[str, ...], given: str) -> bool:
    """Exact string match, except that a loopback callback matches on any port."""
    if not is_allowed_redirect_uri(given):
        return False
    if given in registered:
        return True
    loose = _loopback_without_port(given)
    return loose is not None and any(
        _loopback_without_port(r) == loose for r in registered
    )


def redirect_host(uri: str) -> str:
    """Where a callback goes, as the consent page shows it: for web and loopback
    the host, with the port when it isn't the scheme's default (`[::1]` in
    brackets); for an app with an authority (`scheme://...`)
    `<scheme>://<authority>`, and for an opaque one (no `//`) the whole callback
    without its query, so `scheme:https://elsewhere/` never shows as `scheme:`.
    Either way the callback is the host shown, or starts with it and `/` or `?`."""
    parts = urlsplit(uri)
    if redirect_kind(uri) == "app":
        if uri[len(parts.scheme) + 1 :].startswith("//"):
            return f"{parts.scheme}://{parts.netloc}"
        return uri.split("?", 1)[0]
    return _host_port(parts)


def with_params(redirect_uri: str, params: list[tuple[str, str]]) -> str:
    """`redirect_uri` exactly as registered, then `?` (or `&` when it already
    has a query) and `params`: the result starts with the callback, byte for
    byte, which is what the consent page checks before following it."""
    separator = "&" if "?" in redirect_uri else "?"
    return f"{redirect_uri}{separator}{urlencode(params)}"
