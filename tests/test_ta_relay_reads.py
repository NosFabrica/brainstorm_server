"""The TA relay's read lens: off, every read is the filter strfry takes; on, each
carries `include:spam`, which a vespa-relay needs before it answers."""

import asyncio
import json

import pytest
import websockets
from nostr_sdk import Filter, Kind

from app.core.config import settings
from app.services import (
    assistant_publish,
    compromised_service,
    relay_audit_service,
    trusted_list_service,
)
from app.services.duty_menu_build import RelayTarget
from app.services.ta_relay_access import (
    READ_LENS,
    add_ta_read_lens,
    add_ta_read_lens_to_filter,
)

SIGNER = "5" * 64
SUBJECT = "6" * 64
REFUSAL = "auth-required: this relay answers through a web of trust"


@pytest.fixture
def lens_on(monkeypatch):
    monkeypatch.setattr(settings, "ta_relay_read_lens", True)


def test_off_leaves_a_filter_as_it_is():
    flt = {"kinds": [30382], "authors": [SIGNER]}

    assert add_ta_read_lens(flt) is flt
    assert "search" not in json.loads(
        add_ta_read_lens_to_filter(Filter().kinds([Kind(30382)])).as_json()
    )


def test_on_adds_the_lens_and_keeps_the_rest(lens_on):
    flt = {"kinds": [30382], "authors": [SIGNER], "limit": 2}

    assert add_ta_read_lens(flt) == {**flt, "search": READ_LENS}
    assert "search" not in flt
    sdk = json.loads(
        add_ta_read_lens_to_filter(Filter().kinds([Kind(30382)])).as_json()
    )
    assert sdk == {"kinds": [30382], "search": READ_LENS}


def _gated_relay(cards: list[str], seen: list[dict]):
    """A relay that answers a read only when its filter carries the lens, as a
    vespa-relay does: anything else is `CLOSED`. `cards` are the d tags it holds."""

    async def handler(ws):
        async for raw in ws:
            msg = json.loads(raw)
            if msg[0] not in ("REQ", "COUNT"):
                continue
            sub, flt = msg[1], msg[2]
            seen.append(flt)
            if flt.get("search") != READ_LENS:
                await ws.send(json.dumps(["CLOSED", sub, REFUSAL]))
            elif msg[0] == "COUNT":
                await ws.send(json.dumps(["COUNT", sub, {"count": len(cards)}]))
            else:
                for d in cards:
                    event = {"pubkey": flt["authors"][0], "tags": [["d", d]]}
                    await ws.send(json.dumps(["EVENT", sub, event]))
                await ws.send(json.dumps(["EOSE", sub]))

    return websockets.serve(handler, "127.0.0.1", 0)


def _against_gated_relay(cards, read):
    seen: list[dict] = []

    async def body():
        async with _gated_relay(cards, seen) as server:
            port = server.sockets[0].getsockname()[1]
            return await read(f"ws://127.0.0.1:{port}")

    return asyncio.run(body()), seen


async def _audit(url):
    async with websockets.connect(url) as ws:
        return await asyncio.wait_for(
            relay_audit_service._read(relay_audit_service._Relay(ws, SIGNER), {"a"}), 5
        )


def test_the_audit_reads_a_gated_relay_through_the_lens(lens_on):
    view, seen = _against_gated_relay(["a", "b"], _audit)

    assert (view.total, view.d_tags) == (2, {"a", "b"})
    assert all(flt["search"] == READ_LENS for flt in seen)


def test_the_audit_fails_on_a_refused_count_instead_of_waiting():
    with pytest.raises(relay_audit_service.RelayRefusedRead, match="auth-required"):
        _against_gated_relay(["a"], _audit)


def test_the_audit_fails_on_a_refused_download():
    async def read(url):
        async with websockets.connect(url) as ws:
            relay = relay_audit_service._Relay(ws, SIGNER)
            await asyncio.wait_for(relay.d_tags(set(), limit=1), 5)

    with pytest.raises(relay_audit_service.RelayRefusedRead):
        _against_gated_relay(["a"], read)


def _signers(url):
    return compromised_service.fetch_ta_signers(url, SUBJECT, [SIGNER])


def test_the_compromised_lookup_reads_a_gated_relay_through_the_lens(lens_on):
    found, seen = _against_gated_relay(["a"], _signers)

    assert found == {SIGNER}
    assert seen[0]["search"] == READ_LENS


def test_the_compromised_lookup_cannot_read_a_gated_relay_without_the_lens():
    found, seen = _against_gated_relay(["a"], _signers)

    assert found is None
    assert "search" not in seen[0]


def test_trusted_list_reads_are_lensed_only_on_the_ta_relay(lens_on, monkeypatch):
    flt = Filter().kinds([Kind(30392)])

    monkeypatch.setattr(settings, "trusted_list_relay", "")
    on_ta_relay = json.loads(trusted_list_service._read_filter(flt).as_json())
    monkeypatch.setattr(settings, "trusted_list_relay", "wss://lists.example")
    elsewhere = json.loads(trusted_list_service._read_filter(flt).as_json())
    # The TA relay named outright, by its public address and spelled another way.
    monkeypatch.setattr(
        settings, "nostr_upload_ta_events_relay_public_url", "wss://scores.example"
    )
    monkeypatch.setattr(settings, "trusted_list_relay", "wss://SCORES.example:443/")
    named = json.loads(trusted_list_service._read_filter(flt).as_json())

    assert on_ta_relay["search"] == READ_LENS
    assert "search" not in elsewhere
    assert named["search"] == READ_LENS


def _assistant_reads(monkeypatch) -> dict[str, dict]:
    """The filter each relay is asked when the Assistant looks for its earlier versions."""
    ta, other = "wss://scores.example", "wss://lists.example"
    monkeypatch.setattr(settings, "nostr_upload_ta_events_relay", ta)
    monkeypatch.setattr(settings, "nostr_upload_ta_events_relay_public_url", ta)
    asked: dict[str, dict] = {}

    async def fetch_latest(relay: str, flt: dict):
        asked[relay] = flt
        return None

    monkeypatch.setattr(assistant_publish, "fetch_latest", fetch_latest)
    targets = [RelayTarget(url=u, write_url=u) for u in (ta, other)]
    asyncio.run(
        assistant_publish.read_newest(
            targets,
            {"kinds": [39998], "authors": [SIGNER]},
            lambda e: True,
            "Duty Menu",
        )
    )
    return {"ta": asked[ta], "other": asked[other]}


def test_the_assistant_reads_its_earlier_versions_through_the_lens_on_the_ta_relay(
    lens_on, monkeypatch
):
    asked = _assistant_reads(monkeypatch)

    assert asked["ta"]["search"] == READ_LENS
    assert "search" not in asked["other"]


def test_the_assistant_reads_stay_plain_with_the_lens_off(monkeypatch):
    asked = _assistant_reads(monkeypatch)

    assert "search" not in asked["ta"]
