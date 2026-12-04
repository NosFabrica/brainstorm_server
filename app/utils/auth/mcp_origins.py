"""Which browser origins may call the MCP endpoint (ADR public-mcp/0001 D24).

Pure: no settings import, so the settings validator can check
`MCP_ALLOWED_ORIGINS` with it at startup. The Streamable HTTP transport says a
server MUST validate `Origin` and answer 403 to an invalid one (DNS
rebinding); the policy, by the operator: no `Origin` (desktop and CLI
clients send none), this deployment's own origin, a loopback origin (local
tools such as the MCP Inspector), or one listed in `MCP_ALLOWED_ORIGINS`
(`*` there: any well-formed origin). `null` and anything malformed never.
"""

import functools
import re
from urllib.parse import urlsplit

DEFAULT_PORTS = {"http": 80, "https": 443}
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*")
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:.]+\]")


def normalize_origin(value: str) -> str | None:
    """`value` as a serialized origin (RFC 6454): lowercase scheme and host,
    the scheme's default port dropped, nothing after the authority. None for
    anything that isn't one, `null` included."""
    if not value or any(not ("!" <= c <= "~") for c in value):
        return None  # empty, whitespace, controls, non-ASCII, or a list
    if "?" in value or "#" in value or "@" in value:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = parts.hostname
    if not _SCHEME.fullmatch(scheme) or not host or parts.path:
        return None
    if ":" in host:
        host = f"[{host}]"
    if not _HOST.fullmatch(host):
        return None
    if port is None or port == DEFAULT_PORTS.get(scheme):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def is_loopback(origin: str) -> bool:
    """A normalized origin on this machine: http(s) on localhost, 127.0.0.1 or
    [::1], any port."""
    scheme, _, rest = origin.partition("://")
    host = rest.rsplit(":", 1)[0] if not rest.endswith("]") else rest
    return scheme in DEFAULT_PORTS and host in LOOPBACK_HOSTS


@functools.lru_cache(maxsize=8)
def parse_allowed_origins(raw: str) -> tuple[frozenset[str], bool]:
    """`MCP_ALLOWED_ORIGINS` (comma-separated) as normalized origins, and
    whether `*` is among them. ValueError naming an entry that isn't an origin
    (a trailing slash is tolerated)."""
    origins: set[str] = set()
    anything = False
    for entry in (e.strip() for e in raw.split(",")):
        if not entry:
            continue
        if entry == "*":
            anything = True
            continue
        origin = normalize_origin(entry.rstrip("/"))
        if origin is None:
            raise ValueError(f"MCP_ALLOWED_ORIGINS: {entry!r} is not an origin")
        origins.add(origin)
    return frozenset(origins), anything


def origin_allowed(origin: str, own_url: str, allowed_raw: str) -> bool:
    """Whether a request carrying `Origin: origin` may reach the MCP endpoint
    of the deployment at `own_url` (MCP_PUBLIC_URL)."""
    normalized = normalize_origin(origin)
    if normalized is None:
        return False
    own = urlsplit(own_url)
    if normalized == normalize_origin(f"{own.scheme}://{own.netloc}") or is_loopback(
        normalized
    ):
        return True
    listed, anything = parse_allowed_origins(allowed_raw)
    return anything or normalized in listed
