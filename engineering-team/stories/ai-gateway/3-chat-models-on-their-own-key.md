# Story 3: Chat models on their own key

**Epic:** ai-gateway. **ADR:** [0003](../../decisions/ai-gateway/0003-chat-models-have-their-own-key.md).
**Classification:** Feature; ADR owed (wire format, cross-repo contract, values in more than one repo).

As a reader, the Assistant answers me with the model GetSoundAI made for chats with tools, and doesn't wait on papers.

## Acceptance criteria → tests (`tests/test_ai_gateway_chat_key.py`)

- **AC1** A call is sent with the key and address its model belongs to, on both chat routes → C1, C1b, C1c
- **AC2** Without `SOUNDAI_CHAT_KEY`, nothing changes and a chat model is a 422 → C2
- **AC3** The reader's model list keeps its first entry and says what each chat model is for → C3
- **AC4** Each key has its own slots; a reader's own cap holds on each → C4, C4b, C4c
- **AC5** Bad settings stop the start, naming the variable and never the key → C5, C5b
- **AC7** (audit) A call held back only by one still running is busy, not out of quota → C7, I8, `test_ai_quota.py`
- **AC8** (audit) On the reader route SoundAI refusing our key never reads as the reader's 401 or 403, and its 429 is
  a busy one → C8, C8b
- **AC6** `env.example` names the settings → C6

Regression sentinels: `tests/test_ai_gateway.py` and `tests/test_ai_gateway_readers.py`, unchanged.

**Not covered:** the real SoundAI on a chat key. **M1**, on staging with the key set: a streamed
`brainstorm-chat-agent` call with `tools` through a full tool round trip, and its `usage`.

**Brainstorm-UI:** the chat asks for the `agent` model, writing help for `chat`.

**Process:** the operator approved the split on 2026-12-23. The interior gates (J1–J3) were not run by judges; Gate B
is open.
