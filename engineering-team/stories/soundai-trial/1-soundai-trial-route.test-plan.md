# Test Plan: Story 1 — A switched-off trial route to SoundAI's model

**Story:** `engineering-team/stories/soundai-trial/1-soundai-trial-route.md`
**Date:** 2026-12-08

## Approach

All fast-suite, in one new file, `tests/test_soundai_trial.py`; no backend and no network.

- **SoundAI is faked** with `httpx.MockTransport`: the module's client getter is patched to return an
  `httpx.AsyncClient(transport=MockTransport(handler))`. The handler records every request it receives (URL, headers,
  body), so "nothing was sent upstream" is an assertion on an empty record.
- **The routes are mounted on a fresh app** by `include_soundai_trial_router` with `settings.soundai_trial_enabled`
  patched on: a `FastAPI()` plus an `APIRouter()`, so the real `app.api` is untouched. `verify_token` is overridden
  to put a chosen pubkey's `JWTData` on `request.state` (as NIP-98 and the JWT path do); `verify_admin_access` runs
  for real against a patched whitelist and `admin_enabled`. One test keeps the real `verify_token` (no header) with
  `get_db` overridden, to show the refusal happens before anything else.
- **Streaming is tested below HTTP:** httpx's `ASGITransport` and Starlette's `TestClient` may join chunks, so the
  pass-through test calls the module's `forward_chat(body, model)` directly and reads the returned
  `StreamingResponse.body_iterator` one chunk at a time, against an upstream stream that records how far it has
  been read.
- **Logs** are captured by patching the module's `logger` with a recorder (the pattern of
  `tests/test_mcp_hardening.py`).
- **Settings** are validated with `Settings(**overrides)` built from the test env, so AC2's refusals are
  `ValidationError`s raised by the validator.

## Coverage map

`U*` = fast tests. `S*` = regression sentinels (edge cases). `M1` = the live check on staging, by hand.

| Criterion | Handle | Test name |
|---|---|---|
| AC1 off: real app has no trial path | U1 | `test_off_by_default_the_app_serves_no_trial_route` (`routes_of(app.api.app)` has no path under `/admin/soundaiTrial`, nor has `app.api.app.openapi()["paths"]`; GET on it is 404) |
| AC1 off: include does nothing (and on, mounts both) | U1b | `test_include_mounts_nothing_when_off_and_both_routes_when_on` |
| AC1 off: no setting required | U1c | `test_settings_load_without_soundai_values_when_off` |
| AC2 on without key, or whitespace key | U2 | `test_on_needs_a_key[missing, whitespace, not ASCII]` (message names `SOUNDAI_OBSERVER_KEY`, not the value) |
| AC2 on with a non-https URL | U2b | `test_on_needs_an_https_base_url[http, no scheme, no host]` |
| AC2 key not in repr | U2c | `test_key_is_not_in_the_settings_repr` |
| AC3 no or bad token | U3 | `test_no_or_bad_token_is_refused_before_anything_is_sent[no header, Bearer garbage]` (real `verify_token`: 401; upstream record empty) |
| AC3 non-admin | U3b | `test_signed_in_non_admin_gets_403` (both routes; upstream record empty) |
| AC3 admin routes off | U3c | `test_admin_disabled_gets_403_even_for_a_whitelisted_admin` (upstream record empty) |
| AC4 models pass through | U4 | `test_models_passes_status_body_and_content_type_through` (200 body; and a 401 from upstream returned as 401 with its body); upstream saw `GET <base>/models` with the key |
| AC5 each rule | U5 | `test_invalid_chat_body_is_a_422_and_nothing_is_sent[…]` (not JSON; a JSON list; model not allowed; `user` missing, 63 chars, non-hex; `max_tokens` missing, 0, 32001, `"100"`, `1.5`; `messages` missing, empty, not a list; an extra field `reasoning_effort`; a repeated field), each 422 with a detail naming the rule and an empty upstream record |
| AC5 boundaries accepted | U5b | `test_max_tokens_boundaries_accepted[1, 32000]` and `test_models_setting_is_comma_separated` (`"a, b"` allows both) |
| AC6 forwarded byte for byte, with the server's key only | U6 | `test_valid_call_is_forwarded_as_sent_with_the_servers_key` (upstream body bytes equal the sent bytes, including key order and spacing; `Authorization` is `Bearer <key>`; `Content-Type` JSON) |
| AC6 non-streamed answer | U6b | `test_non_streamed_answer_passes_through` (status, body, `Content-Type`) |
| AC6 streamed, not buffered | U6c | `test_stream_is_passed_through_chunk_by_chunk` (`forward_chat`: the first chunk is yielded while the upstream has been asked for only one chunk; the chunks arrive in order and unchanged; `Content-Type: text/event-stream`) |
| AC7 upstream error passes through | U7 | `test_upstream_error_passes_through[400, 403, 429, 500]` (status, body, `Content-Type`) and `test_soundais_retry_after_passes_through` |
| AC7 unreachable → 502 | U7b | `test_unreachable_soundai_is_a_502[ConnectError, ConnectTimeout, ReadTimeout before headers, error body stalls]` (the last: a `ReadError` while a non-2xx body is read) and `test_unreachable_models_is_a_502` (`X-Reason: soundai-unreachable`; body carries no exception text); `test_an_undecodable_answer_is_a_502` and `test_an_undecodable_stream_is_logged_as_dropped` |
| AC8 busy → 429 | U8 | `test_second_call_while_one_runs_gets_429` (slot taken; 429, `Retry-After: 30`, upstream record holds only the first call) |
| AC8 held, then freed on every ending | U8b | `test_slot_is_freed_when_the_call_ends[streamed to the end, non-streamed, upstream error, unreachable, upstream drops mid-stream]` (the slot is held while the call runs, seen from the upstream, and free once it ends) and `test_slot_is_freed_when_the_caller_disconnects[2.3, 2.4 × mid-stream, before the first chunk]` (driven through the response's own ASGI call with a real `http.disconnect`, or a send raising `OSError`: the slot is held while chunks are sent, then free, SoundAI's stream closed before any GC, and the outcome logged as the caller leaving) and `test_an_unexpected_error_mid_stream_is_logged_as_failed` |
| AC8 leaked slot reused | U8c | `test_slot_older_than_15_minutes_is_taken_as_leaked` (monotonic clock patched: 899 s → 429, 901 s → accepted) |
| AC8 models not limited | U8d | `test_models_is_not_limited_by_the_slot` |
| AC9 log hygiene | U9 | `test_logs_carry_outcome_but_no_key_text_or_user` (one success and one upstream error: a line with model, status and duration; no line contains the key, a message's text or the `user` value) |
| all | M1 | On staging, after ops' step: `GET /admin/soundaiTrial/v1/models` with an admin JWT lists `brainstorm-observer`; the bench prints its paper through `POST …/chat/completions`. |

## Edge cases and regression sentinels

- **S1 — the caller's token never reaches SoundAI.** `test_callers_authorization_and_headers_are_not_forwarded`:
  the call carries `Authorization: Bearer <admin-jwt>`, a `Cookie` and an `X-Forwarded-For`; the upstream request
  has exactly the server key's `Authorization`, and none of the three values.
- **S2 — `max_tokens: true` is refused** (a bool is an int in Python): in U5's parameters.
- **S3 — uppercase hex `user` is refused**: in U5's parameters.
- **S4 — a refused call never takes the slot.** `test_refused_calls_do_not_take_the_slot`: with a 422 and a 403 first,
  a valid call is then accepted (and while a valid call holds the slot, a malformed one is still answered 422, not
  429: the check runs before the slot).
- **S5 — not derivable from any AC: the route answers raw shapes, never the `{code, data, message}` envelope.**
  `test_answers_are_not_wrapped_in_the_success_envelope`: the upstream's JSON comes back as the top-level body.
- **S6 — not derivable from any AC: the trial prefix doesn't shadow or get shadowed by `/admin`.**
  `test_trial_prefix_and_admin_router_both_answer`: with the flag on,
  `include_soundai_trial_router` is called on a router that then includes `admin_router` at `/admin`, as
  `app/routers/router.py` does; `GET /admin/soundaiTrial/v1/models` reaches the trial route, and every route of
  `routes_of(admin_router)` is still present. Its limit: `admin_router`'s sub-routers all have fixed prefixes, so this
  catches a wrong prefix or a dropped route, not a shadowing that can't happen today.

- **S7 — added in implementation, from a bug its tests caught: a gzipped answer reaches the caller decoded.**
  `test_a_gzipped_answer_reaches_the_caller_decoded`: httpx asks SoundAI for gzip, and the route passes only
  `Content-Type` on, so it must stream decoded bytes (`aiter_bytes`), never the raw compressed ones.

## Red first

The settings half was written before this plan; it was set aside and the tests written against the code as it was
before the story. Two runs are recorded, because the first one alone does not reach the route assertions (J2's
re-check found that, and an earlier wording of this section overstated it):

1. **Pre-story tree, test file added** (`git archive HEAD` + the test file;
   `/tmp/claude-0/s/929944404090/scratchpad/impl/red-run.log`): 7 failed, 1 passed, 52 errors. U2, U2b and U2c
   fail by assertion (`DID NOT RAISE ValidationError`; no `soundai_observer_key`). U1c fails with an
   `AttributeError` (the field does not exist yet), so it is not "true before the story" in this tree. The 52 route
   handles all error at the same fixture line, setting a settings field that does not exist: this run shows only
   that they are not green, not that their assertions bite.
2. **Pre-story tree plus a names-only stub**
   (`/tmp/claude-0/s/929944404090/scratchpad/red-stub/`, log `…/scratchpad/red-stub-run.log`): the four settings
   fields with no validator and no `repr=False`, and an `app.routers.soundai_trial` package holding every name the
   tests touch: an include with no flag check and no auth, a `Slot` that always grants, a `get_client` that raises,
   routes and `forward_chat` that answer an empty 501. Result: **59 failed, 2 passed, 0 errors**, every failure an
   assertion on behaviour (`501 == 200/401/403/422/502/429`, the slot not held, routes mounted while off, no
   `body_iterator`, no `Content-Type`). The two that pass are the sentinels U1 (the real app serves no trial path)
   and U1c (settings load with the trial off), true by design once the fields exist; each has a twin that is red
   here (U1b, U2).

The first stub run also had U8b passing against the always-granting slot, since "the slot can be taken afterwards"
holds for a slot that never locks. U8b now also asserts that the slot is held while the call runs (from inside the
upstream, and after the first streamed chunk), and is red against the stub.

Mutation checks on the implementation (`/tmp/claude-0/s/929944404090/scratchpad/mutation.log`): with the
validator's key check removed, U2 goes red; with `repr=False` removed, U2c goes red; with the stream's `finally` no
longer freeing the slot, U8b (four cases), S4, U5b's models case and U9 go red; with the log line no
longer naming the model, U9 goes red (it checks that one line carries the model, the status and the duration). Each
was restored, and the suite is 61 passed.

### At review

The review found that a caller leaving mid-stream could leave the slot held (Starlette never closes a response's
body iterator; the earlier early-close test called `aclose()` itself, which Starlette never does). That test was
replaced by the ASGI-driven disconnect test, and handles were added for the review's notes 1, 2, 4 and 5. All eight
new cases were run against the code before the fix and failed (`/tmp/claude-0/s/929944404090/scratchpad/review-fix-red.log`:
8 failed, 60 passed); the two disconnect cases fail on "the slot is still held after the caller left". After the
fix: 68 passed, and the reviewer's full-stack probes (request logger, CORS, GZip) free the slot and close upstream
at once in every run.

### At the audit

A bug-and-performance audit after review found that a caller already gone when SoundAI's headers arrive (a client
that timed out on a long prompt) still leaked the slot: `relay()` never started, and closing a generator that never
started doesn't run its `finally`. The cleanup is now an idempotent `end()` that `_Relayed` also calls. Added before
the fix and red against it (`/tmp/claude-0/s/929944404090/scratchpad/audit/red.log`: 4 failed, 68 passed): the
disconnect test's "before the first chunk" cases (ASGI 2.3 and 2.4; the 2.3 one first passed only because the test's
send never yielded, now it does, as a real server's does), the slot checked as held while chunks are sent, a body
nested past the recursion limit (422, not 500), and an unexpected mid-stream error logged as "failed", not as the
caller leaving. After the fix: 72 passed. The body is also parsed once per call now (`checked`), not twice.

### At the second audit

Six minor findings, fixed. Red first (`/tmp/claude-0/s/929944404090/scratchpad/audit/red2.log`: 3 failed, 70
passed), then green (73 passed):

- **S8 — the request's database session is closed before SoundAI is called.**
  `test_db_session_is_closed_before_soundai_is_called`: the upstream sees the session already closed. (Checked
  separately that `get_db`'s commit after `close()` takes no connection.)
- U6 also asserts `Accept-Encoding: identity` on the forwarded call; U8 asserts `X-Reason: soundai-trial-busy` on the
  route's own 429.
- Not behaviour, so no new handle: the unused `refusal()` removed, the duplicate-field check made cheaper (one
  `dict` and a size compare per object), and the package's CLAUDE.md says why the `SOUNDAI_*` variables are not in
  `docker-compose.yml`.

## Error paths per external dependency

| Dependency | Path | Handle |
|---|---|---|
| SoundAI (HTTP) | connect fails / times out; no headers in time; non-2xx; stalls or drops while a non-2xx body is read; drops mid-stream; a body that won't decode | U7b, U7, U8b |
| The caller | leaves mid-stream (ASGI 2.3 and 2.4); the leak backstop | U8b, U8c |
| Postgres (via `verify_token`'s session version) | not exercised: the dependency is the existing one, unchanged, and is overridden here; its own failures are covered where it is tested | not covered, by design |
| Redis | not used by this route (the slot is in-process) | n/a |

## Not covered, and why

- **The real SoundAI**: never called from a test (the rule the tapestry harness and the Observer repo share). M1
  covers it on staging.
- **More than one replica**: the slot is per process; staging runs one. Documented in the Design note.
- **The bytes reaching a real client unbuffered through the GZip middleware**: relies on Starlette 1.10 excluding
  `text/event-stream` (checked in its source); U6c covers the route itself, M1 the deployed path.
