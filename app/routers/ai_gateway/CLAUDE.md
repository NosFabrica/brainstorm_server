# app/routers/ai_gateway

The metered way to GetSoundAI's OpenAI-compatible model server: services such as the Observer's fallback writer call
SoundAI through here, and each reader's tokens are counted and limited by their Policy
([ADR ai-gateway/0001](../../../engineering-team/decisions/ai-gateway/0001-a-metered-soundai-gateway.md),
[story](../../../engineering-team/stories/ai-gateway/1-metered-soundai-gateway.md)). Mounted only when
`AI_GATEWAY_ENABLED` (`include_ai_gateway_routers`, before `admin_router` and the public `/user` router). Off, it
mounts only a hidden `GET /user/aiUsage` that answers 404, so the public `/user/{pubkey}` can't answer it as a
profile.

| Route | Auth | What it does |
|---|---|---|
| `GET /ai/v1/models` | caller key | SoundAI's `/models`: status, body, `Content-Type`, `Retry-After` as it answers. Reads no quota |
| `POST /ai/v1/chat/completions` | caller key | Checks the body (422 naming the rule, nothing sent), takes a slot, admits it against the reader's quota, forwards it byte for byte with the deployment's key, passes the answer back and settles what it cost |
| `GET /user/aiUsage` | `verify_token` | The caller's own `AiUsageSummary`, in the success envelope |
| `GET /admin/aiUsage/{pubkey}` | `verify_token` + `verify_admin_access` | A reader's summary and their calls (`Page[AiUsageCallItem]`, newest first), raw as the admin surface answers |

- **Caller keys** (`auth.py`): `Authorization: Bearer <key>`, one of `AI_GATEWAY_CALLER_KEYS`' `name:key` entries,
  compared in constant time against every entry. The name goes on `request.state.ai_caller` and in the ledger. No
  JWT and no NIP-98: callers are services, which name the reader in the body's `user` (64 lowercase hex).
- **The rules** (`router.checked`): `model` in `AI_GATEWAY_MODELS`, `user` a hex pubkey, `max_tokens` an integer
  1..32,000 (each name at most 100 characters, the ledger's `model` column; the settings check it), `messages` a non-empty list, no field twice, only `model`, `messages`, `user`, `max_tokens`, `stream`,
  `stream_options`, `temperature`, `top_p`, `stop`; `stream`, if present, a boolean; a streamed call must ask for
  `stream_options.include_usage: true`, which is how SoundAI reports what a stream cost.
- **Order of refusals**: 401 (key), 422 (body), 429 `X-Reason: ai-gateway-busy` (`Slots`, at most
  `AI_GATEWAY_MAX_CONCURRENT_CALLS` per process, `Retry-After: 30`; every caller shares them, so a benchmark call
  during a print makes the print a 429, which the Observer waits 15 minutes on), 429 `X-Reason: ai-token-quota` (`Retry-After`
  until the window lets enough go; none for a limit of 0), 503 `X-Reason: ai-usage-unavailable` (the ledger or the
  Policy can't be read, or no Policy resolves: metering never fails open). SoundAI's own errors pass through with no
  `X-Reason`; unreachable, or an answer that won't decode, is 502 `X-Reason: soundai-unreachable`.
- **Metering** is `app/services/ai_quota.py` (`admit` reserves `max_tokens` + ⌈body/4⌉, committed before SoundAI
  is called; `settle` writes the cost once the call ends) and `app/services/ai_metering.py` (reading `usage`, the
  estimate when there is none). The chat route takes no `get_db` session: both open and commit their own.
- **Answers**: a stream is relayed as it arrives (`_Relayed` ends the call when the response ends, the caller
  leaving included, since Starlette never closes its body); a non-streamed 2xx is read whole first, so a body that
  won't decode is still a 502. Every ending frees the slot and settles once (`end` is idempotent); the settlement
  is shielded from the caller's cancellation. A whole call has 30 minutes (`CALL_DEADLINE_SECONDS`), checked at each
  wait on SoundAI: reaching it is a timeout like the client's own there (sending: `unreachable`, nothing charged;
  reading the answer: `dropped`, by estimate). A slot held 35 minutes (`SLOT_LEAK_SECONDS`, past the deadline, so
  never a live call's) is taken as leaked.
- **Logs** carry the outcome, caller name, model, upstream status, duration and tokens charged: never a key, a
  message's text or the `user` value.
- The client (`client.py`) is not closed in the lifespan; the process exiting closes its sockets.
- **The `SOUNDAI_*` and `AI_GATEWAY_*` variables are not in `docker-compose.yml`, on purpose**: brainstorm-k8s sets
  them (the keys from a Secret). Locally, put them in `.env` (see `env.example`).

Limits live on the Policy (`scheduling.ai_token_limit`, null for uncapped, 0 for no AI;
`ai_token_window_seconds`, a rolling window, default 30 days), set through `/admin/scheduling`.
