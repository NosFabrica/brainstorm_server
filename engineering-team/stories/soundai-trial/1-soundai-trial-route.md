# Story 1: A switched-off trial route to SoundAI's model, for staging

**Status:** Superseded 2026-12-15 by [story ai-gateway/1](../ai-gateway/1-metered-soundai-gateway.md): the trial
route and its settings are removed, replaced by the metered gateway at `/ai/v1` (ADR ai-gateway/0001 D8). Before that:
awaiting Gate B (Gate A approved 2026-12-08; J1, J2, J3 approved; review PASS, its should-fix done)
**Created:** 2026-12-08
**Type:** Feature
**Source spec:** the operator's request in the session that benchmarked the Observer's writer: "add an easy to
remove module to the brainstorm-server so that we can deploy to staging for testing and remove if SoundAI is not a
good plan". Approach and classification approved as proposed in that session (Gate A, below).
**Classification:** Design note (no irreversibility trigger; see "Classification" for the one considered).
Light profile, [`workflows/light-profile.md`](../../workflows/light-profile.md).

## Background

GetSoundAI offers Brainstorm an OpenAI-compatible model server (Qwen3.8-27B behind model names such as
`brainstorm-observer`). Its rules: callers only from one allowed IP address, `Authorization: Bearer <key>`, the
OpenAI `user` field set to the end user's 64-hex Nostr pubkey (400 without it), plain chat fields only, `max_tokens`
at most 32,000. Each staging key runs one call at a time; more wait in their queue.

Brainstorm wants to compare it with the model readers use today for the Observer's front page (NosFabrica/
the-nostr-observer's engine), measuring speed, tokens and the page checks' verdict on the same frozen day. The
benchmark runs from a cloud session, whose address SoundAI refuses. Staging's address is the one GetSoundAI will
allow, so staging needs a caller: an admin-only route that forwards to SoundAI with the key it holds. If SoundAI is
kept, its long-term home is a decision for later (a gateway, or the Observer service calling it); if not, this story
is reverted.

## User-facing description

As a Brainstorm admin on staging, I want to call SoundAI's observer model through the staging server, so that a
benchmark run from anywhere can measure it without the SoundAI key leaving the server.

## Acceptance criteria

- [ ] **AC1 — off by default.** With `SOUNDAI_TRIAL_ENABLED` unset or false, `GET /admin/soundaiTrial/v1/models`
      and `POST /admin/soundaiTrial/v1/chat/completions` don't exist (404, absent from the OpenAPI document), and no
      SoundAI setting is required.
- [ ] **AC2 — on needs a key and an https URL.** With the flag on, settings refuse to load without
      `SOUNDAI_OBSERVER_KEY`, or with a `SOUNDAI_BASE_URL` that isn't `https://`; the error names the variable and
      never the key. The key is excluded from the settings' repr.
- [ ] **AC3 — admins only.** Both routes run `verify_token` and `verify_admin_access`: no or a bad token is refused
      as `verify_token` refuses; a signed-in non-admin gets 403; with `ADMIN_ENABLED` off, everyone gets 403.
      Nothing is sent to SoundAI for a refused call.
- [ ] **AC4 — the model list passes through.** `GET …/v1/models` calls `<SOUNDAI_BASE_URL>/models` with
      `Authorization: Bearer <SOUNDAI_OBSERVER_KEY>` and answers SoundAI's status, body and `Content-Type` unchanged.
- [ ] **AC5 — SoundAI's rules are checked here first.** A chat body is refused with 422, nothing sent upstream, and a
      detail naming the rule, when it is not a JSON object; when `model` is not one of `SOUNDAI_TRIAL_MODELS`
      (default `brainstorm-observer`); when `user` is not 64 lowercase hex characters; when `max_tokens` is missing,
      not an integer, below 1 or above 32,000; when `messages` is not a non-empty list; when a field appears twice
      (added at review: it would be checked on its last value and forwarded with both); or when it carries a field
      other than `model`, `messages`, `user`, `max_tokens`, `stream`, `stream_options`, `temperature`, `top_p`,
      `stop`.
- [ ] **AC6 — a valid call is forwarded as sent.** The body goes to `<SOUNDAI_BASE_URL>/chat/completions` byte for
      byte, with `Authorization: Bearer <SOUNDAI_OBSERVER_KEY>` and `Content-Type: application/json`; the caller's
      own `Authorization` and other headers are not forwarded. A 2xx answer is returned with SoundAI's status and
      `Content-Type`; a streamed (`text/event-stream`) answer is passed through as it arrives, not buffered.
- [ ] **AC7 — SoundAI's errors pass through; an unreachable SoundAI is a 502.** A non-2xx answer from SoundAI is
      returned with its status, body, `Content-Type` and `Retry-After` (added at review). If SoundAI can't be
      reached, doesn't start answering in time, or sends a body that won't decode, the route answers 502 with `X-Reason: soundai-unreachable` and no detail from the exception.
- [ ] **AC8 — one chat call at a time.** While a chat call is in flight in this process, another one is answered 429
      with `Retry-After: 30`, and nothing is sent upstream. The slot is freed when the call ends: answered, refused
      by SoundAI, failed, or the caller gone. A slot not freed within 15 minutes is taken as leaked and reused.
      `GET …/models` is not limited.
- [ ] **AC9 — nothing secret in the logs.** Each chat call logs its outcome, model, status and duration; no log line
      carries the key, a message's text or the `user` value.

## Design note

- **Approach.** A new package `app/routers/soundai_trial/`: `router.py` (the two routes, the request checks, the
  slot) and `client.py` (one lazily built `httpx.AsyncClient`, as `app/core/search_relay.py` builds its own).
  `include_soundai_trial_router(target)` in its `__init__.py` mounts it only when `settings.soundai_trial_enabled`,
  as `include_mcp_routers` does, at prefix `/admin/soundaiTrial` with `dependencies=[Depends(verify_token),
  Depends(verify_admin_access)]`, registered in `app/routers/router.py` **before** `admin_router` (as
  `billing_admin_router` is). Four settings, `soundai_trial_enabled` (False), `soundai_base_url`,
  `soundai_observer_key` (`repr=False`) and `soundai_trial_models` (default `brainstorm-observer`), with a
  `model_validator` that checks the key and the https URL only when the flag is on (the MCP's pattern). Answers are
  the upstream's own shapes, unwrapped: the admin surface's raw-shape exception (`routers/CLAUDE.md`).
- **Streaming and the slot.** `client.send(request, stream=True)`: a non-2xx answer is read whole and returned; a
  2xx answer is a `StreamingResponse` over `aiter_bytes()` (decoded: httpx asks for gzip, and only `Content-Type`
  and `Retry-After` are passed on) whose generator frees the slot and closes the upstream response in `finally`.
  Starlette never closes a response's body iterator, so a caller who leaves while a chunk is being sent would
  leave the generator paused at `yield` (found at review: 10 of 20 fast disconnects through the real stack); the
  route's `_Relayed` subclass closes it, shielded, when the response ends. Starlette's `GZipMiddleware` leaves `text/event-stream` uncompressed (checked in the locked
  Starlette 1.10.0), so chunks reach the caller as they arrive. Timeouts: 10 s to connect, 600 s between bytes. The
  slot is a timestamp with a holder token, not a lock: should some ending still skip the cleanup, a slot older than
  15 minutes is taken as leaked (the backstop), and the late cleanup of a
  leaked holder can't free its successor's slot. Per process; staging runs one replica.
- **Deliberately not done: closing the client at shutdown.** The patterns cited close their clients from the
  lifespan (`app/api.py`, `search_relay.aclose()`, `flash.aclose()`). This client is not, so that `app/api.py` is not
  touched and removing the trial touches nothing outside the package; the process exiting closes its sockets.
- **Rejected alternative: a shared trial token of the route's own** instead of admin sign-in. Simpler for a script,
  but it is a new way to authenticate (the auth-default trigger, an ADR) and a second secret to rotate. A staging
  admin JWT (`scripts/get_admin_token.py`, or a sign-in) serves the benchmark. Also rejected: **a separate gateway
  machine**, the better long-term home if SoundAI stays, but new infrastructure before anything can be measured.
- **Blast radius.** New: `app/routers/soundai_trial/` (with its `CLAUDE.md`), `tests/test_soundai_trial.py`, this
  story and its test plan. Changed: `app/core/config.py` (four fields, one validator), `app/routers/router.py` (one
  call, before `admin_router`), `env.example`, `app/routers/CLAUDE.md` (one row), `stories/_intake.md`. **Not
  changed:** `app/api.py` (see above), any other module (nothing imports the package), Brainstorm-UI. With the flag
  off the app serves exactly the routes it serves today (a test lists them with `tests/route_table.py`'s
  `routes_of`). No migration, no new dependency (`httpx` is already one). Outside this repo, ops set the flag and
  the key in brainstorm-k8s's staging deployment (below).
- **Removal.** Delete the package and the test, the router call, the four settings with their validator and
  `env.example` lines, and the docs row; or revert the PR; then drop the two staging variables in brainstorm-k8s.

## Classification

Design note, with two triggers read closely; the reviewer ratifies at Gate B, and if either is judged to apply, an
ADR is owed and the story escalates. Each trigger:

- **Wire format or event shape:** none of ours; the bodies are OpenAI's, passed through.
- **Auth/trust default:** unchanged; the existing admin dependencies, as every `/admin` route uses them.
- **Schema or migration; new dependency:** none.
- **Cross-repo contract:** none. Nothing in another repo calls this route; the benchmark that will is a throwaway
  script outside every repo.
- **Request routing or middleware ordering:** no middleware change; a new prefix registered before `/admin`'s, as
  `/admin/billing` already is. `admin_router`'s sub-routers all use fixed prefixes, so nothing shadows anything.
- **Response headers or content-type — read closely.** The new route sets headers of its own (`X-Reason:
  soundai-unreachable` on a 502, `Retry-After: 30` on a 429) and answers SoundAI's `Content-Type`, including
  `text/event-stream`. Judged not to trigger: no existing response changes, both headers carry the meaning the
  server already gives them on ORE-05's pass-through (`routers/CLAUDE.md`), no client depends on them (the only
  caller is the benchmark), and the route is admin-only, off by default and meant to be reverted.
- **A value that exists in more than one repo — read closely.** `SOUNDAI_TRIAL_ENABLED` and `SOUNDAI_OBSERVER_KEY`
  will also be named in brainstorm-k8s's staging deployment. Judged not to trigger: every setting of this server is
  named the same way in that repo, which is how configuration reaches it, not a shared value two codebases compute
  or interpret; a rename would be a coordinated revert of a trial, and nothing in production ever sets them.

## Edge cases and regression sentinels

- The caller's `Authorization` (the admin JWT) must never reach SoundAI: a sentinel test asserts the forwarded
  header is the SoundAI key's, and that no other request header is copied.
- A body that is valid JSON but not an object (a list, a string) is a 422, not a 500.
- `max_tokens: true` is a bool, which Python counts as an int: refused.
- `user` in uppercase hex: refused (SoundAI says hex; lower case is what Nostr uses and what the bench sends).
- SoundAI answering 200 with a body that isn't an event stream (`stream: false`): passed through as is.
- SoundAI dropping the connection mid-stream: the caller's stream ends; the slot is freed.
- A refused call (422, 401/403) never takes the slot, so a burst of bad calls can't block a good one.
- The flag on with the key set only to whitespace: refused like a missing key. Added at review: a key that isn't
  ASCII (it goes in a header) and an `https://` URL with no host are refused too.

## Gate A

2026-12-08, operator: scope, approach and the Design-note classification approved as proposed ("yes, go ahead").
Gate-command deviation as for the dictionary and MCP stories: `poe check_all` with integration tests deselected
(no local Neo4j/Postgres/Redis/strfry here); this story adds no integration test. Baseline: green, 2,931 passed,
281 deselected.

## Gates

- **J1 (design):** kicked back once (the cross-repo-value and response-header triggers not read; `app/api.py` missing
  from the blast radius), then APPROVE.
- **J2 (test plan):** kicked back twice (red-first evidence absent; then overstated: the route handles errored at
  setup), then APPROVE on the names-only stub run (59 failed, 2 sentinels passed).
- **J3 (readiness):** APPROVE; gate re-run by the judge, 2,992 passed; the flag-off route table identical to before.
- **Review:** `engineering-team/reviews/soundai-trial/1-soundai-trial-route.md`, PASS with one should-fix (the
  caller-disconnect leak), fixed with notes 1, 2, 4 and 5; see its Response section.

## Ops, outside this story

- GetSoundAI allows staging's address (IPv6 too, if it has one) in place of production's.
- brainstorm-k8s: the staging deployment gets `SOUNDAI_OBSERVER_KEY` from a Secret, `SOUNDAI_TRIAL_ENABLED=true`, and
  pins this branch's image, per its `docs/staging-workflow.md`.
- Never on production: the flag stays off there.
