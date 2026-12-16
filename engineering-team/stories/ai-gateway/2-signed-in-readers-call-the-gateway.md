# Story 2: Signed-in readers call the AI gateway with their session

**Status:** In progress (Gate A approved 2026-12-15)
**Created:** 2026-12-15
**Type:** Feature
**Source spec:** the operator, after story 1: "now that we have token limits, we need to allow users to use Sound AI
in the Brainstorm Assistant and Observer. By default, Sound AI should be the model they use. They can always add their
claude/codex, but it should not be necessary or they shouldn't even have to know this is a setting." Then, on the
plan put to them: "Yes, go ahead with the server side first".
**Classification:** ADR — [`decisions/ai-gateway/0002-signed-in-readers-call-the-gateway.md`](../../decisions/ai-gateway/0002-signed-in-readers-call-the-gateway.md)
(an auth default, a cross-repo contract, response headers, request routing, values in more than one repo, a wire
format). Standard phases.
**Builds on:** [story 1](1-metered-soundai-gateway.md) (the gateway, the quota, the ledger).

## Background

Story 1's gateway takes only services, with a caller key, naming the reader in the body. Brainstorm-UI's Assistant
chat and its in-browser Observer print run in the browser with the reader's own model key; to make SoundAI the default,
the browser must call the gateway itself, with what it holds: the reader's session. This story is the server half:
the route, the rules that keep a session spending only its owner's tokens, and the limits that keep readers from
crowding out the Observer. The UI's half is a later story in Brainstorm-UI.

## User-facing description

A signed-in reader's app can ask SoundAI for a chat completion at `<api>/user/ai/v1/chat/completions`, with their
session token as the key, and list the models at `<api>/user/ai/v1/models`. Each call counts against their plan's AI
allowance, as the Observer's prints for them do. Nothing changes until an operator turns it on.

## Acceptance criteria

- [ ] **AC1 — off unless both switches are on.** With `AI_GATEWAY_READERS_ENABLED` unset or false, neither
      `GET /user/ai/v1/models` nor `POST /user/ai/v1/chat/completions` exists (404, absent from the OpenAPI
      document), whether `AI_GATEWAY_ENABLED` is on or not, and the `/ai/v1` routes are unchanged. Settings refuse
      `AI_GATEWAY_READERS_ENABLED` without `AI_GATEWAY_ENABLED`, and `AI_GATEWAY_MAX_READER_CALLS` above
      `AI_GATEWAY_MAX_CONCURRENT_CALLS`. `AI_GATEWAY_MAX_READER_CALLS`, `AI_GATEWAY_MAX_CALLS_PER_READER` and
      `AI_GATEWAY_READER_CALLS_PER_MINUTE` are positive integers, defaults 1, 1 and 30.
- [ ] **AC2 — the session signs in.** Both routes need what every `/user` route needs (`verify_token`: a session JWT,
      or a NIP-98 event of a registered pubkey). No token, a bad or expired one, a revoked session, or a caller key
      is a 401; nothing is sent to SoundAI and no row is written. When the store the check reads can't be used, it is
      a 503 with `X-Reason: ai-usage-unavailable`, nothing sent. The session the check used is closed before the call
      is admitted: no database connection is held while SoundAI answers.
- [ ] **AC3 — the reader signed in pays.** The body's `user` may be left out or be the signed-in pubkey; any other
      value is a 422 ("user must be left out, or be you"), nothing sent. The call is admitted for, charged to and
      forwarded with `user` = the signed-in pubkey, and its ledger row's `caller` is `reader`. `AI_GATEWAY_CALLER_KEYS`
      refuses an entry named `reader`.
- [ ] **AC4 — a body is at most 2 MiB.** A reader's body over 2 MiB (2,097,152 bytes) is a 413, whether its
      `Content-Length` says so or the bytes read pass it; nothing sent, no row, no slot. The cap is checked before
      the session, so no sign-in (a NIP-98 one hashes the body) reads past it.
- [ ] **AC5 — the same rules as the service route.** A reader's body is refused with 422 on every rule `/ai/v1`
      refuses (story 1 AC5), checked by the same function. A body holding `NaN` or `Infinity` is a 422 "the body must
      be JSON".
- [ ] **AC6 — tool calls are allowed.** On both routes, `tools` (a list of JSON objects) and `tool_choice` (a string
      or a JSON object) are accepted and forwarded; `tools` that isn't a list of objects, or `tool_choice` of another
      type, is a 422 naming the field. A reader's body is forwarded as parsed, with `user` set; a service's is still
      forwarded byte for byte.
- [ ] **AC7 — a reader's rate.** More than `AI_GATEWAY_READER_CALLS_PER_MINUTE` chat calls by one reader in a minute
      (counted in Redis, across replicas, after the 413, 401 and 422 checks) is a 429 with `X-Reason: ai-reader-rate`
      and `Retry-After`; when Redis can't be asked, a 503 with `X-Reason: ai-usage-unavailable`. Neither takes a slot,
      writes a row or reaches SoundAI. The model list is not counted.
- [ ] **AC8 — readers share the slots.** A reader's call takes one of the process's slots. When every slot is held, or
      readers already hold `AI_GATEWAY_MAX_READER_CALLS`, it is a 429 `X-Reason: ai-gateway-busy`, `Retry-After: 30`;
      when this reader already holds `AI_GATEWAY_MAX_CALLS_PER_READER`, a 429 `X-Reason: ai-reader-busy`,
      `Retry-After: 10`. A service call is still admitted while readers hold their whole share and slots remain. A
      reader's slot is freed on every ending (story 1 AC10) and reclaimed after `SLOT_LEAK_SECONDS` like any other.
- [ ] **AC9 — the rest is story 1's.** Once a slot is taken, a reader's call is admitted against their quota, forwarded,
      answered (a stream as it arrives), bounded by the deadline and settled exactly as a service's: the same
      `forward_chat`. A quota refusal is story 1's 429 `ai-token-quota`; an unreadable ledger or Policy its 503.
- [ ] **AC10 — the model list.** `GET /user/ai/v1/models` answers 200 `{"object": "list", "data": [...]}`, one entry
      `{"id": <name>, "object": "model", "owned_by": "brainstorm", "max_tokens": 32000}` per `AI_GATEWAY_MODELS` name,
      in the order configured; it calls no SoundAI, reads no quota and isn't rate-counted.
- [ ] **AC11 — estimates count tool calls.** An answer with no `usage` (streamed or whole) is estimated on the
      characters of its `content`, reasoning and each tool call's `function.name` and `function.arguments`.
- [ ] **AC12 — a browser can read it.** The real app's CORS answers a preflight from any origin for both routes with
      `Authorization` and `Content-Type` allowed, and exposes `X-Reason` and `Retry-After`; an event stream is not
      gzipped (Starlette's `GZipMiddleware` excludes `text/event-stream`).
- [ ] **AC13 — documented.** `env.example` gains the four variables; `app/routers/ai_gateway/CLAUDE.md`,
      `app/routers/CLAUDE.md`, `app/utils/CLAUDE.md`, `app/services/CLAUDE.md` (what `ai_metering` counts) and the
      root `CLAUDE.md` describe the reader routes.
- [ ] **AC15 — no grace for readers (Gate B, ADR D9).** A reader past their limit is refused at once: `admit` reads
      no grace for caller `reader`, and a service's grace counts only its own `under_limit` rows for that reader.
- [ ] **AC14 — logs.** A reader's call logs `caller=reader` and story 1's fields, never the pubkey, a token or a
      message's text; a rate refusal's warning names the bucket by a digest of the pubkey, never the pubkey.
      (`verify_token`'s own warnings are unchanged, as on every `/user` route.)

## Design note

The decisions, with options considered, are ADR 0002's. In short:

- **Approach.** A new module `app/routers/ai_gateway/reader.py`: `verify_reader_session` (the capped body read,
  kept on the request, then `verify_token` on its own `db_session()`, closed before the handler; a store failure a
  503), `reader_router` with the two routes, `checked(raw, user_required=False)`, the `user` rule, the re-serialization and the rate check (the
  limiter's 429 answered with `X-Reason: ai-reader-rate`, a Redis error the 503; the bucket named by a digest of the
  pubkey, since the limiter logs bucket keys), then
  `router.forward_chat(raw, body, caller="reader", reader=pubkey)`. `router.py`: `ALLOWED_FIELDS` gains `tools` and
  `tool_choice`, `_breaks_a_rule` their types and `user_required` (default true: the service route is unchanged);
  `Slots.take` takes an optional reader and refuses by the share and the per-reader cap; `forward_chat` takes
  `reader` and answers `ai-reader-busy`. `__init__.py` mounts `reader_router` at `/user/ai` with
  `verify_reader_session` when both switches are on.
  `app/core/config.py`: the four settings, two cross-checks, and `reader` refused as a caller-key name.
  `app/utils/rate_limiting/rate_limiting.py`: `validate_ai_reader_call_allowed(pubkey)` on `_enforce_window`.
  `app/services/ai_metering.py`: `_text_in` counts tool calls.
- **Rejected alternative:** the same `/ai/v1` paths taking either a caller key or a session (ADR 0002, Option B): one
  header meaning two things, and the body's `user` trusted or forbidden on the same route, so a wrong branch spends
  one reader's tokens on another's call.
- **Blast radius.** New: `app/routers/ai_gateway/reader.py`, `tests/test_ai_gateway_readers.py`, this story, its test
  plan, ADR 0002. Changed: `app/routers/ai_gateway/router.py`, `app/routers/ai_gateway/__init__.py`,
  `app/core/config.py`, `app/utils/rate_limiting/rate_limiting.py`, `app/services/ai_metering.py`, `env.example`,
  `tests/test_ai_gateway.py` (the tool fields on the service route, the `reader` key name, `Slots`'s new argument),
  `tests/test_ai_quota.py` (the tool-call estimate and D9's grace, where the metering tests live),
  `app/services/ai_quota.py` and `app/repos/ai_usage_repo.py` (added at Gate B, D9: no grace for `reader`, the grace
  lookup takes the caller; `admit` otherwise takes the caller name as given and the pubkey from `forward_chat`), `app/repos/CLAUDE.md`
  (the grace lookup's row), two comments that would go
  stale: `app/routers/router.py` (the comment above `include_ai_gateway_routers`, whose place before
  `public_user_router` D1's routing rests on, lists what the gateway mounts) and `app/db_models/__init__.py` (the
  `ai_usage.caller` column's comment says it is a caller key's name; it becomes that or `reader`; no schema change), `tests/ai_gateway_support.py`
  (fakes the reader tests share), the CLAUDE.md files of `app/routers/ai_gateway/`, `app/routers/`, `app/utils/`,
  `app/services/` (its `ai_metering` row says which text is counted) and the root. **Affected but not edited:**
  `tests/test_ai_usage_reads.py` (it builds its app with `include_ai_gateway_routers` and imports
  `tests/ai_gateway_support.py`; both change only by addition, with readers off by default);
  `app/utils/auth/nip98.py` (its `request.body()` returns the capped bytes kept on the request);
  `app/routers/ai_gateway/auth.py` (`verify_ai_caller` calls `parse_caller_keys`, which now refuses `reader`: a
  deployment naming a key `reader` fails at settings load, never at a call); `app/routers/user/router.py`'s public
  `/{pubkey}` (it answers `/user/ai`, one segment, as it does any; the reader paths have three and never reach it); the `ai_usage` table (`caller` is a free string up to 32 characters); `app/api.py` (CORS and GZip already serve AC12: checked, not changed); `app/utils/api_validators.py`
  (`verify_token` as it is). **Not changed:** the migrations and the models' schema, `/user/aiUsage` and
  `/admin/aiUsage`, billing, the MCP. Outside this repo (OPEN.md rows): Brainstorm-UI's default model, brainstorm-k8s'
  variables, and checking that SoundAI's model takes tool calls.
- **Beyond the blast radius, and why.** `engineering-team/OPEN.md` (the follow-ups above), the intake line
  (`engineering-team/stories/_intake.md`), ADR 0001's Out of scope (a pointer to ADR 0002), and the review files in
  `engineering-team/reviews/ai-gateway/`.

## Edge cases and regression sentinels

- A session token sent to `/ai/v1/chat/completions` is a 401 there (it is no caller key), and a caller key sent to
  `/user/ai/v1/chat/completions` is a 401 here: neither door opens with the other's key.
- `user` in upper-case hex of the signed-in pubkey: 422 (the rule is 64 lowercase hex, then equality).
- A reader body that repeats `user` (once theirs, once another's): 422, refused as a repeated field before the `user`
  rule could read either.
- `/user/ai/v1/models` is not answered by the public `/user/{pubkey}` lookup, and with readers off is a 404, not a
  profile.
- The session `verify_token` used is closed before admission, on a streamed answer too.
- A body with no `Content-Length` (chunked) that passes 2 MiB mid-read: 413, the rest not read.
- Readers hold their share with slots to spare: a service call is admitted, a second reader's is `ai-gateway-busy`.
- One reader's two tabs: the second call is `ai-reader-busy` while the first runs, and admitted once it ends (any
  ending, a disconnect included).
- A rate refusal and a busy refusal leave the quota untouched (no admission ran), and a refused call still counts
  toward the minute's rate.
- A reader's re-serialized body keeps non-ASCII text as UTF-8, and floats as given (`0.7` stays `0.7`).
- A streamed tool-call answer without `usage` is charged more than its prompt alone.

## Gate A

2026-12-15, operator: "Yes, go ahead with the server side first", answering the plan put to them (a route taking the
reader's session, charging the reader signed in and never one named in the body; `tools` and `tool_choice`; what the
browser needs, CORS included; then the UI). The classification (ADR) is the implementer's, for the Gate B reviewer to
ratify. Two decisions here weren't in that plan and are the implementer's, for Gate B: the separate switch
(ADR 0002, last option) and the readers' rate and slot limits. Gate-command deviation, as for story 1: `poe check_all`
with integration tests deselected; the baseline was green before work began (3,166 passed, 269 deselected).

## AC → handle lines

Filled by the test plan: [`2-signed-in-readers-call-the-gateway.test-plan.md`](2-signed-in-readers-call-the-gateway.test-plan.md).
