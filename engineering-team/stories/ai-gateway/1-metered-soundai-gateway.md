# Story 1: A metered gateway to SoundAI, with token limits per plan

**Status:** In progress (Gate A approved 2026-12-15)
**Created:** 2026-12-15
**Type:** Feature
**Source spec:** the operator's request, in the session that asked how to track SoundAI tokens per user: "How can we
keep track of the amount of tokens spent by each user on SoundAI and create limits linked to our plans?", then "Let's
implement this as a first-class feature."
**Classification:** ADR — [`decisions/ai-gateway/0001-a-metered-soundai-gateway.md`](../../decisions/ai-gateway/0001-a-metered-soundai-gateway.md).
Gate A found irreversibility triggers (a schema and migration; an auth default, a new way for a service to
authenticate; a cross-repo contract with the Observer service and Brainstorm-UI; response headers; request routing;
a wire format, `/user/aiUsage`'s answer; values that exist in more than one repo, the variable names brainstorm-k8s
sets and the `X-Reason` values),
so the story runs the Standard phases with the Light profile's judged gates (J1–J3) inside them.
**Supersedes:** [`stories/soundai-trial/1-soundai-trial-route.md`](../soundai-trial/1-soundai-trial-route.md): its
route is removed here (Gate A).

## Background

GetSoundAI runs Brainstorm's own model (`brainstorm-observer`, OpenAI-compatible). Its one caller in production is the
Observer service (NosFabrica/the-nostr-observer, `service/README.md` § Brainstorm's fallback writer): for a reader
with no AI model of their own, it prints that reader's daily Observer with SoundAI, at Brainstorm's expense, calling
SoundAI directly with `FALLBACK_URL`/`FALLBACK_KEY` and OpenAI's `user` field set to the reader's pubkey. Nothing
counts what each reader spends, and nothing ties it to what they pay for. Plans already grant a Policy
(`billing_plan.scheduling_id` → `scheduling`), and the Policy already carries per-plan features
(`support_included`, `manual_quota_*`).

## User-facing description

As Brainstorm, I want every SoundAI call to go through this server, counted against the reader it is for and limited
by the Policy their plan grants, so that each plan's AI allowance is enforced and visible to readers and admins.

## Acceptance criteria

- [ ] **AC1 — off by default.** With `AI_GATEWAY_ENABLED` unset or false, none of `GET /ai/v1/models`,
      `POST /ai/v1/chat/completions`, `GET /user/aiUsage`, `GET /admin/aiUsage/{pubkey}` exists (404, absent from the
      OpenAPI document), and no gateway setting is required.
- [ ] **AC2 — on needs SoundAI's key, an https URL and a caller key.** With the flag on, settings refuse to load
      without `SOUNDAI_OBSERVER_KEY` (blank, or not ASCII), with a `SOUNDAI_BASE_URL` that isn't `https://` with a
      host, or without a valid `AI_GATEWAY_CALLER_KEYS`: one or more `name:key` entries, comma-separated, the name
      1–32 of `a-z0-9-`, the key 32–256 printable ASCII characters with no comma, colon or space, no key twice. The
      error names the variable, never a key. Both keys are excluded from the settings' repr.
- [ ] **AC3 — callers sign in with a caller key.** Both `/ai/v1` routes need `Authorization: Bearer <key>` naming one
      of `AI_GATEWAY_CALLER_KEYS`'s keys (compared in constant time). No header, another scheme, or an unknown key
      (an admin JWT included) is a 401 with `WWW-Authenticate: Bearer`, nothing sent to SoundAI and no ledger row.
- [ ] **AC4 — the model list passes through.** `GET /ai/v1/models` answers SoundAI's `/models` status, body,
      `Content-Type` and `Retry-After` unchanged; 502 `X-Reason: soundai-unreachable` if SoundAI can't be reached.
      It reads no quota and writes no row.
- [ ] **AC5 — SoundAI's rules, and metering's, are checked first.** A chat body is a 422 naming the rule, nothing sent
      and no row, when: it isn't a JSON object or repeats a field; `model` is not one of `AI_GATEWAY_MODELS` (default
      `brainstorm-observer`); `user` is not 64 lowercase hex; `max_tokens` is not an integer 1..32,000; `messages` is
      not a non-empty list; it carries a field other than `model`, `messages`, `user`, `max_tokens`, `stream`,
      `stream_options`, `temperature`, `top_p`, `stop`; or `stream` is `true` without `stream_options.include_usage`
      `true` (metering reads the usage SoundAI reports at the end of a stream).
- [ ] **AC6 — the quota decides before anything is sent.** The reader is `user`. Their Policy is the one
      `get_scheduling_for_pubkey_on_db` resolves (their assignment, else the default). `used` is the sum, over their
      ledger rows started within the Policy's `ai_token_window_seconds`, of `charged_tokens` for settled rows and
      `reserved_tokens` for rows still in flight. The call is admitted:
      - as **uncapped** when the Policy's `ai_token_limit` is null;
      - as **under_limit** when `used < ai_token_limit`;
      - as **grace** when neither, but the reader has an `under_limit` row started within `AI_QUOTA_GRACE_SECONDS`
        (default 600): a print already under way is not stopped between its calls.
      Otherwise it is a 429 with `X-Reason: ai-token-quota`, `Retry-After` the whole seconds until enough of the window
      has passed for `used` to fall below the limit (at least 1), and a detail naming the limit, the window and the
      reset time; nothing is sent and no row is written. A limit of 0 refuses every call, with no `Retry-After` and
      a null reset (it never resets). If the quota can't be
      read or the reservation can't be written (the database is down), the call is a 503 with
      `X-Reason: ai-usage-unavailable` and nothing is sent: metering never fails open. So is a reader for whom no
      Policy resolves (no assignment and no default Policy): nothing says what they may spend.
- [ ] **AC7 — an admitted call is reserved, durably, before SoundAI is called.** One `ai_usage` row, status
      `in_flight`, with `pubkey`, the caller's name, `model`, the admission, and `reserved_tokens` = `max_tokens` +
      ⌈body bytes / 4⌉, committed before the request to SoundAI is sent. Admissions for one reader are serialized (a
      transaction-scoped advisory lock on the pubkey), so two concurrent calls can't both see the same `used`.
- [ ] **AC8 — an admitted call is forwarded as sent.** The body goes to `<SOUNDAI_BASE_URL>/chat/completions` byte for
      byte with `Authorization: Bearer <SOUNDAI_OBSERVER_KEY>`; no caller header is forwarded. A 2xx answer keeps
      SoundAI's status and `Content-Type`; a stream is passed through as it arrives, unchanged. SoundAI's non-2xx
      answers pass through with status, body, `Content-Type` and `Retry-After`. If SoundAI can't be reached or its
      answer won't decode: 502 `X-Reason: soundai-unreachable`.
- [ ] **AC9 — every call is settled with what it cost.** When the call ends, its row is updated once, with
      `ended_at`, `upstream_status` and a status:
      - `answered`, with `prompt_tokens`/`completion_tokens` as SoundAI reported them (a non-streamed body's `usage`;
        a stream's last `usage` frame) and `charged_tokens` their sum; `estimated` false;
      - if no usage was reported, or the stream was cut short, dropped, failed or left by the caller (`cut_short`,
        `dropped`, `failed`, `left`): `charged_tokens` = ⌈body bytes / 4⌉ + ⌈answer text seen / 4⌉, `estimated` true.
        A usage frame that arrived before a stream ended early wins: it is charged as reported, `estimated` false,
        with the early ending's status (SoundAI billed it either way);
      - `refused_upstream` (SoundAI's non-2xx) and `unreachable`: `charged_tokens` 0.
      A settlement that can't be written leaves the row `in_flight`, counted at its reservation, and is logged.
- [ ] **AC10 — at most `AI_GATEWAY_MAX_CONCURRENT_CALLS` chat calls per process** (default 1, a SoundAI key's own
      limit). Past it: 429 with `Retry-After: 30` and `X-Reason: ai-gateway-busy`, before the quota is read, nothing
      sent and no row. A slot is freed when its call ends, the caller leaving included. A whole call has 30 minutes, so
      one held 35 minutes is taken as leaked and never a live call's (the audit of 2026-12-15).
- [ ] **AC11 — the limit lives on the Policy.** `scheduling` gains `ai_token_limit` (integer, nullable: null =
      uncapped) and `ai_token_window_seconds` (integer, default 2,592,000 = 30 days). The migration leaves every
      existing Policy uncapped. `GET /admin/scheduling` shows both; create takes them (`ai_token_limit` ≥ 0 or null,
      window > 0); `PATCH` changes them, an explicit `null` uncapping the Policy. An explicit `null` for the window is a
      422 (the column is NOT NULL), not a 500.
- [ ] **AC12 — the reader sees their own usage.** `GET /user/aiUsage` (`verify_token`, the caller's own pubkey only)
      answers, in the success envelope: `used_tokens`, `limit_tokens` (null when uncapped), `window_seconds`,
      `resets_at` (null unless `used ≥ limit`), and the Policy's name as `policy`. It is matched before the public
      `/user/{pubkey}` lookup. A ledger or Policy that can't be read is a 503 with `X-Reason: ai-usage-unavailable`
      (this read and AC13's).
- [ ] **AC13 — admins see anyone's.** `GET /admin/aiUsage/{pubkey}` (`verify_token` + `verify_admin_access`) answers the
      same summary for that pubkey plus `pubkey` and `calls`, a page (`fastapi_pagination`) of their ledger rows,
      newest first, as a raw body (no success envelope), as the admin surface answers. A pubkey that isn't 64
      lowercase hex is a 422.
- [ ] **AC14 — nothing secret in the logs.** Each chat call logs its outcome, caller name, model, upstream status,
      duration and charged tokens; no log line carries a key, a message's text, or the `user` pubkey.
- [ ] **AC15 — the trial is gone.** `/admin/soundaiTrial/*`, `app/routers/soundai_trial/`,
      `tests/test_soundai_trial.py` and the `SOUNDAI_TRIAL_*` settings no longer exist; `SOUNDAI_BASE_URL` and
      `SOUNDAI_OBSERVER_KEY` keep their names (brainstorm-k8s sets them on staging).

## Design note

The decisions, with options considered, are the ADR's. In short:

- **Approach.** A new package `app/routers/ai_gateway/`: `auth.py` (`verify_ai_caller`), `client.py` (the trial's
  shared client, moved), `router.py` (the two `/ai/v1` routes, the request checks, the slot and the forwarding),
  `usage.py` (the user and admin reads), `__init__.py` (`include_ai_gateway_routers(target)`, mounting all three only
  when `settings.ai_gateway_enabled`, at the trial's place in `app/routers/router.py`, which is before `admin_router`
  and before `public_user_router`). Metering in `app/services/ai_quota.py` (the pure admission decision and reset
  time, `admit`, `settle`, `usage_summary`) and `app/services/ai_metering.py` (pure: the stream reader that finds
  `usage` and counts answer text, and the estimates). Data access in `app/repos/ai_usage_repo.py`. Model `AiUsage`
  (`ai_usage`) and the two `Scheduling` columns in `app/db_models/__init__.py`, one Alembic migration.
- **Transactions.** `admit` and `settle` each run in their own `db_session()` and commit there, the services guide's
  declared-exception pattern: the reservation must be durable before SoundAI spends, and the settlement happens after
  the response has been sent, when `get_db`'s session is long gone. The chat route takes no `get_db` session at all.
- **Rejected alternative:** metering inside the Observer service, which would read the reader's Policy through new
  grants on this server's database. It needs no hop, but it splits plans across two codebases and a schema contract,
  and any second caller would have to repeat it. Also rejected: a strict check that refuses a call unless
  `used + reservation ≤ limit` (it refuses a 32,000-token-max call with most of the quota left, and stops a print
  halfway).
- **Blast radius.** New: the package above (with `CLAUDE.md`), `app/services/ai_quota.py`,
  `app/services/ai_metering.py`, `app/repos/ai_usage_repo.py`, the migration, tests `tests/test_ai_gateway.py`,
  `tests/ai_gateway_support.py` (shared fakes), `tests/test_ai_quota.py`, `tests/test_ai_usage_reads.py`,
  `tests/integration/test_ai_usage_integration.py`, this story, its test plan, the ADR. Changed: `app/core/config.py` (trial settings out, gateway settings in),
  `app/db_models/__init__.py`, `app/schemas/schemas.py` (`SchedulingItem`, the usage schemas),
  `app/schemas/request_body_schemas.py` (`CreateSchedulingBody`, `UpdateSchedulingBody`),
  `app/schemas/request_response_schemas.py` (`/user/aiUsage`'s envelope), `app/repos/scheduling_repo.py`
  (`create_scheduling_on_db`), `app/routers/router.py`, `env.example`, `tests/test_scheduling_crud.py` (its fake
  Policy, `_policy`, is serialized through `SchedulingItem` and gains the two fields; AC11's create, PATCH and list
  behaviour is tested there), and the CLAUDE.md files of `app/routers/`, `app/services/`, `app/repos/`,
  `app/db_models/` and the root. **Affected but not edited:** `app/routers/admin/scheduling/router.py` (create passes
  `body.model_dump()` to `create_scheduling_on_db`, PATCH passes `exclude_unset` fields to `update_scheduling_on_db`,
  so the new fields flow through it unchanged). Deleted: `app/routers/soundai_trial/`,
  `tests/test_soundai_trial.py`. **Not changed:** `app/api.py`, billing (`billing_service`, `entitlement_service`:
  a plan's limit follows its Policy without them), `manual_quota.py`, the MCP. Outside this repo (OPEN.md rows): the
  Observer's `FALLBACK_URL`/`FALLBACK_KEY`; brainstorm-k8s' variables and secret; GetSoundAI's IP allowlist;
  Brainstorm-UI's usage meter and Policy editor fields.

- **Beyond the blast radius, and why.** `alembic/CLAUDE.md` (its migration history lists every migration; the new
  one gets its row). `engineering-team/OPEN.md` (the cross-repo and ops follow-ups above, and one defect found
  while testing and left alone because it is outside this story: `execute_db_statement`'s error log). The book of
  work's own records: `engineering-team/stories/_intake.md` (this story's intake line),
  `engineering-team/stories/soundai-trial/1-soundai-trial-route.md` (its status: superseded, since this story
  deletes the trial, ADR D8) and `engineering-team/reviews/ai-gateway/` (the process record and the Gate B review).
  No code outside the radius is changed.

## Edge cases and regression sentinels

- A caller key that is a prefix of the configured key, or the configured key with a trailing space: 401.
- The caller's `Authorization` (the caller key) never reaches SoundAI; SoundAI's key never reaches the caller.
- `max_tokens: true` (a bool, an int to Python): 422.
- A body with `stream: true` and `stream_options: {"include_usage": false}`: 422. With `stream: false` and no
  `stream_options`: accepted (the non-streamed body carries `usage`).
- A reader with no `brainstorm_nsec` row is metered on the default Policy, by pubkey.
- Two calls for one reader at once with the limit nearly reached: the second waits for the first's admission and sees
  its reservation.
- A call admitted under the limit that carries the reader over it: the next call within the grace window is admitted
  as `grace`; one after the window is refused. A `grace` admission never opens a new grace window.
- A Policy re-limited while a call is in flight: the next admission reads the new limit; nothing already admitted is
  stopped.
- SoundAI answers 200 to a non-streamed call with no `usage`: charged by estimate, `estimated` true.
- A stream whose `usage` frame arrives and then the connection drops before `[DONE]`: the reported numbers are kept
  and charged, with status `dropped` (the reader was billed by SoundAI either way).
- The quota's 429 and the slot's 429 are told apart by `X-Reason` and both differ from SoundAI's own 429 (no
  `X-Reason`).
- A refusal (401, 422, slot 429, quota 429) writes no row and takes no slot, so a burst of bad calls blocks nobody.

## Gate A

2026-12-15, operator, in one exchange (answers to the four questions put): scope, the gateway approach and the ADR
classification "Approve as proposed"; caller authentication "Service key"; the window "Rolling, per Policy"; the trial
"Replace it". Gate-command deviation, as for the dictionary, MCP and trial stories: `poe check_all` with integration
tests deselected (the full stack isn't here; this story's own integration tests run against a local PostgreSQL 16
cluster, `alembic upgrade head` first); the baseline was green before work began (2,991 passed,
261 deselected).

## AC → handle lines

Filled by the test plan: [`1-metered-soundai-gateway.test-plan.md`](1-metered-soundai-gateway.test-plan.md).
