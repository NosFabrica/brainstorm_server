# Test Plan: Story 2 — Signed-in readers call the AI gateway with their session

**Story:** `engineering-team/stories/ai-gateway/2-signed-in-readers-call-the-gateway.md`
**ADR:** `engineering-team/decisions/ai-gateway/0002-signed-in-readers-call-the-gateway.md`
**Date:** 2026-12-15

## Approach

- **Fast suite, no backend, no network.**
  - `tests/test_ai_gateway_readers.py` (new) — the `/user/ai/v1` routes on a fresh `FastAPI()` built by
    `include_ai_gateway_routers` with both switches patched on, as story 1's tests build theirs. SoundAI is the shared
    `httpx.MockTransport` fake (`Upstream`, recording every request: "nothing sent" is an empty record) and metering
    the shared `Metering` recorder in place of `ai_quota.admit` / `settle`. `verify_token` is overridden with a chosen
    `JWTData` except in the sign-in tests (R2*), which run the real dependency with a real `create_jwt_token` token and
    `read_session_version_on_db` patched. Redis is a small fake counter patched into the rate limiter
    (`get_redis_client`), with a mode that raises `redis.exceptions.ConnectionError`, which is what `redis.asyncio`
    raises when the server is gone.
  - `tests/test_ai_gateway.py` (existing) — the tool fields on the service route, `reader` refused as a caller-key
    name, the settings' new checks, and `Slots` with readers (the class is tested directly, as U10 does).
  - `tests/test_ai_quota.py` (existing) — the metering estimate for tool calls, beside the stream reader's tests.
  - `tests/ai_gateway_support.py` — gains the reader constants and the fake Redis.
- **The real app** (`app.api.app`) for the CORS preflight and the GZip sentinel, with readers off, since CORS is
  path-independent: a preflight to `/user/ai/v1/chat/completions` is answered by the middleware before routing.
- **Manual (`M*`)**, on staging once ops turn readers on.

## Coverage map

| Criterion | Handle | Test |
|---|---|---|
| AC1 off: no reader route, either way the gateway is | R1 | `test_readers_off_mounts_no_reader_route` (gateway on and off: `/user/ai/v1/models` and `/chat/completions` 404 and absent from `openapi()["paths"]`; `/ai/v1/models` still mounted when the gateway is on) |
| AC1 the real app has none | R1b | `test_the_real_app_serves_no_reader_route` (`routes_of(app.api.app)`) |
| AC1 settings' cross-checks and defaults | R1c | `test_readers_need_the_gateway`, `test_reader_share_must_fit_the_slots`, `test_reader_limits_are_positive` (0 and -1 refused for each), `test_reader_defaults` |
| AC2 the session signs in | R2 | `test_reader_routes_need_a_session` (parametrized: no header, garbage, expired JWT, revoked session, a caller key, a `Nostr` header that won't verify: 401; nothing sent, no admit) |
| AC2 the sign-in store down | R2d | `test_a_store_failure_at_sign_in_is_a_503` (parametrized over story 1's `STORE_FAILURES`, raised by `read_session_version_on_db`: 503 `X-Reason: ai-usage-unavailable`; nothing sent, no admit) |
| AC2 the session is closed before the call | R2e | `test_the_sign_in_session_is_closed_before_admission` (`db_session` patched with a recorder: closed before `admit` is called, on a streamed call) |
| AC2 Redis down at sign-in | R2f | `test_redis_down_at_sign_in_falls_back_to_the_database` (the real `verify_token` and `read_session_version_on_db`, the session-version cache's Redis raising `redis.exceptions.ConnectionError` on get and set, the database read patched to 0: admitted, 200) |
| AC2 a real token passes | R2b | `test_a_real_session_token_is_admitted` (real `verify_token`, a fresh `create_jwt_token`, session version 0) |
| AC2/edge: neither door opens with the other's key | R2c | `test_a_session_token_is_no_caller_key` (a valid JWT to `/ai/v1/chat/completions`: 401) |
| AC3 `user` left out or the reader's | R3 | `test_user_left_out_or_yours_is_charged_to_you` (both: `admit(pubkey=READER, caller="reader")`; SoundAI's body has `user` = READER) |
| AC3 someone else's `user` | R3b | `test_someone_elses_user_is_a_422` (STRANGER; READER in upper case; nothing sent, no admit) |
| AC3/edge: `user` repeated | R3c | `test_a_repeated_user_is_a_422` (raw body with READER then STRANGER) |
| AC3 `reader` isn't a caller-key name | R3d | `test_reader_is_not_a_caller_key_name` |
| AC4 2 MiB cap | R4 | `test_a_body_over_2_mib_is_a_413` (parametrized: declared `Content-Length`, and a chunked body with none; 2,097,152 bytes passes the cap and 2,097,153 is a 413; nothing sent, no admit, no slot) |
| AC4 the cap comes before sign-in | R4b | `test_the_cap_is_checked_before_sign_in` (the real sign-in check; a body over the cap with an `Authorization: Nostr` header: 413, and `validate_nip98_event` never called; under the cap, the NIP-98 check reads the same bytes the handler forwards) |
| AC5 the same rules | R5 | `test_reader_bodies_break_the_same_rules` (the service route's U5 cases, `user` aside, through the reader route: same 422 text) |
| AC5 NaN / Infinity | R5b | `test_nan_or_infinity_is_a_422` (`temperature: NaN`, `top_p: Infinity`) |
| AC6 tool fields accepted, both routes | R6 | `test_tool_fields_are_forwarded` (service: byte for byte; reader: `tools`/`tool_choice` reach SoundAI as sent) |
| AC6 tool fields' types | R6b | `test_tool_fields_of_the_wrong_type_are_a_422` (`tools`: an object, a list holding a string; `tool_choice`: a number, a list) |
| AC6/edge: re-serialized body | R6c | `test_a_readers_body_keeps_text_and_numbers` (non-ASCII `content` arrives as UTF-8, `temperature: 0.7` as `0.7`) |
| AC7 rate | R7 | `test_past_the_rate_is_a_429` (limit 2: third call 429 `ai-reader-rate` with `Retry-After`; no admit, no slot; the rate key is the pubkey's digest, the same for every call by one reader and different for another) |
| AC7 Redis down | R7b | `test_redis_down_is_a_503` (parametrized: `redis.exceptions.ConnectionError` and `OSError` from the limiter; `X-Reason: ai-usage-unavailable`; nothing sent) |
| AC7 refused bodies and the model list aren't counted | R7c | `test_refused_bodies_and_the_model_list_are_not_counted` |
| AC8 per-reader cap | R8 | `test_a_second_call_from_one_reader_is_reader_busy` (a stream held open: the second call is 429 `ai-reader-busy`, `Retry-After: 10`; another reader's is admitted when the share allows) |
| AC8 the share | R8b | `test_readers_share_of_the_slots` (`Slots` directly: total 3, share 2, per reader 1: two readers take two, a third reader is refused with `ai-gateway-busy`, a service still takes the third slot) |
| AC8 the share used up, slots to spare, through the route | R8e | `test_readers_share_used_up_is_gateway_busy` (total 2, share 1: one reader's call held, another reader's is 429 `ai-gateway-busy`, `Retry-After: 30`; a service call is admitted) |
| AC8 the slots are full | R8c | `test_every_slot_held_is_gateway_busy` (a service holds the one slot: a reader's call is 429 `ai-gateway-busy`, `Retry-After: 30`) |
| AC8 freed on every ending, reclaimed | R8d | `test_a_readers_slot_is_freed_on_every_ending` (answered, SoundAI refused, unreachable, quota refused, the caller leaving mid-stream) and `test_a_readers_leaked_slot_is_reclaimed` |
| AC9 the rest is story 1's | R9 | `test_quota_refusal_reaches_the_reader` (429 `ai-token-quota`), `test_usage_unavailable_reaches_the_reader` (503), `test_a_readers_stream_is_relayed_and_settled` (chunks unchanged, settled `answered` with the reported usage) |
| AC10 model list | R10 | `test_reader_model_list_comes_from_settings` (two models configured: both, in order, with `max_tokens` 32000; SoundAI not called; no admit) |
| AC11 estimates count tool calls | R11 | `test_tool_calls_count_in_the_estimate` (`StreamMeter` over deltas carrying `tool_calls[].function` pieces; `BodyMeter` over a message with `tool_calls`; each `text_chars` = the name and argument characters) |
| AC15 no grace for readers (Gate B) | R15 | `test_a_reader_past_the_limit_gets_no_grace`; `test_admit_past_the_limit_looks_for_grace_in_its_window` (grace asked for the same caller); the grace lookup's SQL names the caller (`tests/test_ai_quota.py`) |
| AC11/edge: a streamed tool-call answer without usage | R11b | `test_a_tool_call_stream_without_usage_is_charged_for_its_calls` (through the reader route: charge > the prompt's estimate alone) |
| AC12 CORS on the real app | R12 | `test_the_real_app_answers_a_readers_preflight` (`OPTIONS` with `Origin`, `Access-Control-Request-Method: POST`, `Access-Control-Request-Headers: authorization, content-type`: allowed; a `GET /health` with `Origin` exposes `X-Reason` and `Retry-After`) |
| AC12 event streams aren't gzipped | R12b | `test_gzip_leaves_event_streams_alone` (`"text/event-stream"` in Starlette's `DEFAULT_EXCLUDED_CONTENT_TYPES`, and the real app's `GZipMiddleware` is built with the default) |
| AC13 docs | R13 | `test_env_example_names_the_reader_settings` (the four names in `env.example`) + review |
| AC14 logs | R14 | `test_reader_logs_say_reader_and_nothing_private` (caplog, through an answered call and a rate refusal: `caller=reader`; never READER, the token or SECRET_TEXT) |

## AC → handle lines

- AC1 → R1, R1b, R1c
- AC2 → R2, R2b, R2c, R2d, R2e, R2f
- AC3 → R3, R3b, R3c, R3d
- AC4 → R4, R4b
- AC5 → R5, R5b
- AC6 → R6, R6b, R6c
- AC7 → R7, R7b, R7c
- AC8 → R8, R8b, R8c, R8d, R8e
- AC9 → R9
- AC10 → R10
- AC11 → R11, R11b
- AC15 → R15
- AC12 → R12, R12b
- AC13 → R13
- AC14 → R14

## Edge cases, regression sentinels and what isn't covered

- **Sentinel S1, beyond any criterion:** `/user/ai/v1/models` and `/user/ai/v1/chat/completions` are never
  answered by the public `/user/{pubkey}` router as a profile, with readers off or on: the public router mounted after
  the gateway, as in `app/routers/router.py`, and the paths are 404 off and the gateway's answer on
  (`test_reader_paths_are_never_a_profile`).
- **Sentinel S2:** a reader's call that SoundAI refuses because the model takes no tools (a 400 naming `tools`) passes
  SoundAI's status and body back and is settled `refused_upstream` with nothing charged
  (`test_a_model_without_tools_is_passed_back_uncharged`).
- **Sentinel S3:** the service route still forwards byte for byte with the tool fields present (inside R6): a
  regression to re-serializing for services would change the bytes.
- **Sentinel S4:** a rate refusal leaves the quota untouched: no admit was recorded (inside R7).
- **Error paths:** SoundAI unreachable and undecodable answers (story 1's U8c) go through the same `forward_chat`
  and are covered there; R8d runs "unreachable" through the reader route. Redis down for the rate: R7b. Redis down at sign-in: R2f (the cache falls back to
  PostgreSQL). PostgreSQL down at sign-in: R2d; at admission: R9's 503 (story 1's U7c covers the real exceptions). A NIP-98 header that
  doesn't verify: R2.
- **Not covered:** a NIP-98 sign-in that succeeds, and one of an unregistered pubkey: `verify_token` is unchanged
  and its NIP-98 paths are tested where it is (`tests/test_session_revocation.py`); the reader route only wraps it,
  which R2b and R2d test on the JWT path. The readers' limits across replicas (per process by design, ADR 0002); a real SoundAI taking tool
  calls (not reachable here: M1); a real browser's preflight and streaming (M2).

## Manual (staging, after ops)

- **M1:** with a reader's session, `POST /user/ai/v1/chat/completions` with a small `tools` list and
  `tool_choice: "auto"`: SoundAI answers a tool call, or its error says it takes none (decides the chat's default).
- **M2:** from Brainstorm-UI's origin in a browser, a streamed call arrives token by token, and a 429's `X-Reason` is
  readable from script.
