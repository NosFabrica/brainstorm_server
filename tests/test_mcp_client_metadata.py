"""Client ID metadata documents are fetched without becoming an SSRF probe
(ADR public-mcp/0001 D8; story public-mcp/1, handles C*)."""

import asyncio
import json

import httpx
import pytest

from app.services import mcp_client_metadata as cimd
from app.services.mcp_client_metadata import ClientMetadataError, fetch_client_metadata

URL = "https://app.example/oauth/client.json"
DOC = {
    "client_id": URL,
    "client_name": "App",
    "redirect_uris": ["https://app.example/cb"],
}


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def seen(monkeypatch):
    """Resolve app.example to a public address and answer through a mock
    transport that records each request."""
    requests: list[httpx.Request] = []
    state = {"addresses": ["93.184.215.14"], "handler": None}

    async def resolve(host: str) -> list[str]:
        return list(state["addresses"])

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if state["handler"]:
            response = state["handler"](request)
        else:
            response = httpx.Response(200, json=DOC)
        # Streamed, as from a socket: the bytes as sent, not yet read or decoded.
        raw = b"".join(response.stream)  # type: ignore[arg-type]
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=httpx.ByteStream(raw),
        )

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler), follow_redirects=False
        )

    monkeypatch.setattr(cimd, "_resolve", resolve)
    monkeypatch.setattr(cimd, "_client", client)
    return {"requests": requests, "state": state}


@pytest.mark.parametrize(
    "client_id",
    [
        "http://app.example/client.json",
        "https://app.example",
        "https://app.example/",
        "https://app.example:8443/client.json",
        "https://user@app.example/client.json",
        "https://app.example/client.json#x",
        "https://app.example/a/../client.json",
        "https://127.0.0.1/client.json",
        "https://[::1]/client.json",
        "https://app.example/" + "a" * 2100,
    ],
)
def test_a_client_id_that_cannot_name_a_document_is_refused_before_any_lookup(
    seen, client_id
):
    with pytest.raises(ClientMetadataError):
        _run(fetch_client_metadata(client_id))
    assert seen["requests"] == []


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.0.0.7"],
        ["169.254.169.254"],
        ["192.168.1.1"],
        ["100.64.0.1"],
        ["::1"],
        ["fd00::1"],
        ["fe80::1%eth0"],
        ["::ffff:127.0.0.1"],
        ["0.0.0.0"],
        ["93.184.215.14", "10.0.0.7"],  # one private answer spoils the lot
    ],
)
def test_a_name_resolving_to_a_private_address_is_never_fetched(seen, addresses):
    seen["state"]["addresses"] = addresses
    with pytest.raises(ClientMetadataError, match="not a public address"):
        _run(fetch_client_metadata(URL))
    assert seen["requests"] == []


def test_it_connects_to_the_address_it_checked_with_the_name_as_sni_and_host(seen):
    assert _run(fetch_client_metadata(URL)) == DOC
    [request] = seen["requests"]
    assert request.url.host == "93.184.215.14"
    assert request.url.path == "/oauth/client.json"
    assert request.headers["host"] == "app.example"
    assert request.extensions["sni_hostname"] == "app.example"


def test_a_redirect_is_not_followed(seen):
    seen["state"]["handler"] = lambda r: httpx.Response(
        302, headers={"location": "http://169.254.169.254/latest/meta-data"}
    )
    with pytest.raises(ClientMetadataError, match="HTTP 302"):
        _run(fetch_client_metadata(URL))
    assert len(seen["requests"]) == 1


def test_a_document_over_64kb_is_refused_declared_or_not(seen):
    big = json.dumps({**DOC, "pad": "x" * 70_000}).encode()
    seen["state"]["handler"] = lambda r: httpx.Response(200, content=big)
    with pytest.raises(ClientMetadataError, match="64 KB"):
        _run(fetch_client_metadata(URL))

    def streamed(request):
        return httpx.Response(200, stream=httpx.ByteStream(big))

    seen["state"]["handler"] = streamed
    with pytest.raises(ClientMetadataError, match="64 KB"):
        _run(fetch_client_metadata(URL))


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]"])
def test_a_document_that_is_not_a_json_object_is_refused(seen, body):
    seen["state"]["handler"] = lambda r: httpx.Response(200, content=body)
    with pytest.raises(ClientMetadataError):
        _run(fetch_client_metadata(URL))


def test_the_whole_fetch_lookup_included_has_a_deadline(monkeypatch, seen):
    async def slow(host):
        await asyncio.sleep(5)
        return ["93.184.215.14"]

    monkeypatch.setattr(cimd, "_resolve", slow)
    monkeypatch.setattr(cimd, "FETCH_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(ClientMetadataError, match="too long"):
        _run(fetch_client_metadata(URL))


def test_a_name_that_does_not_resolve_is_refused(monkeypatch, seen):
    async def fail(host):
        raise OSError("nxdomain")

    monkeypatch.setattr(cimd, "_resolve", fail)
    with pytest.raises(ClientMetadataError, match="resolved"):
        _run(fetch_client_metadata(URL))


def test_the_real_client_ignores_proxies_and_follows_no_redirect():
    client = cimd._client()
    try:
        assert client.follow_redirects is False
        assert client._trust_env is False
    finally:
        asyncio.run(client.aclose())


# --- the security review: compression and IPv6 (story public-mcp/1, H) -----------


def test_the_fetch_asks_for_no_compression(seen):
    _run(fetch_client_metadata(URL))
    assert seen["requests"][0].headers["accept-encoding"] == "identity"


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "br", "gzip, identity"])
def test_a_compressed_answer_is_refused_unread(seen, encoding):
    """A 64 KB gzip body can inflate to ~150 MB before a decoded-size cap sees
    it, so only identity is taken, counted in raw bytes."""
    import gzip

    body = gzip.compress(json.dumps(DOC).encode())
    seen["state"]["handler"] = lambda request: httpx.Response(
        200, stream=httpx.ByteStream(body), headers={"Content-Encoding": encoding}
    )
    with pytest.raises(ClientMetadataError, match="compressed"):
        _run(fetch_client_metadata(URL))


def test_a_gzip_bomb_is_never_inflated(seen, monkeypatch):
    import gzip

    bomb = gzip.compress(b" " * (8 * 1024 * 1024))
    seen["state"]["handler"] = lambda request: httpx.Response(
        200, stream=httpx.ByteStream(bomb), headers={"Content-Encoding": "gzip"}
    )
    inflated: list[int] = []
    real = httpx._decoders.GZipDecoder.decode

    def counting(self, data):
        out = real(self, data)
        inflated.append(len(out))
        return out

    monkeypatch.setattr(httpx._decoders.GZipDecoder, "decode", counting)
    with pytest.raises(ClientMetadataError):
        _run(fetch_client_metadata(URL))
    assert inflated == []


def test_identity_said_out_loud_is_taken(seen):
    seen["state"]["handler"] = lambda request: httpx.Response(
        200, json=DOC, headers={"Content-Encoding": "identity"}
    )
    assert _run(fetch_client_metadata(URL)) == DOC


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::a00:1",  # NAT64 of 10.0.0.1
        "64:ff9b::7f00:1",  # NAT64 of 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 of the cloud metadata address
        "::a00:1",  # IPv4-compatible 10.0.0.1
        "::808:808",  # IPv4-compatible, deprecated even when public
        "64:ff9b:1::808:808",  # local-use NAT64
        "2002:a00:1::1",  # 6to4 of 10.0.0.1
        "2002:808:808::1",  # 6to4 at all
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
        "::ffff:10.0.0.1",
        "fe80::1%eth0",
    ],
)
def test_an_ipv6_address_hiding_a_private_one_is_never_fetched(seen, address):
    seen["state"]["addresses"] = [address]
    with pytest.raises(ClientMetadataError, match="not a public address"):
        _run(fetch_client_metadata(URL))
    assert seen["requests"] == []


def test_nat64_of_a_public_address_is_public():
    assert cimd._is_public("64:ff9b::808:808")
    assert cimd._is_public("2606:4700::1111")
