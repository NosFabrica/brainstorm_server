# Test Plan: Story 1 — A metered gateway to SoundAI, with token limits per plan

**Story:** `engineering-team/stories/ai-gateway/1-metered-soundai-gateway.md`
**ADR:** `engineering-team/decisions/ai-gateway/0001-a-metered-soundai-gateway.md`
**Date:** 2026-12-15

## Approach

- **Fast suite (`U*`, `S*`), no backend, no network.** Four files:
  - `tests/test_ai_gateway.py` — the `/ai/v1` routes. SoundAI is faked with `httpx.MockTransport` (the client getter
    patched, as the trial's tests did); the handler records every request, so "nothing sent" is an empty record. The
    routes are mounted on a fresh `FastAPI()` by `include_ai_gateway_routers` with the flag patched on, so `app.api`
    is untouched. `ai_quota.admit` and `ai_quota.settle` are patched with recorders (an admission chosen per test, and
    the settlement each call ended with), so the route's contract with metering is asserted without a database.
    Streaming is driven below HTTP through the module's `forward_chat`, reading the response's `body_iterator` chunk by
    chunk, and through the response's own ASGI call for disconnects (the trial's technique).
  - `tests/test_ai_quota.py` — the pure parts: `admission_decision`, `reset_at`, and `ai_metering`'s stream reader and
    estimates; then `admit` / `settle` with the repo functions patched (which lock, which Policy, what is inserted,
    what is committed).
  - `tests/test_ai_usage_reads.py` — `/user/aiUsage` and `/admin/aiUsage/{pubkey}` through a fresh app, `verify_token`
    overridden with a chosen `JWTData`, `verify_admin_access` real against a patched whitelist, `usage_summary`'s repo
    reads patched.
  - `tests/test_scheduling_crud.py` (existing) — the Policy's two fields through the admin scheduling routes, in its
    stubbed-session style.
  - `tests/ai_gateway_support.py` — the fakes the three new files share (SoundAI, streams, the metering recorder, the
    store failures).
  - Settings are checked with `Settings(**overrides)` from the test env, so AC2's refusals are `ValidationError`s.
- **Integration (`I*`), a real PostgreSQL 16**, in `tests/integration/test_ai_usage_integration.py`, marked
  `integration`: the migration's columns and defaults, the ledger SQL (`used`'s sum, the window, the page order), the
  advisory lock serializing two admissions, and `admit` → `settle` end to end on a real session. Run here against a
  local cluster started for the story (`alembic upgrade head` first), since the gate command deselects integration.
- **Manual (`M*`)**, on staging after ops' steps.

## Coverage map

| Criterion | Handle | Test name |
|---|---|---|
| AC1 off: the real app has none of the four paths | U1 | `test_off_by_default_the_app_serves_no_ai_route` (`routes_of(app.api.app)` and `app.api.app.openapi()["paths"]` hold no `/ai/`, `/user/aiUsage` or `/admin/aiUsage`) |
| AC1 include does nothing off, mounts all four on | U1b | `test_include_mounts_nothing_when_off_and_all_routes_when_on` |
| AC1 no setting required off | U1c | `test_settings_load_without_gateway_values_when_off` |
| AC2 SoundAI key | U2 | `test_on_needs_a_soundai_key[missing, whitespace, not ASCII]` (message names `SOUNDAI_OBSERVER_KEY`, never the value) |
| AC2 https URL | U2b | `test_on_needs_an_https_base_url[http, no scheme, no host]` |
| AC2 caller keys | U2c | `test_on_needs_valid_caller_keys[empty, no colon, bad name, short key, key with space, same key twice]` (message names `AI_GATEWAY_CALLER_KEYS`, never a key) and `test_same_name_twice_is_allowed_for_rotation` |
| AC2 repr | U2d | `test_keys_are_not_in_the_settings_repr` |
| AC3 caller auth | U3 | `test_missing_or_wrong_caller_key_is_401[no header, Basic scheme, unknown key, an admin JWT]` (`WWW-Authenticate: Bearer`; upstream record empty; `admit` never called) |
| AC3 each configured key works, the caller's name is used | U3b | `test_each_caller_key_signs_in_as_its_name` (two entries; `admit` receives `observer` / `bench`) |
| AC4 models pass through | U4 | `test_models_passes_status_body_and_content_type_through` (a 200 and a 401 from upstream); `test_models_reads_no_quota` (`admit` not called); `test_unreachable_models_is_a_502`; `test_an_undecodable_models_answer_is_a_502` (a 2xx with a bad `Content-Encoding`: 502 `X-Reason: soundai-unreachable`); and SoundAI's `Retry-After` on a 503 passed through |
| AC5 rules | U5 | `test_invalid_chat_body_is_a_422_and_nothing_is_sent[…]` (not JSON; a list; repeated field; model not allowed; `user` missing / 63 chars / uppercase; `max_tokens` missing / 0 / 32001 / `"100"` / `1.5` / `true`; `messages` missing / empty / not a list; extra field; `stream: true` without `stream_options`; `stream: true` with `include_usage: false`), each a 422 naming the rule, upstream record empty, `admit` not called |
| AC5 accepted shapes | U5b | `test_accepted_bodies[max_tokens 1, max_tokens 32000, stream false without stream_options, stream true with include_usage]` |
| AC6 decision | U6 | `test_admission_decision[uncapped, under, at limit, over, grace inside window, grace after window, limit 0, limit 0 with an old under_limit row]` (pure) |
| AC6 reset time | U6b | `test_reset_at_one_row`, `test_reset_at_waits_for_enough_rows_to_leave`, `test_reset_at_is_none_when_nothing_will_reset[…]` and `test_retry_after_is_whole_seconds_at_least_one` |
| AC6 quota 429 | U6c | `test_over_the_limit_is_a_429_and_nothing_is_sent` (`admit` raises the quota refusal: 429, `X-Reason: ai-token-quota`, `Retry-After`, detail with limit, window, reset; upstream record empty; slot free after) |
| AC6 used = settled charged + in-flight reserved, inside the window | I1 | `test_used_counts_charged_settled_and_reserved_in_flight_inside_the_window` |
| AC6 Policy resolution | I2 | `test_a_reader_without_a_row_is_metered_on_the_default_policy` |
| AC7 reservation | U7 | `test_admit_locks_reads_decides_inserts_and_commits` (order of calls; `reserved_tokens = max_tokens + ceil(len(body)/4)`; committed before return) |
| AC7 durable before SoundAI | U7b | `test_the_reservation_is_made_before_soundai_is_called` (the fake upstream asserts `admit` already returned) |
| AC7 serialized per reader | I3 | `test_two_admissions_for_one_reader_are_serialized` (two sessions: the second blocks on the advisory lock until the first commits, then sees its reservation and is refused at the limit) |
| AC8 forwarded as sent | U8 | `test_valid_call_is_forwarded_byte_for_byte_with_the_soundai_key` |
| AC8 streamed through | U8b | `test_stream_is_passed_through_chunk_by_chunk_unchanged` |
| AC8 errors pass, unreachable 502 | U8c | `test_upstream_error_passes_through[400, 429, 500]` (with `Retry-After`, no `X-Reason`) and `test_unreachable_soundai_is_a_502[ConnectError, ReadTimeout, error body stalls]`; `test_an_undecodable_answer_is_a_502` (a non-2xx body with a bad `Content-Encoding`: 502 `X-Reason: soundai-unreachable`, settled `unreachable` at 0); `test_an_undecodable_2xx_body_is_a_502_and_settles_dropped` (a non-streamed 2xx with a bad `Content-Encoding`: it is read whole before anything is sent, so the caller gets a 502 `X-Reason: soundai-unreachable`; SoundAI answered and billed it, so the row is settled `dropped`, `estimated` true, at ⌈request/4⌉ with no answer text seen; slot freed) |
| AC9 settle: answered with usage | U9 | `test_settles_answered_with_reported_usage[non-streamed, streamed]` |
| AC9 settle: estimates | U9b | `test_non_streamed_answer_without_usage_settles_by_estimate`, `test_a_stream_cut_short_settles_by_estimate`, `test_a_dropped_stream_settles_by_estimate`, `test_a_caller_cancelled_mid_stream_is_still_settled` (caller left) (`estimated` true; charge = ⌈body/4⌉ + ⌈text seen/4⌉) and `test_a_2xx_body_that_is_not_a_json_object_passes_and_is_estimated[not JSON, a JSON list, a JSON string]` (a non-streamed 2xx whose body isn't a JSON object: passed to the caller as SoundAI sent it, status and bytes unchanged — the gateway doesn't judge an answer it can decode; settled `answered`, `estimated` true, the whole body counted as answer text: ⌈request/4⌉ + ⌈body/4⌉) |
| AC9 settle: failed | U9g | `test_an_undecodable_stream_settles_dropped`, `test_an_unexpected_error_mid_stream_settles_failed` (a 2xx stream whose body won't decode: its status and first chunks have already gone, so no 502 can be sent and the caller's stream just ends — AC8's 502 applies only before the first byte; the row is settled `dropped`, by estimate) and `test_an_unexpected_error_mid_stream_settles_failed` (an exception that isn't a transport error: `failed`, by estimate) |
| AC9 settle: zero | U9c | `test_settles_zero_when_soundai_refused_or_unreachable` |
| AC9 stream reader | U9d | `test_stream_reader_frames_split_across_chunks`, `test_stream_reader_crlf_lines`, `test_stream_reader_counts_reasoning_fields`, `test_stream_reader_without_done_is_not_done`, `test_stream_reader_ignores_lines_that_are_not_json_frames` |
| AC9 settle failure | U9e | `test_a_settle_that_fails_is_logged_and_the_answer_still_ends[non-streamed, streamed] × [ConnectionRefusedError at connect, OSError, HTTPException 500 from execute_db_statement, sqlalchemy TimeoutError (pool), OperationalError]` — the real `settle`, `db_session` raising the connect errors on entry and its session raising the rest: the answer ends whole (a 200, the stream's every chunk), the failure is logged, the slot is freed; and `test_settle_never_raises[same five]` in `tests/test_ai_quota.py` (nothing propagates; the row is left `in_flight`, counted at its reservation) |
| AC9 settle writes once | U9f | `test_settle_is_called_once_per_call[every ending]` |
| AC9 settle on a real row | I4 | `test_admit_then_settle_round_trip` (row goes `in_flight` → `answered`, `charged_tokens`, `ended_at`) |
| AC10 slots | U10 | `test_calls_past_the_slot_limit_get_429_busy` (limit 1 and 2; `X-Reason: ai-gateway-busy`, `Retry-After: 30`; `admit` not called) and `test_slot_is_freed_on_every_ending[answered, refused upstream, unreachable, dropped, caller left, quota refused]` and `test_a_slot_held_past_the_reclaim_is_taken_as_leaked`; the deadline: `test_the_reclaim_is_past_the_deadline`, `test_a_stream_past_the_deadline_ends_and_settles_dropped`, `test_a_body_past_the_deadline_is_a_502_settled_dropped`, `test_no_answer_by_the_deadline_is_unreachable` |
| AC11 Policy columns via the admin | U11 | `test_scheduling_item_shows_ai_fields`; `test_create_takes_ai_fields[limit 0, limit null, negative refused, window 0 refused]`; `test_patch_null_uncaps_and_omitted_keeps`; `test_patch_null_window_is_a_422` |
| AC11 migration | I5 | `test_migration_adds_columns_with_existing_policies_uncapped` (`ai_token_limit` null, `ai_token_window_seconds` 2592000 on rows that existed) |
| AC12 user read | U12 | `test_user_ai_usage_answers_own_summary[uncapped, under, over]` (envelope; `resets_at` null unless over); `test_user_ai_usage_needs_sign_in`; `test_usage_reads_answer_503_when_the_ledger_is_down[user, admin]` (the service raising `AiUsageUnavailable`: 503, `X-Reason: ai-usage-unavailable`) and U12c |
| AC12/AC13 the stack's real failures on the reads | U12c | `test_usage_summary_maps_store_errors[ConnectionRefusedError at connect, OSError, HTTPException 500 from execute_db_statement, sqlalchemy TimeoutError (pool), OperationalError]` — the real `usage_summary` and `admin_usage_view`, with the repo reads patched to raise what the stack raises when PostgreSQL is down |
| AC6 the stack's real failures at admission | U7c | `test_admit_maps_store_errors_to_unavailable[ConnectionRefusedError at connect, OSError, HTTPException 500 from execute_db_statement, sqlalchemy TimeoutError (pool), OperationalError]` — the real `admit`, with `db_session`'s session or the repo functions patched to raise them: `AiUsageUnavailable`, nothing inserted. And `test_admission_unavailable_is_a_503_and_nothing_is_sent` (route: 503 `X-Reason: ai-usage-unavailable`, upstream record empty, slot freed) |
| AC6 no Policy resolves | U7d | `test_no_policy_refuses_at_admission`, `test_no_policy_refuses_the_call` (admit), `test_no_policy_refuses_the_reads[user read, admin read]` (`get_scheduling_for_pubkey_on_db` returning None: 503 `ai-usage-unavailable`, nothing sent, nothing inserted) |
| AC6 database unreachable for real | I7 | `test_admit_against_an_unreachable_database_is_unavailable` (an engine pointed at a closed port: `AiUsageUnavailable`, not a 500) |
| S1 handle | S1 | `test_caller_headers_are_not_forwarded_and_soundai_key_is_not_returned` (below) |
| AC12 route order | U12b | `test_user_ai_usage_is_not_answered_as_a_profile` (on the real router order: `/user/aiUsage` resolves to the usage handler, not `/user/{pubkey}`) |
| AC13 admin read | U13 | `test_admin_ai_usage_answers_summary_and_newest_first_calls`; `test_admin_ai_usage_refuses_non_admin`; `test_admin_ai_usage_rejects_a_bad_pubkey` |
| AC13 page order | I6 | `test_usage_page_is_newest_first` |
| AC14 logs | U14 | `test_logs_carry_outcome_but_no_key_text_or_user` (one answered, one refused: a line with caller, model, status, duration, charged tokens; no line contains either key, a message's text, or the `user` pubkey) |
| AC15 trial gone | U15 | `test_the_trial_route_and_settings_are_gone` (`app.routers.soundai_trial` not importable; no `/admin/soundaiTrial` path; `Settings` has no `soundai_trial_enabled`) |
| all | M1 | Staging, after ops: `GET /ai/v1/models` with the bench key lists `brainstorm-observer`; one streamed call answers and leaves an `answered` row with reported usage; a Policy set to a 1-token limit refuses the next call with `X-Reason: ai-token-quota`; `GET /user/aiUsage` with that reader's JWT shows it. Run the bench outside printing hours: at the default of one slot per process, a bench call makes a print in that window a 429 `ai-gateway-busy`, which the Observer reads as `FALLBACK_UNAVAILABLE` and waits 15 minutes on. |

## Edge cases and regression sentinels

- **S1 — no header crosses.** `test_caller_headers_are_not_forwarded_and_soundai_key_is_not_returned`: the call
  carries the caller key, a `Cookie`, an `X-Forwarded-For`; upstream sees only its own `Authorization`,
  `Content-Type`, `Accept-Encoding`; SoundAI answers with a header echoing its key and the caller doesn't get it.
- **S2 — a key that is a prefix, or has a trailing space, is refused.** `test_near_miss_caller_keys_are_refused`.
- **S3 — usage arrives, then the stream drops.** `test_reported_usage_is_kept_when_the_stream_drops_after_it`:
  status `dropped`, `estimated` false, charge = the reported sum (SoundAI billed it).
- **S4 — a grace admission never opens a grace window.** `test_grace_does_not_chain`: with only `grace` rows inside
  the window and the reader over the limit, the decision is a refusal.
- **S5 — a refusal takes nothing.** `test_refusals_take_no_slot_and_write_no_row[401, 422, busy, quota]`: after each,
  a valid call is admitted and the recorder holds only that call.
- **S6 — the quota refusal happens with the slot already taken; it must be given back.** Covered by U10's
  "quota refused" ending, kept as a named sentinel since the order (slot, then quota) is the ADR's.
- **S7 — a Policy re-limited mid-call.** `test_relimit_applies_to_the_next_admission_only`: the in-flight call ends
  and settles normally; the next `admit` reads the new limit.
- **S8 — a non-object `usage` (or negative / non-integer numbers).** `test_malformed_usage_is_treated_as_missing`.
- **S9 — a limit of 0 has no reset.** `test_limit_zero_refuses_without_retry_after` (429, no `Retry-After`,
  `resets_at` null in the reads).

## External dependencies and their error paths

- **SoundAI** unreachable, timing out before headers, stalling in an error body, dropping mid-stream: U8c, U9b,
  U10.
- **PostgreSQL down at admission**: U7c and I7, with the exceptions the stack really raises (asyncpg's connect errors
  arrive unwrapped as `ConnectionRefusedError`/`OSError`; the Policy read's `execute_db_statement` turns a
  `SQLAlchemyError` into `HTTPException(500)`; a pool timeout is SQLAlchemy's `TimeoutError`). Metering never fails
  open.
- **PostgreSQL down at settlement**: U9e, with the same real exceptions as U7c (logged; the answer still ends; the
  row stays `in_flight`).
- **PostgreSQL down on the reads** (`/user/aiUsage`, `/admin/aiUsage/{pubkey}`): U12 (the route's 503) and U12c
  (the same real exceptions as U7c).
- **SoundAI's answer won't decode**: `test_an_undecodable_answer_is_a_502` (non-2xx),
  `test_an_undecodable_2xx_body_is_a_502_and_settles_dropped` (2xx non-streamed), U9g (2xx stream: the stream ends)
  and `test_an_undecodable_models_answer_is_a_502` (the model list).
- **SoundAI's 2xx body decodes but isn't a JSON object** (non-streamed): U9b's
  `test_a_2xx_body_that_is_not_a_json_object_passes_and_is_estimated` (passed through, charged by estimate).
- **Malformed input**: U5, S8.

## Not covered, and why

- **The Observer pointed at the gateway** (its retries on our 429/503): another repo's behavior, read from its code
  for the ADR; checked by hand in M1 once ops switch `FALLBACK_URL`.
- **Several replicas sharing the quota under load**: I3 shows the lock across two sessions; a multi-pod soak is
  ops'.
- **GetSoundAI's real `usage` frame**: its shape is OpenAI's, as the Observer reads it; M1 checks it once.

## Mutation record

Not red-first in git (one commit), so the kills stand in for it. Each line was broken alone in a scratch copy and
the named suite run; every one failed a test.

- Implementer, fast suite: a prefix caller key; grace at a limit of 0; the reservation not committed; the slot kept
  on a quota refusal; a second settle overwriting; malformed `usage` trusted; a cut-short stream not marked;
  `OSError` not mapped to 503 (8 of 8).
- Gate B reviewer: six more (m1–m6); m6, the settle unshielded, survived until
  `test_a_caller_cancelled_mid_stream_is_still_settled` was added; it now fails it.
- "Settled once" (m2) and "in flight counts its reservation" (m4) failed only the integration file at first; the
  fast suite now holds them too (`test_settle_only_touches_a_row_in_flight`,
  `test_a_row_in_flight_counts_its_reservation`). Run `tests/integration/test_ai_usage_integration.py` against
  PostgreSQL before merging anyway: `poe check_all` deselects it.
