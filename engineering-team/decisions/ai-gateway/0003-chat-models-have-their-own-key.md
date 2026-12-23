# ADR 0003: Chat models have their own SoundAI key

**Status:** Proposed
**Date:** 2026-12-23
**Story:** [`stories/ai-gateway/3-chat-models-on-their-own-key.md`](../../stories/ai-gateway/3-chat-models-on-their-own-key.md)
**Amends:** [ADR 0002](0002-signed-in-readers-call-the-gateway.md), whose Option C ("a SoundAI key for readers alone")
was left for when a second key existed.

## Context

GetSoundAI gives us two kinds of key. As they put it to us:

| Key | Model names | Use |
|---|---|---|
| Observer keys | `brainstorm-observer` | Observer pages (no thinking) |
| Chat keys | `brainstorm-chat` | fast chat (no thinking) |
| | `brainstorm-chat-reasoning` | chat with reasoning |
| | `brainstorm-chat-agent` | chat with tools (medium reasoning) |

The gateway held one key and one set of slots, and Brainstorm-UI took the first model listed for everything, so the
Assistant's chat, which works by tools, ran on the model for Observer pages, and waited on the papers for a slot.

Triggers: a wire format and cross-repo contract (`use` in the reader's model list, which Brainstorm-UI reads), and
values in more than one repo (the new variables, which brainstorm-k8s sets).

## Options considered

- **The gateway picks the key by the model named** *(chosen)*. *Pro:* one address and one contract for callers; no
  caller learns there are two keys. *Con:* a model name may belong to one key only.
- **A second route for chats.** *Con:* the same rules, metering and sign-in mounted twice, and the UI choosing
  between addresses.
- **The UI knows the chat models' names.** *Con:* a renamed model would need a UI release, and a UI ahead of its
  server would ask for one it refuses.

## Decisions

- **D1 — The key.** `SOUNDAI_CHAT_KEY` (secret, ASCII) switches it on; without it nothing changes.
  `SOUNDAI_CHAT_BASE_URL` (https) is for a chat key with another address, and is `SOUNDAI_BASE_URL` when empty.
- **D2 — The models.** `AI_GATEWAY_CHAT_MODELS` is comma-separated `use:model`, the use one of `agent`, `chat`,
  `reasoning`, each once. A model in both lists is refused at start. A call's model decides its key, address and
  slots, on both chat routes.
- **D3 — The slots.** The chat key has `AI_GATEWAY_MAX_CONCURRENT_CHAT_CALLS` of its own (default 1, per process).
  `AI_GATEWAY_MAX_READER_CALLS` keeps slots for services on the Observer's key only.
  `AI_GATEWAY_MAX_CALLS_PER_READER` holds on each key, so a reader can chat while their page prints. Rate and quota
  are the reader's, whatever the key.
- **D4 — The list.** `GET /user/ai/v1/models` lists `AI_GATEWAY_MODELS` first, unchanged, then the chat models, each
  with `"use"`. A UI that takes the first listed keeps the model it had, so either repo can ship first.

- **D5 — What two keys at once made likelier** (audit, 2026-12-23). A reader can now have a call running on each key,
  so one's reservation (32,000 tokens and its prompt) can put the other over the limit: that is answered as the
  call running (429 `ai-reader-busy`, or `ai-gateway-busy` for a service), not as a quota spent for the rest of the
  window. On the reader route, amending ADR 0002 D6, SoundAI's 401 and 403 are 502 `soundai-unreachable` (a mistyped
  chat key would have signed readers out), and its 429 is `ai-gateway-busy`. The service route passes them on as before.

## Consequences

- Reasoning is written, so counted: SoundAI's `completion_tokens` settles a call, and a chat with tools is expected to
  use a plan faster than before. Look at `ai_usage` by model before settling the Policies' limits.
- brainstorm-k8s sets the key from a Secret. Rolling back is unsetting it: a page that
  listed the chat models before is refused them (422), and Brainstorm-UI then asks the first model.
- `GET /ai/v1/models` (services) still passes on what the Observer's key lists, so doesn't name the chat models.
- Not known, to ask GetSoundAI: each chat key's calls at once and its address; whether `brainstorm-chat-agent` wants
  its reasoning sent back between tool calls (Brainstorm-UI drops it); whether the chat models see images.
