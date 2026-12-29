"""The TA relay is one of the Assistant's own relays unless switched off, for a
TA relay that refuses plain reads. Scores and their `/setup` rows never move."""

import asyncio

import pytest

from app.core.config import settings
from app.services import nip05_service
from app.services.assistant_profile_service import (
    KIND_0_PUBLISH_RELAYS,
    assistant_relay_list,
)
from app.services.duty_menu_build import designation_rows, publish_targets, write_url

TA_PUBLIC = "wss://scores.example"
TA_WRITE = "ws://ta-relay:7777"
ASSISTANT = "7" * 64


@pytest.fixture(autouse=True)
def ta_relay(monkeypatch):
    monkeypatch.setattr(settings, "nostr_upload_ta_events_relay_public_url", TA_PUBLIC)
    monkeypatch.setattr(settings, "nostr_upload_ta_events_relay", TA_WRITE)
    monkeypatch.setattr(settings, "trusted_list_relay", "")
    monkeypatch.setattr(settings, "assistant_outbox_on_ta_relay", True)


@pytest.fixture
def off_the_ta_relay(monkeypatch):
    monkeypatch.setattr(settings, "assistant_outbox_on_ta_relay", False)


def _nip05_relays(monkeypatch) -> list[str]:
    async def names(db, name):
        return {name: ASSISTANT}

    monkeypatch.setattr(nip05_service, "_resolve_names", names)
    document = asyncio.run(nip05_service.build_nip05_document(None, "someone"))
    return document["relays"][ASSISTANT]


def test_by_default_the_ta_relay_is_the_assistants_first_relay(monkeypatch):
    assert assistant_relay_list() == [TA_PUBLIC, *KIND_0_PUBLISH_RELAYS]
    assert _nip05_relays(monkeypatch) == [TA_PUBLIC]


def test_off_the_assistants_relays_are_the_public_ones(off_the_ta_relay):
    assert assistant_relay_list() == KIND_0_PUBLISH_RELAYS


def test_off_its_own_events_are_not_written_to_the_ta_relay(off_the_ta_relay):
    written = [t.write_url for t in publish_targets(assistant_relay_list())]

    assert TA_WRITE not in written
    assert written == KIND_0_PUBLISH_RELAYS


def test_off_nip05_names_the_assistants_relays(off_the_ta_relay, monkeypatch):
    assert _nip05_relays(monkeypatch) == KIND_0_PUBLISH_RELAYS


def test_off_scores_and_their_setup_rows_stay_on_the_ta_relay(off_the_ta_relay):
    rows = designation_rows(ASSISTANT)

    assert {row[2] for row in rows if row[0].startswith("3038")} == {TA_PUBLIC}
    assert write_url(TA_PUBLIC) == TA_WRITE
