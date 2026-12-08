# Review: Story 1 — A switched-off trial route to SoundAI's model, for staging

**Reviewer:** Claude (acting as Reviewer, independent of the authoring session)
**Date:** 2026-12-08
**Diff:** `git diff ffefe0e~1 521ebed` (branch `claude/intelligent-clarke-vjui80`; base `0660e82`)
**Story:** `engineering-team/stories/soundai-trial/1-soundai-trial-route.md` (Design note; Gate A 2026-12-08)
**Test plan:** `engineering-team/stories/soundai-trial/1-soundai-trial-route.test-plan.md`
**Profile:** Light (trial), Gate B at full rigor. The story is security-adjacent: an admin-only proxy that holds a
third-party API key and forwards readers' pubkeys and prompt text to a third party. So the prose is full depth.

Branch commits audited: `ffefe0e` adds the story, plan, implementation and tests in one commit. `521ebed` changes only
the test file and the plan: U8b now asserts that the slot is held during the call, U9 asserts one line carries model,
status and duration, and the red-first record is added. `git diff ffefe0e 521ebed -- app/` is empty. Because the
tests and the code landed together, the red-first claim can't be read from git. I spot-checked the logs the plan
cites instead: `red-stub-run.log` ends "59 failed, 2 passed", `red.log` ends "7 failed, 1 passed, 52 errors", and
`mutation.log` holds the four mutation runs. All three are in the session scratchpad (see Harness friction 1).

## Quality gates (run by reviewer, not trusted)

The gate is the deviation approved at Gate A: `poe check_all` with the integration tests deselected. Integration
tests need live Postgres, Neo4j and Redis, and none run here. The story adds no integration test. I ran the gate in
the poetry env (`/root/.cache/pypoetry/virtualenvs/brainstorm-api-b36fkgHc-py3.12`; Python 3.12.3, FastAPI 0.165.0,
Starlette 1.10.0, httpx 0.28.1, pydantic 2.13.5, pydantic-settings 2.16.3, uvicorn 0.44.0) in one foreground run,
with the exit code captured by brace-redirect and nothing piped through `tail`.

| Stage | Command | Result |
| --- | --- | --- |
| Whole gate | `{ PYTEST_ADDOPTS='-m "not integration"' poetry run poe check_all; } > …/scratchpad/check_all.log 2>&1; echo $?` | **exit 0** |
| black | (in `check_all`) | 246 files would be left unchanged |
| isort, flake8 | (in `check_all`) | clean |
| mypy | (in `check_all`) | "Success: no issues found in 246 source files", plus the existing `annotation-unchecked` notes in `nostr_event_transferer.py` |
| Fast suite | (in `check_all`) | **2992 passed, 281 deselected, 11 warnings in 32.39s**. That is the Gate-A baseline (2931) plus this story's 61. No skip or xfail marker. The 11 warnings are all in untouched suites: JWT key length, alembic `path_separator`, and un-awaited `AsyncMock`s in `test_auth_challenge.py` and `test_billing_repo.py`. |
| The story's tests alone | `pytest -q -p no:cacheprovider tests/test_soundai_trial.py` | 61 passed in 1.04s |

`git status` was clean after the run.

## Diff walk (file by file)

- **`app/core/config.py`** (+25). Four fields: `soundai_trial_enabled` (False), `soundai_base_url` (the real host as
  default), `soundai_observer_key` (`repr=False`) and `soundai_trial_models` (277–286). `_soundai_trial_needs_a_key_and_https`
  (288–297) returns at once when the flag is off. When it is on, it refuses a blank or whitespace key and a URL not
  starting with `https://`. The class already sets `hide_input_in_errors=True` (13), so a refusal never quotes the
  input (which holds the key and every other secret).
- **`app/routers/soundai_trial/__init__.py`** (new). `include_soundai_trial_router` mounts nothing when off. When on,
  it lazily imports the router and mounts it at `/admin/soundaiTrial` with `verify_token` and
  `verify_admin_access`. With the flag off, nothing but this module (fastapi and settings) is imported.
- **`client.py`** (new). One lazy `httpx.AsyncClient`. `Timeout(600, connect=10)` also sets write and pool to 600 s.
  The client uses the default `follow_redirects=False`, so the key is never carried to a redirect target. `url()` and
  `auth_headers()` build every outgoing request from settings, never from the caller.
- **`router.py`** (new, 225 lines).
  - `refusal` (83–112) applies AC5's rules in order, and its reasons name rules, not values.
  - `Slot` (50–76) takes and frees synchronously, with no `await` between check and set, so it is atomic on the
    event loop.
  - `models` (141–148) and `chat_completions` (155–160) are the two routes.
  - `forward_chat` (163–225): slot, then build, then `send(stream=True)`. A non-2xx answer is read whole and
    returned. A 2xx answer is a `StreamingResponse` over `relay()`, which frees the slot, logs and closes upstream in
    `finally`.
- **`app/routers/router.py`** (+6). The call comes after `include_billing_routers`, before `admin_router`.
- **Docs.** `app/routers/CLAUDE.md` has one row, and `soundai_trial/CLAUDE.md` has the routes, behaviour and removal
  list. `env.example` has four commented lines, marked SECRET and staging-only. `_intake.md` has the entry.

The diff stays inside the Design note's blast radius, file for file. Nothing outside the package imports it except
`router.py` (grep). `app/api.py` is untouched, as declared.

## Spec adherence: AC verdict table

Each verdict comes from reading the tests and the code, plus my probes where named.

| Criterion | Tests | Code | Verdict |
| --- | --- | --- | --- |
| **AC1** off by default: 404, absent from OpenAPI, no setting required | U1 (real `app.api.app`: no route, no OpenAPI path, GET 404), U1b, U1c | `__init__.py` 16–17; config.py 291–292 | **Met.** The gate run itself is the proof that settings load with the flag off: every suite imports `app.api` with no `SOUNDAI_*` set. |
| **AC2** on needs a key and https; error names the variable, never the key; key not in repr | U2 (missing, whitespace), U2b (http, no scheme; asserts `KEY not in` the error), U2c | config.py 288–297, 284; `hide_input_in_errors` 13 | **Met.** Probe P5: not in `repr` or `str`; the https refusal doesn't carry the key. It *is* in `model_dump()`, but nothing in `app/` dumps settings (grep). An `https://` URL with no host passes (Note 5). |
| **AC3** admins only; nothing sent for a refused call | U3 (real `verify_token`, 401), U3b (403), U3c (`ADMIN_ENABLED` off, 403); each asserts an empty upstream record | `__init__.py` 23–28; `admin/router.py` 23–44 | **Met.** Probe P3: with the flag on in the real app, no token gives 401 "Missing authentication token". |
| **AC4** model list passes through with the server's key | U4 (200 and a 401 passed through; upstream saw `GET <base>/models`, `Bearer <key>`) | router.py 141–148 | **Met.** |
| **AC5** SoundAI's rules checked here first; 422 naming the rule, nothing sent | U5 (18 bodies, including S2 `max_tokens: true` and S3 uppercase hex), U5b, S4 | `refusal` 83–112 | **Met as written.** One premise gap: a body with duplicate keys is checked on the last value but forwarded with both (Note 1). |
| **AC6** forwarded byte for byte with only the server's key; streamed, not buffered | U6 (bytes equal, odd spacing kept), S1 (caller's `Authorization`, `Cookie`, `X-Forwarded-For` absent), U6b, U6c (`forward_chat` directly), S7 (gzip decoded) | 171–180, 203–225 | **Met.** U6c tests below HTTP. My probe P1 closes the plan's "not covered" item: through the real `app.api` stack (`log_requests`, CORS, GZip) with `Accept-Encoding: gzip`, the first SSE frame reached ASGI `send` before upstream released chunk 2. It arrived with no `Content-Encoding` and `Content-Type: text/event-stream`. |
| **AC7** upstream errors pass through; unreachable → 502 `X-Reason`, no exception detail | U7 (400/403/429/500), U7b (Connect, ConnectTimeout, ReadTimeout, a non-2xx body that drops; asserts "secret detail" absent), U7b models | 183–186, 190–201, 146–147 | **Met** for transport failures. A non-transport httpx error (`DecodingError`) is an unhandled 500 with no outcome line (Note 2). |
| **AC8** one call at a time; 429 + `Retry-After: 30`; slot freed on every ending including "the caller gone"; 15-min leak reclaim; models not limited | U8, U8b (5 endings + caller closes early), U8c, U8d, S4 | `Slot` 50–76; 166–171; `relay` 203–219 | **Partly met.** "The caller gone" is met only through the 15-minute reclaim in about half of real mid-stream disconnects. U8b's early-close case calls `body.aclose()`, which Starlette never does (Should-fix 1). Every other ending is met. |
| **AC9** each call logs outcome, model, status, duration; never key, text or `user` | U9 (success and upstream error; no secret in any line) | `_log` 133–137 | **Met** for every path except the non-transport error, which logs nothing or mislabels (Note 2). Probe P4: `model` in the line is always a validated allow-list value, so it can't carry injected text. The request logger and uvicorn's access log write only the path. |

No criterion was dropped silently. Edge cases S1–S7 each have a test.

## Evidence table

| Claim | Evidence | Result |
| --- | --- | --- |
| Gate green under the approved deviation | `check_all.log`, exit 0 | 2992 passed, 281 deselected |
| No test weakened after implementation | `git diff ffefe0e 521ebed -- app/` empty; 521ebed only tightens U8b/U9 | Holds |
| Tests were red first | Plan's cited logs: red-stub 59 failed / 2 passed; pre-story 7 failed / 52 errors; mutation log | Consistent. Not reproducible from git (Harness friction 1). |
| Flag off: same routes as before | U1; J3's `judge-j3-routes-head.txt` vs `-parent.txt` in the scratchpad | Holds |
| Flag on: real app mounts both, auth runs, key not in OpenAPI | Probe P3 (`p_openapi.py`, env flag on, real `app.api`) | 2 paths, `security: auth_token`; key and SoundAI host absent from `openapi.json`; no token gives 401 |
| Neighbouring paths | P3: `/admin/soundaiTrial`, `/…/`, lowercase `soundaitrial` | 404, 404, 404; `admin_router` has no root-level path-param route and all sub-prefixes are fixed (grep `admin/router.py` 49–111) |
| GZip leaves SSE alone | `starlette/middleware/gzip.py:26` (`text/event-stream` in `DEFAULT_EXCLUDED_CONTENT_TYPES`); P1 | Confirmed in source and end to end |
| Streams unbuffered through `log_requests` (BaseHTTPMiddleware) | P1, a gated upstream through the real stack | First frame sent while upstream had yielded 1 of 3 |
| Mid-stream caller disconnect frees the slot | P1-A (gated) and P2 (`p_fastdisc2.py`: continuous stream, disconnect at 5–50 ms, 5 runs × 4 delays, spec_version 2.3 as uvicorn 0.44 sends) | Gated: freed. **Continuous: 10 of 20 runs left the slot held and the upstream unclosed** 2 s later (until the cyclic GC or the 15-min reclaim) |
| A small fix closes it | P2 with `StreamingResponse` patched to `aclose()` its iterator in a shielded `finally` (`p_fix.py`) | 16 of 16 freed and closed |
| Secrets in errors | U2b; P5; `hide_input_in_errors=True` | No key in any refusal |
| Secrets in logs | U9; reading `_log`, `log_requests`, `redact_path`; httpx's own INFO logger has no handler attached and logs only URL and status anyway | None |
| No new dependency | `pyproject.toml:30` already lists `httpx ^0.28.1`; `poetry.lock` untouched | Holds |
| One replica / one worker | `start.sh` runs one uvicorn process; replica count is in brainstorm-k8s, which isn't attached here | Process side confirmed; the replica side is unverified |

Probe labels: P1 = `p_stack.py` / `p_stack_nogc.py` (cases C, A, B, B2), P2 = `p_fastdisc2.py` and `p_fix.py`,
P3 = `p_openapi.py`, P4 and P5 = `p_misc.py` (validation, error paths, logs; settings), P6 = `p_build.py`.
Probe scripts: `/tmp/claude-0/s/929944404090/scratchpad/probes/` (`p_stack.py`, `p_stack_nogc.py`,
`p_fastdisc2.py` with its output in `fastdisc_baseline.txt`, `p_fix.py`, `p_misc.py`, `p_build.py`, `p_openapi.py`).
None makes a network call: SoundAI is `httpx.MockTransport` throughout, and the base URL is `soundai.invalid`.

## Gate A classification: ratified

**Design note is right.** I judged each trigger myself:

| Trigger | Present? | Reasoning |
| --- | --- | --- |
| A wire format or event shape | No | No Nostr event and no shape of ours. Bodies are OpenAI's, passed through. |
| An auth/trust default | No | The existing admin pair, applied exactly as `admin_router` applies it. No new credential type: the "shared trial token" alternative, which would have tripped this, was rejected. Holding a third-party key is new for an admin route, but it changes no default. |
| A schema or migration | No | No model or Alembic change. |
| A new dependency | No | httpx is a direct dependency already (`pyproject.toml:30`). |
| A cross-repo contract | No | No caller in any repo. Brainstorm-UI is untouched. |
| Request routing or middleware ordering | No | No middleware change. The prefix is new, but order-independent: P3 and the grep above show nothing in `admin_router` can match `/admin/soundaiTrial/…`, and with the flag off the route table is unchanged. |
| Response headers or content-type | No, read closely | This is the **first `StreamingResponse` / `text/event-stream` route in the server** (grep finds none other). The trigger exists to protect existing responses and their clients, and none changes. I checked the middleware interaction it implies (GZip, BaseHTTPMiddleware, CORS's exposed headers) end to end (P1). |
| A value in more than one repo | No, read closely | `SOUNDAI_*` names will appear in brainstorm-k8s as every setting does. That is configuration plumbing, not a value two codebases interpret. |

One adjacent point is not a trigger but belongs in the record: when on, the route sends readers' prompt text and a
Nostr pubkey (`user`) to a third party. The operator chose that at Gate A, for staging and a frozen day, and the flag
keeps it off production.

## Adversarial probes (beyond the test plan)

**Premise errors.**

- *"A generator that never ran (the caller left before the first chunk) can't run its `finally`"* (story,
  Design note "Streaming and the slot"). The leak is real, but the premise is off. In every probe the generator *had*
  started. The cause is that Starlette's `StreamingResponse.stream_response` (`starlette/responses.py:255`) iterates
  with `async for` and never `aclose()`s the iterator. When the disconnect cancels it while it is in `send()`, the
  generator is left parked at `yield`. Its `finally` waits for the cyclic GC. That is not limited to "before the
  first chunk": it happens on about half of real mid-stream disconnects (Should-fix 1).
- *The plan's "not covered: the bytes reaching a real client unbuffered through GZip".* Covered now by P1; the
  premise holds.
- *SoundAI's rules, "checked here first".* They are checked on Python's last-wins reading of the JSON, and the bytes
  go out as sent (Note 1).
- *Staging runs one replica.* This can't be checked from here. `start.sh` runs one process.

**Collateral damage outside the diff.**

- *Every deployment with the flag off.* Settings load with no `SOUNDAI_*` variable (the whole suite is the proof).
  The router module isn't even imported. The route table equals the parent's (U1, J3's lists). The validator returns
  before reading anything.
- *Routing next to `/admin`.* See the classification table. Registering the trial before or after `admin_router`
  makes no difference today.
- *Middleware.* GZip excludes SSE. A non-SSE 2xx (`stream: false`, `application/json`) goes out through GZip's
  streaming mode, gzip-encoded with the right header, which is harmless. `log_requests` logs "completed" when the
  headers leave, not when the stream ends; the route's own line carries the real duration. CORS already exposes
  `X-Reason` and `Retry-After`.
- *Database.* `verify_token` depends on `get_db`. On a Redis cache miss for the session version, it reads Postgres,
  and that session stays open (idle in transaction) until the yield dependency exits after the response: minutes
  for a long call. With one call at a time against a pool of 100, this is harmless. It's worth knowing because this
  is the server's first long-lived response (Note 6).

**Error paths.**

| Path | Result |
| --- | --- |
| Unreachable, connect timeout, no headers in 600 s | 502 + `X-Reason`, slot freed, logged "unreachable" (U7b) |
| Non-2xx whose body drops | 502, slot freed (U7b) |
| Drop mid-stream | the caller's stream just ends, slot freed, "dropped by SoundAI" (U8b) |
| Silence between bytes past 600 s | the same, as a `ReadTimeout` |
| Caller gone while waiting for headers | the handler keeps waiting (Starlette doesn't cancel it) and holds the slot; then P1-B: headers and chunks go to a dead connection. After that, the slot and upstream were freed only after a forced `gc.collect()` (Should-fix 1). |
| Caller gone mid-stream | Should-fix 1 |
| `httpx.DecodingError` (bad gzip from SoundAI) | 500, no outcome line; mid-stream it is logged as "left by the caller" (Note 2) |
| Misconfiguration: a key with a non-ASCII character | `UnicodeEncodeError` in `build_request`, outside the `try` → 500 and the slot held for 15 min (P6). An `https://` URL with no host passes the validator (Note 5). |
| The slot itself | atomic; the holder token stops a late cleanup from freeing a successor (U8c). There is no total deadline, so a legitimate call longer than 15 min admits a second one alongside it (Note 3). |

**Security: what can leak, and where.**

- *The key.*
  - It is not in `repr`, `str`, any refusal or OpenAPI (P3, P5).
  - It is not in any log line or response.
  - It is not sent on a redirect: redirects aren't followed, and a 3xx passes through with only its `Content-Type`
    (P4).
  - It is in `settings.model_dump()`, which nothing calls.
  - A SoundAI error body that echoed a masked key would reach the admin caller, and only them.
- *The caller's token.* It is never forwarded: the outgoing headers are built fresh (S1). It reaches no log, since
  the request logger writes only the path.
- *Message text and `user`.*
  - They are not logged (U9).
  - They are not echoed in a 422: reasons name rules. The one exception is that unknown field *names* are listed
    back, which is the caller's own input, to the caller.
  - Exceptions don't carry them: tracebacks go through uvicorn without locals.
- *Serving upstream content from our origin.* `Content-Type` passes through verbatim, so a `text/html` answer would
  be served from the API host. It can't be weaponised against a browser: both routes need an `Authorization` header,
  which a navigation can't add, and CORS has `allow_credentials=False`.
- *Body size.* `request.body()` has no cap. It is admin-only, so not a finding.

## Things tests can't catch

- [x] No secrets in code or tests. The test key is a dummy, and `env.example` has no value.
- [x] No debug output. There is no `print`, `breakpoint` or TODO in the package (grep). Logging goes through `loggr`.
- [x] Everything is async. The only sync work is JSON parsing and the regex.
- [ ] Concurrency and lifecycle under the real ASGI stack: Should-fix 1.
- [x] Removability. The package's `CLAUDE.md` removal list matches the diff, file for file.

## Findings

### Blocking

None.

### Should-fix

1. **`app/routers/soundai_trial/router.py:203–225`: a caller who leaves mid-stream often leaves the slot held and
   SoundAI's connection open, until the cyclic GC or the 15-minute reclaim.**
   - **Why.** Starlette's `StreamingResponse` never closes its body iterator (`starlette/responses.py:255`). On a
     disconnect under uvicorn's ASGI spec 2.3, it cancels `stream_response`. If that lands while it is in `send()`
     rather than waiting on `__anext__()`, `relay()` stays parked at `yield`, so its `finally` (slot free, log,
     `upstream.aclose()`) doesn't run.
   - **Measured.** Probe P2 drove the real `app.api` middleware stack with a continuous stream and disconnected at
     5–50 ms. 10 of 20 runs had the slot still held and the upstream not closed 2 s later.
   - **Effect on the trial.** After an aborted benchmark call (Ctrl-C, a client timeout), the next call can get 429
     for up to 15 minutes. Meanwhile SoundAI keeps generating on the abandoned connection and occupies the key's
     single lane, which blurs the next timings the slot exists to protect.
   - **Why U8b missed it.** `test_slot_is_freed_when_the_caller_closes_the_stream_early`
     (`tests/test_soundai_trial.py:503–521`) calls `body.aclose()` itself (518), which Starlette never does.
   - **Asked change.** Close the iterator from the response. P2 verified this 16 of 16:

     ```python
     class _Relayed(StreamingResponse):
         async def __call__(self, scope, receive, send):
             try:
                 await super().__call__(scope, receive, send)
             finally:
                 with anyio.CancelScope(shield=True):
                     await self.body_iterator.aclose()
     ```

     Replace U8b's early-close case with one that drives the response's ASGI `__call__` with an `http.disconnect`,
     as P2 does. Correct the Design note's sentence about the generator that "never ran". Keep the 15-minute reclaim
     as the backstop.

### Notes

1. **`router.py:87,160`: duplicate JSON keys.**
   - `json.loads` keeps the last value, so `{"model":"x", …, "model":"brainstorm-observer"}` passes `refusal`. The
     bytes forwarded still carry both values (P4).
   - A first-wins or strict parser at SoundAI would see a different `model`, `user` or `max_tokens` than the one
     checked and logged.
   - The impact is small: admin-only, and SoundAI enforces its own rules.
   - **Optional fix.** Refuse duplicates with an `object_pairs_hook` that raises. That keeps "forwarded byte for
     byte".
2. **`router.py:146,187–189,190–201,204–219`: a non-transport httpx error isn't an outcome.**
   - `httpx.DecodingError` (a bad gzip body) is not a `TransportError`.
   - In `models` it is an unhandled 500.
   - In `forward_chat` the slot is freed but no line is logged, against AC9's "each chat call logs its outcome".
   - Mid-stream, `relay` logs it as "left by the caller".
   - Nothing secret leaks (P4).
   - **Optional fix.** Catch `httpx.HTTPError` where `TransportError` is caught, or add an "error" outcome.
3. **`router.py:45` with `client.py:15`: the 15-minute reclaim versus legitimately long calls.**
   - There is a read timeout between bytes (600 s) but no total deadline.
   - A 32,000-token answer at a slow decode rate can pass 15 minutes, and a second call is then admitted alongside it.
   - That is AC8 as written. Say it in the benchmark's notes, or raise the reclaim to fit the longest expected call.
4. **`router.py:115–122` (`_passed`): only `Content-Type` passes on.**
   - SoundAI's own `Retry-After` on its 429, and any request-id or usage headers, are dropped.
   - A SoundAI 401/403 looks like our own auth refusal except for its body.
   - This is per AC4/AC7. An `X-Reason: soundai` style marker on passed-through non-2xx answers would help the
     benchmark tell them apart.
5. **`router.py:166–181`, `app/core/config.py:293–296`: misconfiguration paths.**
   - The slot is taken before `build_request`, which is outside the `try`. A key with a non-ASCII character raises
     `UnicodeEncodeError` there: a 500, with the slot held for 15 minutes (P6).
   - The validator accepts `https://` with no host.
   - Both are operator errors. Moving `slot.take()` below the build, or into the `try`, fixes the first, and an
     `httpx.URL(...).host` check fixes the second.
6. **`app/utils/api_validators.py:41` (unchanged), via the new route: a DB session open for the whole call.**
   - On a session-version cache miss, `verify_token`'s `get_db` session stays open, idle in transaction, until the
     response ends, which can be minutes.
   - It is harmless at one call at a time.
   - It is recorded because this is the server's first long-lived response, and a future streaming route that isn't
     limited to one call would multiply it.

### Harness friction

*(Each becomes an `engineering-team/OPEN.md` row, type `meta`, if the operator agrees.)*

1. **The red-first evidence lives only in the session scratchpad.** Tests and implementation share commit `ffefe0e`,
   so git can't show the order. The plan cites `/tmp/…/scratchpad/` logs that a reboot clears. A review a week from
   now couldn't check it. Commit the failing tests first, or commit the red-run summary lines into the plan.
2. **The judge verdicts (J1, J2, J3) aren't recorded in the story file.** Only the commit message of `ffefe0e` says
   "J1 approved; J2 re-check, J3 and review pending". A one-line ledger in the story ("J1 APPROVE …, J2 …, J3 …")
   would let Gate B confirm the interior ran without the session.

## Recommended verdict

**PASS with one should-fix before the staging deploy.** Every AC is met except AC8's "caller gone" ending, which
holds only through the 15-minute backstop. The fix is about ten lines and has been verified (Should-fix 1). The
Design-note classification is ratified. The security posture holds: neither the key, the caller's token, the message
text nor `user` leaks through logs, errors, OpenAPI, settings repr or forwarded headers. The six notes are optional.

## Response (implementer, 2026-12-08)

- **Should-fix 1, done.** `_Relayed(StreamingResponse)` in `router.py` closes the body iterator in a shielded
  `finally`, as proposed. The early-close test is replaced by
  `test_slot_is_freed_when_the_caller_disconnects_mid_stream[2.3, 2.4]`, which drives the response's own ASGI call:
  under 2.3 a real `http.disconnect` lands while a send is in flight, and under 2.4 a send raises `OSError`. Both
  fail on the code before the fix ("the slot is still held after the caller left"). The reviewer's probes
  (`p_stack_nogc.py`, `p_fastdisc.py`, `p_fastdisc2.py`) were re-run on the fix through the real `app.api` stack,
  and every run freed the slot and closed upstream at once. The Design note's "never ran" sentence is corrected.
- **Note 1, done.** A field repeated in a chat body is a 422 ("must not repeat a field").
- **Note 2, done.** `httpx.RequestError` is caught where `TransportError` was, so an undecodable body is a 502 before
  the stream starts and is logged as "dropped by SoundAI" mid-stream.
- **Note 3, left.** No total deadline: the trial's calls are run by hand, one at a time, and the bench's own timeout
  (438 s) ends a call well within 15 minutes.
- **Note 4, done.** SoundAI's `Retry-After` passes through with `Content-Type`.
- **Note 5, done.** The request is built before the slot is taken, and settings refuse a key that isn't ASCII and an
  `https://` URL with no host.
- **Note 6, left.** Harmless at one call at a time, as the review says, and it is the existing `verify_token`'s
  behaviour, not this route's.
- **Harness friction.** The plan now carries the red-run counts and failure lines in its text, not only scratchpad
  paths. The story has a Gates section recording J1, J2, J3 and this review.
