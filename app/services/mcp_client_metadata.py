"""Client ID metadata documents (CIMD), fetched without becoming an SSRF probe.

An MCP client may name itself by an https URL whose JSON document gives its
name and callbacks (draft-ietf-oauth-client-id-metadata-document). The URL is
the stranger's choice, so the fetch (ADR public-mcp/0001 D8):

- takes https only, on port 443, a DNS name (no IP literal, no userinfo, no
  fragment, a real path);
- resolves the name itself and refuses it unless *every* address is public
  (`is_global`), then connects to an address it checked, with the name as TLS
  SNI and Host, so a second lookup can't rebind it to an internal address; when
  one refuses the connection (or doesn't take it within
  `CONNECT_TIMEOUT_SECONDS`), the next checked address is tried;
- follows no redirect, ignores proxy settings, and gives up after
  `FETCH_TIMEOUT_SECONDS` in all (lookup included) or past `MAX_DOCUMENT_BYTES`;
- asks for and takes only an uncompressed body (`Accept-Encoding: identity`;
  any other `Content-Encoding` is refused unread), counted in raw bytes.

`fetch_client_metadata` returns the parsed JSON object or raises
`ClientMetadataError` with a sentence fit to show the person.
"""

import asyncio
import ipaddress
import json
import socket
import ssl
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.core.loggr import loggr

logger = loggr.get_logger(__name__)

FETCH_TIMEOUT_SECONDS = 5.0
# Per address, so a second one is still tried within FETCH_TIMEOUT_SECONDS.
CONNECT_TIMEOUT_SECONDS = 2.0
MAX_DOCUMENT_BYTES = 64 * 1024
MAX_CLIENT_ID_LENGTH = 2048


class ClientMetadataError(Exception):
    """Why a client's metadata document can't be used."""


def check_client_id_url(client_id: str) -> tuple[str, str]:
    """(host, path-and-query) of a client_id that may name a metadata document;
    ClientMetadataError otherwise. Pure: no lookup."""
    if len(client_id) > MAX_CLIENT_ID_LENGTH:
        raise ClientMetadataError("The client_id URL is too long.")
    try:
        parts = urlsplit(client_id)
        port = parts.port
    except ValueError:
        raise ClientMetadataError("The client_id is not a valid URL.")
    host = parts.hostname or ""
    if parts.scheme != "https" or not host:
        raise ClientMetadataError("A client_id URL must be https.")
    if port not in (None, 443):
        raise ClientMetadataError("A client_id URL must use the default https port.")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise ClientMetadataError("A client_id URL has no user, password or fragment.")
    if parts.path in ("", "/"):
        raise ClientMetadataError("A client_id URL must have a path.")
    if any(seg in (".", "..") for seg in parts.path.split("/")):
        raise ClientMetadataError("A client_id URL has no . or .. segments.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ClientMetadataError("A client_id URL names a host, not an address.")
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    return host, path


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


def _is_public(address: str) -> bool:
    """Whether `address` is one the fetch may connect to: global, not
    multicast, and not an IPv6 address that carries an IPv4 one past the check.
    IPv4-mapped (`::ffff:a.b.c.d`) and NAT64 (`64:ff9b::/96`, RFC 6052) are
    unwrapped and the IPv4 address checked; IPv4-compatible (`::a.b.c.d`,
    deprecated) is refused outright, as are 6to4 (`2002::/16`), Teredo and the
    local-use NAT64 prefix (`64:ff9b:1::/48`), which `is_global` already
    excludes."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        elif ip in _IPV4_COMPATIBLE or ip.sixtofour is not None or ip.teredo:
            return False
    return ip.is_global and not ip.is_multicast


async def _resolve(host: str) -> list[str]:
    """Every address `host` resolves to (patched in tests)."""
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, 443, type=socket.SOCK_STREAM
    )
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


# One TLS context for every fetch, as httpx would build it for this client
# (certifi's CAs, no SSL_CERT_FILE: trust_env is off): building one loads the CA
# bundle, ~15 ms with the event loop blocked. The context holds no connection
# and the SNI is set per connection, so sharing it is safe; the client is never
# shared, because its pool is keyed by the address it dials, not the name.
_TLS_CONTEXT: ssl.SSLContext = httpx.create_ssl_context(trust_env=False)


def _client() -> httpx.AsyncClient:
    """A client that goes only where it is told (patched in tests)."""
    return httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        verify=_TLS_CONTEXT,
        timeout=httpx.Timeout(FETCH_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        headers={"User-Agent": "brainstorm-mcp-oauth"},
    )


class _Unreachable(Exception):
    """An address that didn't take the connection: the next may."""


async def _fetch(client_id: str) -> dict[str, Any]:
    host, path = check_client_id_url(client_id)
    try:
        addresses = await _resolve(host)
    except (OSError, UnicodeError):
        raise ClientMetadataError(f"{host} could not be resolved.")
    if not addresses:
        raise ClientMetadataError(f"{host} could not be resolved.")
    # Every address is checked before any is dialled: one private answer
    # refuses the name, whichever address would have been used.
    if not all(_is_public(a) for a in addresses):
        raise ClientMetadataError(f"{host} is not a public address.")
    for address in addresses:
        try:
            return await _fetch_from(client_id, host, path, address)
        except _Unreachable:
            continue
    raise ClientMetadataError(f"{client_id} could not be fetched.")


async def _fetch_from(
    client_id: str, host: str, path: str, address: str
) -> dict[str, Any]:
    """The document from one checked address; `_Unreachable` when it doesn't
    take the connection, ClientMetadataError for anything else."""
    address = address.split("%", 1)[0]
    netloc = f"[{address}]" if ":" in address else address
    url = urlunsplit(("https", netloc, path.split("?", 1)[0], urlsplit(path).query, ""))
    async with _client() as client:
        request = client.build_request(
            "GET",
            url,
            # Never compressed: a decoder would inflate the body before the
            # size cap saw it (a 64 KB gzip body can be ~150 MB).
            headers={
                "Host": host,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            extensions={"sni_hostname": host},
        )
        try:
            response = await client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise _Unreachable from None
        except httpx.HTTPError:
            raise ClientMetadataError(f"{client_id} could not be fetched.")
        try:
            if response.status_code != 200:
                raise ClientMetadataError(
                    f"{client_id} answered HTTP {response.status_code}."
                )
            encoding = response.headers.get("content-encoding", "identity")
            if encoding.strip().lower() != "identity":
                raise ClientMetadataError(
                    f"{client_id} answered compressed ({encoding}); "
                    "it must be served uncompressed."
                )
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > MAX_DOCUMENT_BYTES:
                raise ClientMetadataError(f"{client_id} is over 64 KB.")
            body = bytearray()
            # Raw bytes, as they came: nothing decodes them on the way.
            async for chunk in response.aiter_raw():
                body.extend(chunk)
                if len(body) > MAX_DOCUMENT_BYTES:
                    raise ClientMetadataError(f"{client_id} is over 64 KB.")
        except httpx.HTTPError:
            raise ClientMetadataError(f"{client_id} could not be read.")
        finally:
            await response.aclose()
    try:
        document = json.loads(bytes(body))
    except (ValueError, UnicodeDecodeError):
        raise ClientMetadataError(f"{client_id} is not JSON.")
    if not isinstance(document, dict):
        raise ClientMetadataError(f"{client_id} is not a JSON object.")
    return document


async def fetch_client_metadata(client_id: str) -> dict[str, Any]:
    """The metadata document at `client_id`, within the time limit."""
    try:
        return await asyncio.wait_for(_fetch(client_id), FETCH_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise ClientMetadataError(f"{client_id} took too long to answer.")
