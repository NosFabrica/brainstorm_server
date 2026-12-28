"""GetSoundAI's chat key and its models (story ai-gateway/3, ADR 0003): which
key a call is sent with, its own slots, and what the model list says."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.services import ai_quota
from tests.ai_gateway_support import (
    BASE,
    CALLER_KEYS,
    CHAT,
    OBSERVER_KEY,
    READER,
    READER_MODELS,
    SOUNDAI_KEY,
    STRANGER,
    chat_body,
)
from tests.test_ai_gateway_readers import (  # noqa: F401  (rd is a fixture)
    mounted_app,
    nothing_happened,
    post,
    rd,
    reader_body,
    slots,
)

CHAT_KEY = "sk-soundai-chat-key-0002"
CHAT_BASE = "https://chat.soundai.test.example/v1"
AGENT = "brainstorm-chat-agent"
CHAT_MODELS = f"agent:{AGENT},chat:brainstorm-chat,reasoning:brainstorm-chat-reasoning"


@pytest.fixture
def chat(rd, monkeypatch):  # noqa: F811
    """The reader gateway with the chat key set as well."""
    monkeypatch.setattr(settings, "soundai_chat_key", CHAT_KEY)
    monkeypatch.setattr(settings, "soundai_chat_base_url", "")
    monkeypatch.setattr(settings, "ai_gateway_chat_models", CHAT_MODELS)
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_chat_calls", 1)
    return rd


def _on(**changes: Any) -> Settings:
    values: dict[str, Any] = {
        "ai_gateway_enabled": True,
        "soundai_observer_key": SOUNDAI_KEY,
        "soundai_base_url": BASE,
        "ai_gateway_caller_keys": CALLER_KEYS,
        "soundai_chat_key": CHAT_KEY,
    }
    return Settings(**{**values, **changes})


# --- AC1: each model is called with its own key ---------------------------------


@pytest.mark.parametrize(
    "model, key",
    [
        ("brainstorm-observer", SOUNDAI_KEY),
        (AGENT, CHAT_KEY),
        ("brainstorm-chat", CHAT_KEY),
        ("brainstorm-chat-reasoning", CHAT_KEY),
    ],
)
def test_a_model_is_called_with_its_own_key(chat, model, key):  # C1
    answer = post(TestClient(mounted_app()), reader_body(model=model))
    assert answer.status_code == 200
    [sent] = chat.upstream.requests
    assert sent.headers["authorization"] == f"Bearer {key}"
    assert str(sent.url) == f"{BASE}/chat/completions"
    assert json.loads(chat.upstream.bodies[0])["model"] == model
    assert chat.metering.admits[0]["model"] == model
    assert slots().in_use == 0


def test_the_chat_key_may_have_its_own_address(chat, monkeypatch):  # C1b
    monkeypatch.setattr(settings, "soundai_chat_base_url", CHAT_BASE)
    client = TestClient(mounted_app())
    post(client, reader_body(model=AGENT))
    post(client, reader_body())
    assert [str(r.url) for r in chat.upstream.requests] == [
        f"{CHAT_BASE}/chat/completions",
        f"{BASE}/chat/completions",
    ]


def test_a_service_reaches_a_chat_model_with_the_chat_key(chat):  # C1c
    answer = TestClient(mounted_app()).post(
        CHAT,
        json=chat_body(model=AGENT),
        headers={"Authorization": f"Bearer {OBSERVER_KEY}"},
    )
    assert answer.status_code == 200
    assert chat.upstream.requests[0].headers["authorization"] == f"Bearer {CHAT_KEY}"


# --- AC2: without the key nothing changes ---------------------------------------


def test_without_the_key_no_chat_model_is_offered_or_taken(chat, monkeypatch):  # C2
    monkeypatch.setattr(settings, "soundai_chat_key", " ")
    client = TestClient(mounted_app())
    refused = post(client, reader_body(model=AGENT))
    assert refused.status_code == 422
    assert refused.json()["detail"] == "model must be one of: brainstorm-observer"
    nothing_happened(chat)
    listed = client.get(READER_MODELS).json()["data"]
    assert [m["id"] for m in listed] == ["brainstorm-observer"]


# --- AC3: the list says what each is for ----------------------------------------


def test_the_list_says_what_each_chat_model_is_for(chat):  # C3
    listed = TestClient(mounted_app()).get(READER_MODELS).json()["data"]
    # The first is what an app that knows no `use` takes: it stays as it was.
    assert [(m["id"], m.get("use")) for m in listed] == [
        ("brainstorm-observer", None),
        (AGENT, "agent"),
        ("brainstorm-chat", "chat"),
        ("brainstorm-chat-reasoning", "reasoning"),
    ]
    assert {m["max_tokens"] for m in listed} == {32_000}
    nothing_happened(chat)


# --- AC4: each key has its own slots --------------------------------------------


def test_a_chat_and_a_paper_do_not_wait_for_each_other(chat):  # C4
    client = TestClient(mounted_app())
    paper = slots().take()
    assert post(client, reader_body(model=AGENT)).status_code == 200
    assert post(client, reader_body()).headers["x-reason"] == "ai-gateway-busy"
    slots().free(paper)

    talking = slots().take(READER, chat=True)
    assert post(client, reader_body()).status_code == 200
    slots().free(talking)


def test_the_chat_key_has_its_own_limit(chat, monkeypatch):  # C4b
    # The readers' share is of the Observer's key, and doesn't hold chats back.
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_chat_calls", 2)
    first = slots().take(STRANGER, chat=True)
    second = slots().take("d" * 64, chat=True)
    assert not isinstance(first, str) and not isinstance(second, str)
    refused = post(TestClient(mounted_app()), reader_body(model=AGENT))
    assert refused.status_code == 429
    assert refused.headers["x-reason"] == "ai-gateway-busy"


def test_a_readers_second_chat_is_their_own_busy(chat, monkeypatch):  # C4c
    monkeypatch.setattr(settings, "ai_gateway_max_concurrent_chat_calls", 2)
    slots().take(READER, chat=True)
    refused = post(TestClient(mounted_app()), reader_body(model="brainstorm-chat"))
    assert refused.headers["x-reason"] == "ai-reader-busy"


# --- AC5: the settings are checked at start -------------------------------------


def test_the_chat_settings_load():  # C5
    assert _on().soundai_chat_key == CHAT_KEY
    assert CHAT_KEY not in repr(_on())


@pytest.mark.parametrize(
    "changes, names",
    [
        ({"soundai_chat_key": "sk-clé"}, "SOUNDAI_CHAT_KEY"),
        ({"soundai_chat_base_url": "http://x.example/v1"}, "SOUNDAI_CHAT_BASE_URL"),
        ({"ai_gateway_chat_models": ""}, "AI_GATEWAY_CHAT_MODELS"),
        ({"ai_gateway_chat_models": AGENT}, "AI_GATEWAY_CHAT_MODELS"),
        ({"ai_gateway_chat_models": f"tools:{AGENT}"}, "AI_GATEWAY_CHAT_MODELS"),
        ({"ai_gateway_chat_models": "agent:"}, "AI_GATEWAY_CHAT_MODELS"),
        ({"ai_gateway_chat_models": "agent:" + "m" * 101}, "AI_GATEWAY_CHAT_MODELS"),
        ({"ai_gateway_chat_models": "agent:a,agent:b"}, "AI_GATEWAY_CHAT_MODELS"),
        ({"ai_gateway_chat_models": "agent:brainstorm-observer"}, "AI_GATEWAY_MODELS"),
        (
            {"ai_gateway_max_concurrent_chat_calls": 0},
            "ai_gateway_max_concurrent_chat_calls",
        ),
    ],
)
def test_bad_chat_settings_are_refused(changes, names):  # C5b
    with pytest.raises(ValidationError) as refused:
        _on(**changes)
    assert names in str(refused.value)
    assert CHAT_KEY not in str(refused.value)


def test_env_example_names_the_chat_settings():  # C6
    from pathlib import Path

    example = (Path(__file__).parent.parent / "env.example").read_text()
    for name in (
        "SOUNDAI_CHAT_KEY",
        "SOUNDAI_CHAT_BASE_URL",
        "AI_GATEWAY_CHAT_MODELS",
        "AI_GATEWAY_MAX_CONCURRENT_CHAT_CALLS",
    ):
        assert f"#{name}=" in example, name


# --- AC7, AC8: what the audit found ---------------------------------------------


def test_a_call_held_back_by_one_running_is_busy(chat):  # C7
    chat.metering.refusal = ai_quota.CallRunning()
    client = TestClient(mounted_app())
    refused = post(client, reader_body(model=AGENT))
    assert refused.status_code == 429
    assert refused.headers["x-reason"] == "ai-reader-busy"
    assert refused.headers["retry-after"] == "10"
    service = client.post(
        CHAT, json=chat_body(), headers={"Authorization": f"Bearer {OBSERVER_KEY}"}
    )
    assert service.headers["x-reason"] == "ai-gateway-busy"
    nothing = chat.upstream.requests
    assert nothing == [] and slots().in_use == 0


@pytest.mark.parametrize("status", [401, 403])
def test_our_key_refused_is_not_the_readers_session(chat, status):  # C8
    chat.upstream.reply = lambda r: httpx.Response(status, json={"error": "bad key"})
    client = TestClient(mounted_app())
    answer = post(client, reader_body(model=AGENT))
    assert answer.status_code == 502
    assert answer.headers["x-reason"] == "soundai-unreachable"
    assert chat.metering.settles[0]["upstream_status"] == status
    assert slots().in_use == 0
    # A service is told what SoundAI said, as before.
    service = client.post(
        CHAT, json=chat_body(), headers={"Authorization": f"Bearer {OBSERVER_KEY}"}
    )
    assert service.status_code == status


@pytest.mark.parametrize("given, said", [("7", "7"), (None, "30")])
def test_soundai_busy_is_a_busy_a_reader_waits_on(chat, given, said):  # C8b
    chat.upstream.reply = lambda r: httpx.Response(
        429, headers={"retry-after": given} if given else {}, json={"error": "slow"}
    )
    answer = post(TestClient(mounted_app()), reader_body(model=AGENT))
    assert answer.status_code == 429
    assert answer.headers["x-reason"] == "ai-gateway-busy"
    assert answer.headers["retry-after"] == said


def test_a_call_is_taken_as_lost_after_the_longest_one():
    from app.routers.ai_gateway import router as gateway_router

    assert ai_quota.LONGEST_CALL_SECONDS > gateway_router.CALL_DEADLINE_SECONDS
