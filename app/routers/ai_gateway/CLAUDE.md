# app/routers/ai_gateway

The metered way to GetSoundAI's OpenAI-compatible model server: services such as the Observer's fallback writer call
SoundAI through here, so do signed-in readers' own apps (the Assistant's chat), and each reader's tokens are
counted and limited by their Policy
([ADR ai-gateway/0001](../../../engineering-team/decisions/ai-gateway/0001-a-metered-soundai-gateway.md),
[story 1](../../../engineering-team/stories/ai-gateway/1-metered-soundai-gateway.md);
readers: [ADR 0002](../../../engineering-team/decisions/ai-gateway/0002-signed-in-readers-call-the-gateway.md),
[story 2](../../../engineering-team/stories/ai-gateway/2-signed-in-readers-call-the-gateway.md)). Mounted only when
`AI_GATEWAY_ENABLED` (`include_ai_gateway_routers`, before `admin_router` and the public `/user` router). Off, it
mounts only a hidden `GET /user/aiUsage` that answers 404, so the public `/user/{pubkey}` can't answer it as a
profile.

| Route | Auth | What it does |
|---|---|---|
| `GET /ai/v1/models` | caller key | SoundAI's `/models`: status, body, `Content-Type`, `Retry-After` as it answers. Reads no quota |
| `POST /ai/v1/chat/completions` | caller key | Checks the body (422 naming the rule, nothing sent), takes a slot, admits it against the reader's quota, forwards it byte for byte with the deployment's key, passes the answer back and settles what it cost |
| `GET /user/ai/v1/models` | `verify_reader_session` | The models in `AI_GATEWAY_MODELS`, then the chat key's, each with a `use`, from settings (`{"object":"list","data":[{id, object, owned_by, max_tokens, use?}]}`); SoundAI isn't asked. Only with `AI_GATEWAY_READERS_ENABLED` |
| `POST /user/ai/v1/chat/completions` | `verify_reader_session` | The same rules and the same `forward_chat`, as caller `reader`, charged to the reader signed in: `user` may be left out, or must be theirs (else 422 "user must be left out, or be you"); it is then set and the body re-serialized. Only with `AI_GATEWAY_READERS_ENABLED` |
| `GET /user/aiUsage` | `verify_token` | The caller's own `AiUsageSummary`, in the success envelope |
| `GET /admin/aiUsage/{pubkey}` | `verify_token` + `verify_admin_access` | A reader's summary and their calls (`Page[AiUsageCallItem]`, newest first), raw as the admin surface answers |

- **Caller keys** (`auth.py`): `Authorization: Bearer <key>`, one of `AI_GATEWAY_CALLER_KEYS`' `name:key` entries,
  compared in constant time against every entry. The name goes on `request.state.ai_caller` and in the ledger. No
  JWT and no NIP-98: callers are services, which name the reader in the body's `user` (64 lowercase hex).
- **Two SoundAI keys** ([ADR 0003](../../../engineering-team/decisions/ai-gateway/0003-chat-models-have-their-own-key.md)).
  `SOUNDAI_OBSERVER_KEY` calls `AI_GATEWAY_MODELS`; `SOUNDAI_CHAT_KEY`, when set, calls `AI_GATEWAY_CHAT_MODELS`
  (`use:model`; uses `agent`, `chat`, `reasoning`). `forward_chat` picks the key, address and slots by the call's model.
- **The rules** (`router.checked`): `model` in `AI_GATEWAY_MODELS` or, with the chat key, `AI_GATEWAY_CHAT_MODELS`, `user` a hex pubkey, `max_tokens` an integer
  1..32,000 (each name at most 100 characters, the ledger's `model` column; the settings check it), `messages` a non-empty list, no field twice, only `model`, `messages`, `user`, `max_tokens`, `stream`,
  `stream_options`, `temperature`, `top_p`, `stop`, `tools` (a list of objects), `tool_choice` (a string or an
  object); on the reader route `user` may be left out (`checked(raw, user_required=False)`); `stream`, if present, a boolean; a streamed call must ask for
  `stream_options.include_usage: true`, which is how SoundAI reports what a stream cost.
- **Order of refusals**: 401 (key), 422 (body), 429 `X-Reason: ai-gateway-busy` (`Slots`, at most
  `AI_GATEWAY_MAX_CONCURRENT_CALLS` per process, `Retry-After: 30`; every caller shares them, so a benchmark call
  during a print makes the print a 429, which the Observer waits 15 minutes on), 429 `X-Reason: ai-token-quota` (`Retry-After`
  until the window lets enough go; none for a limit of 0), 503 `X-Reason: ai-usage-unavailable` (the ledger or the
  Policy can't be read, or no Policy resolves: metering never fails open). A reader over their limit only by
  what a call still running reserves is told that call is running (429 `ai-reader-busy`; a service, `ai-gateway-busy`),
  not that the quota is spent. SoundAI's own errors pass through with no
  `X-Reason`, but on the reader route its 401 and 403 (our key refused, logged as an error) are the 502 below, or the
  reader's app would sign them out, and its 429 is `ai-gateway-busy`; unreachable, or an answer that won't decode, is 502 `X-Reason: soundai-unreachable`.
- **Signed-in readers** (`reader.py`, ADR 0002). `verify_reader_session` reads the body under 2 MiB first
  (`READER_MAX_BODY_BYTES`; 413 by `Content-Length` or as it streams) and keeps it in `request._body`, so
  NIP-98's hash and the handler read the same bytes and a larger body is refused before sign-in; then it runs
  `verify_token`, unchanged, on its own `db_session()`, closed before the handler, never `get_db`'s, which would
  stay open through a stream. A store it can't use (`ai_quota.STORE_ERRORS`) is 503 `ai-usage-unavailable`, the
  one 503 `usage.unavailable()` / `unavailable_response()` build for every route. The name `reader` is refused in
  `AI_GATEWAY_CALLER_KEYS`. Order: 413, 401, 422, 429 `ai-reader-rate` (`AI_GATEWAY_READER_CALLS_PER_MINUTE`
  across replicas, by a digest of the pubkey; Redis down is 503 `ai-usage-unavailable`), 429 `ai-gateway-busy`
  (every slot held, or the readers' share, `AI_GATEWAY_MAX_READER_CALLS`, so the rest stay free for services),
  429 `ai-reader-busy` with `Retry-After: 10` (`AI_GATEWAY_MAX_CALLS_PER_READER` running), then the quota as above,
  with no grace: a reader past their limit is refused at once (D9). A client gone before its body is whole is a
  quiet 400, on both chat routes (`router.whole_body`).
  Slots are per SoundAI key: the chat key has `AI_GATEWAY_MAX_CONCURRENT_CHAT_CALLS`, no readers' share, and the
  per-reader cap counts on each key apart.
  `Slots.take(reader, chat=…)` answers a token or the `X-Reason` it refused with.
- **Metering** is `app/services/ai_quota.py` (`admit` reserves `max_tokens` + ⌈body/4⌉, committed before SoundAI
  is called; `settle` writes the cost once the call ends) and `app/services/ai_metering.py` (reading `usage`, the
  estimate when there is none, which counts tool calls' names and arguments too; a stream is read in one pass, and a
  line past 1 MiB is counted as text, unparsed). The chat route takes no `get_db` session: both open and commit their own.
- **Answers**: a stream is relayed as it arrives by a `_Stream` (its meter, `relay()` and the one `end()`), served
  by `_Relayed`, which ends the call when the response ends, the caller leaving included, since Starlette never
  closes its body. It says `X-Accel-Buffering: no`, or nginx hands it on some 16 KB at a time (seen on staging
  2026-12-22: a chat's words in lumps two seconds apart); a non-streamed 2xx is read whole first, so a body that won't decode is still a 502. Every ending
  frees the slot and settles once (`end` is idempotent); the settlement is shielded from the caller's cancellation.
  A whole call has 30 minutes (`CALL_DEADLINE_SECONDS`), checked at each wait on SoundAI and, for a stream, around
  the whole response, sends to a caller that stopped reading included: reaching it is a timeout like the client's
  own (sending: `unreachable`, nothing charged; once answering: `dropped`, by estimate, the connection cut). A slot
  held 35 minutes (`SLOT_LEAK_SECONDS`, past the deadline, so never a live call's) is taken as leaked.
- **Logs** carry the outcome, caller name (`reader` for a reader's own call), model, upstream status, duration and tokens charged: never a key, a
  message's text or the `user` value.
- The client (`client.py`) is not closed in the lifespan; the process exiting closes its sockets.
- **The `SOUNDAI_*` and `AI_GATEWAY_*` variables are not in `docker-compose.yml`, on purpose**: brainstorm-k8s sets
  them (the keys from a Secret). Locally, put them in `.env` (see `env.example`).

Limits live on the Policy (`scheduling.ai_token_limit`, null for uncapped, 0 for no AI;
`ai_token_window_seconds`, a rolling window, default 30 days), set through `/admin/scheduling`.
