# ADR 0002: Signed-in readers call the AI gateway with their session

**Status:** Proposed (for David to accept; the Gate B reviewer ratifies the classification)
**Date:** 2026-12-15
**Story:** [`stories/ai-gateway/2-signed-in-readers-call-the-gateway.md`](../../stories/ai-gateway/2-signed-in-readers-call-the-gateway.md)
**Amends:** [ADR 0001](0001-a-metered-soundai-gateway.md), whose Out of scope named "signed-in readers calling the
gateway themselves (JWT/NIP-98 callers)" and "per-caller rate limits".

## Context

ADR 0001 made this server the metered way to GetSoundAI's model. Its only caller is a service, the Observer, which
names the reader in the body's `user` and authenticates with a caller key. The operator now wants SoundAI to be every
reader's default model in Brainstorm-UI: in the Assistant's chat (`components/items/assistant/AssistantDrawer.tsx`,
which drafts list entries by tool calls, `services/addModel.ts`) and in the Observer printed in the browser
(`lib/frontPage/writer.ts`). A reader shouldn't need a key of their own, or know the setting exists; one of their own
(kind 12000, NIP-FA) stays a choice. Both features run in the browser today and call the reader's own provider
directly, so the browser must now reach SoundAI, metered against the reader's Policy, without ever holding
Brainstorm's key.

What the browser holds is the reader's session: a JWT from `/authChallenge` (or a NIP-98 event per request), checked
by `verify_token` (`app/utils/api_validators.py`), revocable by session version. The chat sends `tools` and
`tool_choice: "auto"`, which ADR 0001's field list refuses. CORS is already open to every origin
(`app/api.py`, `allow_origins=["*"]`, credentials off) and exposes `X-Reason` and `Retry-After`; the locked Starlette's
`GZipMiddleware` leaves `text/event-stream` uncompressed. `verify_token` takes its session from `get_db`, a
request-scoped dependency: it is closed only after the response has been sent, so on a streamed answer it would stay
open, in a transaction, for the whole call. ADR 0001 kept the chat route off `get_db` for that reason. `AI_GATEWAY_MAX_CONCURRENT_CALLS` defaults to 1 (a SoundAI
key's own limit), shared by every caller. Every Policy's `ai_token_limit` is null (uncapped) until an admin sets it.

Gate A (2026-12-15): the operator approved, with "Yes, go ahead with the server side first", the approach put to them:
a route that takes the reader's session, charging the reader signed in and never one named in the body; the tool
fields; and what the browser needs to call it.

The change trips these Light-profile triggers: an auth default (a session token now spends SoundAI tokens); a
cross-repo contract (Brainstorm-UI calls the route); response headers (the route's `X-Reason` values); request
routing (a new `/user/ai` prefix, which must be matched before the public `/user/{pubkey}` routes); values in more
than one repo (the `AI_GATEWAY_*` variables brainstorm-k8s sets, the `max_tokens` Brainstorm-UI reads); a wire format
(the `/user/ai/v1/models` answer). No schema or
migration: the ledger's `caller` column holds the new caller's name.

## Options considered

### How a reader authenticates

**Option A — the session, on its own prefix** *(chosen)*: `GET /user/ai/v1/models` and
`POST /user/ai/v1/chat/completions`, behind `verify_token` like every `/user` route. *Pro:* the browser already holds
the token; revocation and expiry come with it; the UI's OpenAI-style client needs only a base URL
(`<api>/user/ai/v1`) and the token as its key; the two routes' rules about `user` never meet. *Con:* a second pair of
paths to document.

**Option B — the same `/ai/v1` paths, taking a caller key or a session token.** *Pro:* one path. *Con:* one
`Authorization: Bearer` meaning two things, each compared against the other's store; the body's `user` trusted for one
kind of caller and forbidden to the other on the same route. A mistake in which rule applies spends one reader's
tokens on another's call.

**Option C — the Assistant signs each call (NIP-98), as ADR 0001 deferred.** *Con:* the browser holds the reader's
key, not the Assistant's; it doesn't fit this caller.

### Whose tokens a call spends

**Option A — always the reader signed in** *(chosen)*: the body's `user` must be absent or the signed-in pubkey (else
422), and the gateway sets it before forwarding. *Pro:* a token spends only its owner's quota; SoundAI still sees
`user`, as with the Observer. *Con:* the body is re-serialized, so it is no longer forwarded byte for byte.

**Option B — overwrite `user` silently.** *Con:* a client that sent someone else's pubkey gets an answer as if it
were honoured.

### How readers share SoundAI's capacity

**Option A — shared slots, a reader share, one call per reader** *(chosen)*: a reader's call takes one of the
process's `AI_GATEWAY_MAX_CONCURRENT_CALLS` slots, readers together may hold at most
`AI_GATEWAY_MAX_READER_CALLS` of them, and one reader at most `AI_GATEWAY_MAX_CALLS_PER_READER` (default 1). *Pro:*
one reader's tabs can't take every slot; an operator can keep slots for the Observer by setting the share below the
total. *Con:* per process, like the slots themselves.

**Option B — no new limits.** *Con:* one reader's open tabs hold every slot, and the Observer's prints, which wait 15
minutes after a busy refusal, fall behind.

**Option C — a SoundAI key for readers alone.** *Pro:* the Observer's capacity is untouched. *Con:* needs a second key
from GetSoundAI and a second client; worth it when readers outgrow a share of one key.

### Whether it can be turned on before the Policies have limits

**Option A — its own switch** *(chosen)*: `AI_GATEWAY_READERS_ENABLED`, off by default, and refused unless
`AI_GATEWAY_ENABLED`. *Pro:* the gateway can serve the Observer while admins set each Policy's `ai_token_limit`; until
then every Policy is uncapped, and turning readers on would give every signed-in reader unlimited SoundAI. *Con:* one
more variable.

**Option B — readers ride `AI_GATEWAY_ENABLED`.** *Con:* the moment the Observer is metered, readers are too, uncapped.

## Decisions

### D1 — Routes, and how they are mounted

`include_ai_gateway_routers` mounts `reader_router` at `/user/ai` with `Depends(verify_reader_session)` when both
`AI_GATEWAY_ENABLED` and `AI_GATEWAY_READERS_ENABLED` are on: `GET /v1/models` and `POST /v1/chat/completions`.
Mounted with the rest, before the public `/user` router. With readers off the paths don't exist: the public router's
`/{pubkey}` patterns have one or two segments and never match `/user/ai/v1/…`. (`/user/ai` itself, one segment, is
the public profile lookup's, as any one-segment path is; nothing is mounted there.)

`verify_reader_session` (`reader.py`) first reads the body under D4's cap, then runs `verify_token` unchanged, on a
session of its own (`db_session()`), closed
before the handler runs: no connection is held through the call. A store that can't be used for the check
(`ai_quota`'s store errors, or a 5xx `HTTPException` from a repo) is a 503 `X-Reason: ai-usage-unavailable`, not a
500; every 401 is `verify_token`'s own. Settings refuse
`AI_GATEWAY_READERS_ENABLED` without `AI_GATEWAY_ENABLED`, and `AI_GATEWAY_MAX_READER_CALLS` above
`AI_GATEWAY_MAX_CONCURRENT_CALLS`.

### D2 — The caller is `reader`

A reader's ledger rows carry `caller = "reader"`; the gateway's logs say `caller=reader`, never the pubkey, and the
rate limiter's warning names the bucket by digest (D6). `verify_token`'s own warnings are unchanged: on a Redis failure
its session-version cache names the pubkey, as on every `/user` route. `AI_GATEWAY_CALLER_KEYS`
refuses an entry named `reader`, so a service can't be taken for one.

### D3 — `user` is the reader signed in

The reader route checks the body with `checked(raw, user_required=False)`: the same rules, but `user` may be left
out (if present it must still be 64 lowercase hex). After the body passes them (D5), a `user` other than `request.state.jwt_data.nostr_pubkey` is a 422 ("user must
be left out, or be you"); then `user` is set to it and the body re-serialized
(`json.dumps(…, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`). A `NaN` or `Infinity` the parser
accepted can't be written back as JSON: a 422 "the body must be JSON". The reservation is reckoned on the bytes
sent.

### D4 — A reader's body is at most 2 MiB

Read up to `READER_MAX_BODY_BYTES` (2 MiB: well past a 128k-token context), refused with a 413 before it is parsed:
on a `Content-Length` above it, or as soon as the bytes read pass it. Nothing sent, no row. It is read in
`verify_reader_session`, before the session is checked: a NIP-98 sign-in hashes the whole body
(`app/utils/auth/nip98.py`, `request.body()`), so checked after it the cap would bound nothing. The bytes read are
kept on the request (`request._body`, where Starlette's `body()` caches them), so `nip98` and the handler read the
same capped bytes and the stream isn't read twice. A body too large is thus a 413 before it is a 401: a caller
learns only the cap. The service route keeps no cap (its callers are configured).

### D5 — The rules, and the tool fields

The rules are ADR 0001 D3's, the same function for both routes, with two more fields allowed: `tools` (a list of
objects) and `tool_choice` (a string or an object). Anything else about them is SoundAI's to judge; a model that
takes no tools answers with its own error, passed through, nothing charged. A reader's call must still send
`max_tokens` (the reservation) and, when streamed, `stream_options.include_usage: true`.

### D6 — Rate, then slots, then quota

In this order, after 413 (D4), 401 (no or bad session, `verify_token`'s own) and 422 (D3, D5):

| Refusal | Answer |
|---|---|
| More than `AI_GATEWAY_READER_CALLS_PER_MINUTE` (default 30) chat calls by this reader this minute (Redis, `rate_limit:ai_reader:<digest>`, the digest the first 32 hex characters of the pubkey's SHA-256) | 429, `X-Reason: ai-reader-rate`, `Retry-After` the window's rest |
| Redis can't be asked | 503, `X-Reason: ai-usage-unavailable` (metering never fails open) |
| The process's slots, or the readers' share, are all held | 429, `X-Reason: ai-gateway-busy`, `Retry-After: 30` |
| This reader already holds `AI_GATEWAY_MAX_CALLS_PER_READER` slots | 429, `X-Reason: ai-reader-busy`, `Retry-After: 10` |
| The quota, the ledger or the Policy | ADR 0001 D6, unchanged |

The limiter's own 429 (`_enforce_window`, which carries only `Retry-After`) is answered in `reader.py` with the
`X-Reason` added; a `RedisError` or `OSError` from it is the 503. The bucket is named by a digest, not the pubkey,
because `_enforce_window` logs the bucket's key on every refusal (D2). None of them writes a row or reaches SoundAI. Admission, forwarding, the answer, the deadline and settlement are
ADR 0001's (`forward_chat`), with the caller `reader`.

### D7 — The model list

`GET /user/ai/v1/models` answers `{"object": "list", "data": [{"id", "object": "model", "owned_by": "brainstorm",
"max_tokens": 32000}]}`, one entry per `AI_GATEWAY_MODELS` name, from settings: no SoundAI call, no rate, no quota.
`max_tokens` is the gateway's own cap, which the UI's writer reads as a model's longest answer
(`lib/frontPage/writer.ts`, `count(entry, "max_tokens")`).

### D8 — Estimates count tool calls

When an answer carries no `usage`, its estimate counts the characters of each tool call's `function.name` and
`function.arguments` (a stream's deltas and a whole answer's message alike), as it counts `content`: a tool-call
answer has no `content` and would otherwise be estimated at nothing.

### D9 — No grace for readers; grace is per caller (added at Gate B)

ADR 0001's grace (a call past the limit is admitted within `AI_QUOTA_GRACE_SECONDS` of an `under_limit` one) was
accepted as "one print" of overshoot, when the Observer's once-a-day print was the only caller. A reader chatting
past their limit would instead be admitted for the whole 600 s at the reader rate, several times a monthly limit,
and one caller's calls would open grace for another's. So `admit` looks for grace only for a service (`caller` other
than `reader`), and only among that same caller's rows for the reader (`has_under_limit_admission_since_on_db`
takes the caller). A reader past their limit is refused at once; the Observer's print keeps its grace, opened by its
own calls only. Rejected: keeping a shared grace and recording readers' limit as soft (no bound a plan can state).
A service's grace is bounded by what that service sends in `AI_QUOTA_GRACE_SECONDS`, which is one print only for the
Observer (ADR 0001 Consequences, corrected 2026-12-15).

## Consequences

- A signed-in reader can spend SoundAI tokens up to their Policy's limit from any page that holds their session. Until
  an admin sets the limits, readers stay off (`AI_GATEWAY_READERS_ENABLED`).
- GetSoundAI sees what readers send by default, where before it saw only the Observer's fallback papers. Brainstorm-UI
  says so before a reader's first call, as its Observer fallback notice does.
- With the default of one slot, a reader's chat and the Observer's prints wait on each other. Raising
  `AI_GATEWAY_MAX_CONCURRENT_CALLS` (with GetSoundAI's agreement) and keeping `AI_GATEWAY_MAX_READER_CALLS` below it
  is an ops decision, in brainstorm-k8s: at the defaults (one slot, a share of one) a reader's chat can hold the
  Observer's only slot.
- A reader's limit is hard (D9): a chat is stopped at the limit, mid-conversation, where a print is not.
- Slots and the per-reader cap are per process: with several replicas a reader may hold one call per replica. The rate
  and the quota hold across replicas (Redis, PostgreSQL).
- Whether SoundAI's model takes tool calls is not known here: the chat on SoundAI depends on it. If it doesn't, the
  gateway passes SoundAI's error back, charges nothing, and the UI keeps the reader's own model for the chat.
- A reader's call is not forwarded byte for byte (D3); the service route's still is.

## Out of scope

Brainstorm-UI's changes (SoundAI as the default in the chat and the browser print, the Observer fallback rule, the
settings made optional); brainstorm-k8s' variables; a second SoundAI key for readers (Option C); per-reader limits
across replicas; the Observer service.
