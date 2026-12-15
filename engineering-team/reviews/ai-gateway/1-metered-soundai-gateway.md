# Review: Story 1 — A metered gateway to SoundAI, with token limits per plan

**Reviewer:** Claude (acting as Reviewer, independent of the authoring session)
**Date:** 2026-12-15
**Diff:** `git diff f438358~1 f438358` (branch `claude/vibrant-bardeen-36wljv`; base `0a2a26a`)
**Story:** `engineering-team/stories/ai-gateway/1-metered-soundai-gateway.md` (ADR classification; Gate A 2026-12-15)
**Test plan:** `engineering-team/stories/ai-gateway/1-metered-soundai-gateway.test-plan.md`
**ADR:** `engineering-team/decisions/ai-gateway/0001-a-metered-soundai-gateway.md`
**Process record:** `engineering-team/reviews/ai-gateway/1-metered-soundai-gateway.process.md`
**Profile:** Light (trial), escalated to Standard phases by its triggers; Gate B at full rigor. The story is
security-adjacent and money-adjacent: a new service credential (caller keys), a third-party key held by the server,
readers' prompt text and pubkeys forwarded to a third party, and a ledger that decides who may spend Brainstorm's
money. So the prose is full depth.

One commit, `f438358`, carries the story, the ADR, the plan, the implementation, the tests and the trial's removal.
As with the trial, the red-first order can't be read from git. The process record reports an eight-line mutation
spot-check in a scratch copy; I ran six mutations of my own (see the Evidence table), which is the evidence I rely on.

## Quality gates (run by reviewer, not trusted)

The gate is the deviation approved at Gate A: `poe check_all` with the integration tests deselected, plus this
story's integration tests against the local PostgreSQL 16 cluster (16.15, already at head `68c5bddada4c`). Poetry env:
Python 3.12.3, FastAPI 0.165.0, Starlette 1.10.0, httpx 0.28.1, SQLAlchemy 2.0.49, asyncpg 0.29.0, pydantic 2.13.5.
Each stage ran in the foreground of one background shell, exit codes captured by brace-redirect, nothing piped
through `tail`. Logs are in `/tmp/claude-0/s/709802474712/scratchpad/gates/`.

| Stage | Command | Result |
| --- | --- | --- |
| black | `{ poetry run poe check_fmt > check_fmt.log 2>&1; echo $? > check_fmt.exit; }` | **exit 0**, 251 files unchanged |
| isort | `poe check_imports` (same capture) | **exit 0** |
| flake8 | `poe check_lint` | **exit 0** |
| mypy | `poe check_types` | **exit 0**, "Success: no issues found in 251 source files", plus the existing `annotation-unchecked` notes in `nostr_event_transferer.py` |
| Fast suite | `{ poetry run pytest -m "not integration" -q > pytest.log 2>&1; echo $? > pytest.exit; }` | **exit 0: 3150 passed, 269 deselected, 16 warnings in 41.08s.** Gate-A baseline 2,991 passed; the trial's 61 tests are deleted and this story adds 220 (3150 = 2991 − 61 + 220). No skip or xfail marker anywhere in the run. The 16 warnings are all in untouched suites (JWT key length, alembic `path_separator`, un-awaited mocks in `test_auth_challenge.py`, `test_billing_repo.py`, `test_designation_ingest.py`, `test_follow_list.py`, `test_flash_webhook.py`). |
| Integration (story) | `{ poetry run pytest tests/integration/test_ai_usage_integration.py -m integration -q > integ.log 2>&1; echo $? > integ.exit; }` | **exit 0: 8 passed in 1.41s** |
| The story's fast tests alone | `pytest -q -p no:cacheprovider tests/test_ai_gateway.py tests/test_ai_quota.py tests/test_ai_usage_reads.py tests/test_scheduling_crud.py` | exit 0, 260 passed in 2.98s |
| Migration round trip | `alembic downgrade -1` then `upgrade head` (run through `tests.conftest`'s env), each exit 0 | Down: revision `e5b7a9c1d3f2`, no `ai_usage`, no `ai_token_*` columns. Up: back at `68c5bddada4c`; `ai_token_limit` nullable with no default, `ai_token_window_seconds` NOT NULL default 2592000; every existing Policy null (uncapped). Integration re-run after: 8 passed. |
| Model vs schema | `alembic.autogenerate.compare_metadata` against the migrated DB | no difference touching `ai_usage` or `scheduling.ai_token_*` |

`git status` was clean after every run, and the probes' DB rows were removed (0 `ai_usage` rows, no probe Policy left).

## Diff walk (file by file)

- **`app/core/config.py`.** `parse_caller_keys` (module level) parses `name:key` entries. Its errors name the
  variable and the rule, never a key. The trial's fields are replaced by `ai_gateway_enabled`, `ai_gateway_models`,
  `ai_gateway_caller_keys` (`repr=False`), `ai_gateway_max_concurrent_calls` (`gt=0`) and `ai_quota_grace_seconds`
  (`ge=0`). `SOUNDAI_BASE_URL` and `SOUNDAI_OBSERVER_KEY` keep their names. The validator returns at once when the
  flag is off. `extra="ignore"` means a leftover `SOUNDAI_TRIAL_ENABLED` in brainstorm-k8s can't stop the boot.
- **`app/db_models/__init__.py` and the migration.** `Scheduling` gets two columns, and `AiUsage` (`ai_usage`) is new,
  with the two enums and index `(pubkey, started_at)`. It has no foreign key, and every column is naive UTC, which
  matches the "timestamptz drift" gotcha for new columns. The migration is additive, and its `downgrade` reverses it
  exactly (round-tripped above).
- **`app/repos/ai_usage_repo.py`.** Seven functions. The advisory lock is namespaced (`hashtext('ai_usage:'||pubkey)`).
  `_COUNTED` counts an in-flight row at its reservation, else its charge. The settle updates only an `in_flight` row,
  so a row is written once. The repo uses `db.execute`, not `execute_db_statement`, which is the right call for a
  503.
- **`app/repos/scheduling_repo.py`.** `create_scheduling_on_db` takes the two fields.
- **`app/services/ai_metering.py`** is pure. `read_usage` is strict (non-negative ints, never a bool).
  `StreamMeter` buffers partial lines, counts `content` / `reasoning_content` / `reasoning`, and notes `[DONE]`.
  `BodyMeter` parses up to 8 MiB.
- **`app/services/ai_quota.py`.**
  - `admission_decision` and `reset_at` are pure.
  - `admit` runs in one `db_session()`: it takes the lock, resolves the Policy, sums `used`, runs the grace lookup only
    when it can matter, then either refuses (computing the reset) or inserts and commits.
  - Store errors (`SQLAlchemyError`, `OSError`, `asyncio.TimeoutError`, the 500 from `execute_db_statement`) and
    `NoPolicy` become `AiUsageUnavailable`.
  - `settle` swallows every `Exception`.
  - `usage_summary` and `admin_usage_view` back the reads.
- **`app/routers/ai_gateway/`.**
  - `__init__.py` mounts three routers only when the flag is on, with their dependencies at include time.
  - `auth.py` compares the key against every entry with `hmac.compare_digest`, with no early exit.
  - `client.py` is the trial's, moved.
  - `usage.py` has the two reads.
  - `router.py`:
    - `checked` uses an `object_pairs_hook` that refuses repeated fields.
    - `Slots` keeps a token per holder, with the 15-minute reclaim.
    - The request is built before the slot is taken.
    - The order is slot, then `admit`, then `send(stream=True)`.
    - A non-2xx answer is read whole and passed on. A non-streamed 2xx is read whole (`_answer_whole`).
    - A stream goes out as `_Relayed`, which `aclose()`s the body and calls the idempotent `end` in a shielded
      `finally`. This is the trial review's Should-fix 1, carried over.
    - Every ending frees the slot and settles once.
- **`app/routers/router.py`.** `include_ai_gateway_routers(router)` sits at the trial's old place: after billing,
  before `admin_router` and before `public_user_router`.
- **`app/schemas/`.** `SchedulingItem`, `CreateSchedulingBody` and `UpdateSchedulingBody` gain the two fields. The
  update body refuses an explicit null window. `AiUsageSummary`, `AiUsageCallItem`, `AdminAiUsageView` and
  `GetAiUsageResponse` are new.
- **Deleted.** `app/routers/soundai_trial/` and `tests/test_soundai_trial.py`. A grep finds no reference left outside
  the engineering records and U15.
- **Docs.** The root, `alembic/`, `db_models/`, `repos/`, `routers/` and `services/` CLAUDE.md files each get a row,
  and `ai_gateway/CLAUDE.md` is new. `env.example`, `OPEN.md` (four rows), `_intake.md` and the trial story's status
  are updated.

The diff stays inside the story's declared radius plus its "Beyond the blast radius" list. `app/api.py`,
`pyproject.toml` and `poetry.lock` are untouched (`git diff --stat` empty), and billing and the MCP are untouched.
The MCP exposes no Policy shape (`output_schemas.py` has only `support_included`, on the support tool). So the new
`SchedulingItem` fields reach only the three `/admin/scheduling` responses.

## Spec adherence: AC verdict table

| Criterion | Tests | Code | Verdict |
| --- | --- | --- | --- |
| **AC1** off: none of the four routes, 404, absent from OpenAPI, no setting needed | U1 (route table and OpenAPI of the real app), U1b, U1c | `__init__.py:19–20` | **Partly met.** The routes, the OpenAPI entries and the settings are as stated. The three non-`/user` paths are 404 (probe P1). But **`GET /user/aiUsage` is not a 404 when off**: the public `/user/{pubkey}` answers it as a profile with pubkey `aiUsage`. That is a 200 with an empty graph where Neo4j is up, and a 500 here, where it isn't (P1). U1 checks only route tables (Should-fix 3). |
| **AC2** on needs SoundAI key (non-blank, ASCII), https URL with host, valid caller keys; errors name the variable; keys not in repr | U2, U2b, U2c (6 bad shapes + rotation), U2d | `config.py` `parse_caller_keys`, `_ai_gateway_needs_keys_and_https` | **Met.** P2: neither key is in `openapi.json`. |
| **AC3** Bearer caller key, constant time; else 401 + `WWW-Authenticate: Bearer`, nothing sent, no row | U3 (4 cases incl. an admin JWT), U3b, S2, S5 | `auth.py:73–84` | **Met.** P2 on the real app: no header, `Basic`, and the key with a trailing space are all 401 with `WWW-Authenticate: Bearer`. Mutation m3 (any scheme) fails a test. |
| **AC4** models pass through (status, body, Content-Type, Retry-After); 502 unreachable; no quota | U4 (5 tests) | `router.py:254–262` | **Met.** |
| **AC5** rules, 422 naming the rule, nothing sent, no row | U5 (23 bodies), U5b | `checked`, `_breaks_a_rule` `:111–154` | **Met as written.** A `stream` that isn't the boolean `true` slips past the usage rule (Note 2). |
| **AC6** used = charged settled + reserved in flight in window; uncapped / under_limit / grace; else 429 `ai-token-quota` + Retry-After + detail; limit 0 no Retry-After; 503 `ai-usage-unavailable` on store failure or no Policy | U6, U6b, U6c, U7c (5 real exception types), U7d, I1, I2, I7, S4, S9 | `ai_quota.admit :149–212`, `admission_decision`, `reset_at` | **Met.** P3 on the real stack and ledger: an under-limit call, then a streamed one carrying the reader over, then a `grace` admission, then (grace set to 0) a 429 with `X-Reason: ai-token-quota`, `Retry-After: 86400` and a detail naming the limit, window and reset. The reset time in that detail is naive (Should-fix 1). Mutation m4 (in-flight not counted at its reservation) fails 3 integration tests. |
| **AC7** in_flight row with `max_tokens + ⌈bytes/4⌉`, committed before SoundAI; serialized per reader by advisory lock | U7, U7b, I3 | `admit`, `lock_reader_for_admission_on_db` | **Met.** Mutation m5 (no lock) fails 4 fast tests and I3. P3's rows show reservations of 111 and 125 for `max_tokens` 60: 60 plus a quarter of each body's bytes, rounded up. |
| **AC8** forwarded byte for byte with SoundAI's key only; stream passed through; errors pass with Retry-After; 502 unreachable/undecodable | U8, U8b, U8c (incl. both undecodable cases), S1 | `forward_chat :278–423`, `_answer_whole` | **Met.** |
| **AC9** settled once with reported usage or estimate; statuses; reported usage wins on an early end; 0 for refused/unreachable; settle failure leaves in_flight, logged | U9–U9g, U9e (5 exception types), I4, S3, S8 | `end`, `relay`, `_answer_whole`, `ai_quota.settle`, `settle_usage_on_db` | **Met.** P4 (the real stack, continuous stream, 24 mid-stream disconnects under ASGI 2.3 and 2.4): every run freed the slot, settled exactly once as `left`, and closed upstream. Two test gaps, both verified by mutation: the settle's cancellation shield is unpinned (Should-fix 4), and settle-once is pinned only by an integration test (Note 3). |
| **AC10** at most N calls per process; 429 `ai-gateway-busy` + `Retry-After: 30` before the quota; freed on every ending; 15-min reclaim | U10 (3 tests), S5, S6 | `Slots`, `forward_chat :298–325` | **Met.** P4 covers the "caller leaving" ending through the real middleware stack. Mutation m1 (`_Relayed` without `on_end`) fails 2 tests. |
| **AC11** columns, migration uncapped, admin list/create/PATCH, explicit null window 422 | U11 (in `test_scheduling_crud.py`), I5 | migration, `request_body_schemas.py`, `scheduling_repo.py` | **Met.** Round trip above. |
| **AC12** own usage, envelope, fields, `resets_at` null unless over, matched before `/user/{pubkey}`, 503 on failure | U12, U12b, U12c | `usage.py:152–165`, `usage_summary` | **Met as written**, with two wire-format defects in the answer: `resets_at` has no `Z` (Should-fix 1), and the field is named `tier` against the glossary (Should-fix 2). P2: on the real app with the flag on, `/user/aiUsage` reaches `verify_token` (401 "Missing authentication token"), not the profile. |
| **AC13** admin view, page newest first, raw, bad pubkey 422 | U13, I6 | `usage.py:171–185`, `admin_usage_view` | **Met.** The calls' `started_at` / `ended_at` also lack `Z` (Should-fix 1). |
| **AC14** logs: outcome, caller, model, upstream status, duration, tokens; never a key, text or `user` | U14 | `_log :233–251`, `ai_quota` logs | **Met.** P5 attached a handler to every logger in the process, then made one call through the real stack (`log_requests` included). The gateway line carries all six facts, and no line holds either key, the message text or the `user` pubkey. On the `execute_db_statement` path the broken log (OPEN.md) prints the exception's `repr`, which holds no SQL parameters, so no pubkey (P6). |
| **AC15** trial gone; SoundAI names kept | U15 | deletions, `config.py` | **Met.** P1: `/admin/soundaiTrial/v1/models` is 404. |

No criterion was dropped silently. Edge cases S1–S9 each have a test. Five handle names in the plan don't match the
test names exactly (Harness friction 2), but each has a test under a split or longer name.

## Evidence table

| Claim | Evidence | Result |
| --- | --- | --- |
| Gate green under the approved deviation | gate logs, every exit 0 | 3150 passed / 269 deselected; integration 8 passed |
| Migration reversible; existing Policies uncapped | downgrade/upgrade round trip; `information_schema` and row counts | Holds |
| ORM and migration agree | `compare_metadata` | Holds for `ai_usage` and the two columns |
| Flag off: four routes absent | P1 (`p_off.py`, `p_off_user.py`, real `app.api`) | `/ai/v1/*` and `/admin/aiUsage/{pk}` are 404. **`/user/aiUsage` is answered by `get_user_by_pubkey_data_endpoint`**: a Neo4j query here (a 500), an empty-graph 200 where Neo4j is up (`user_repo.get_user_graph_data` returns `UserGraphData(influence=None, …)` for no node) |
| Flag on: routing, auth, OpenAPI | P2 (`p_on.py` A/B) | 4 paths in OpenAPI; neither key in `openapi.json`; `/user/aiUsage` and `/admin/aiUsage/{pk}` are 401 from `verify_token`; `/admin/aiUsage` and `/admin/aiUsage/` are 404; the gateway's 401s carry `WWW-Authenticate: Bearer` |
| Metering end to end on a real ledger | P3 (`p_db.py`: real `app.api`, real `admit`/`settle`, local PostgreSQL) | Rows `under_limit/answered/50`, `under_limit/answered/70` (stream usage frame), `grace/refused_upstream/0` (SoundAI 503 passed with its `Retry-After`, no `X-Reason`), then a 429 `ai-token-quota` with no row written; `usage_summary` used 120 of 100 with `resets_at` set |
| Mid-stream disconnect through the real stack | P4 (`p_on.py` C): `Endless` upstream, 24 runs, ASGI 2.3 and 2.4, disconnect 1–50 ms after the first chunk, `gc` disabled | 24 of 24: slot freed, settled once (`left`), upstream closed |
| The settle shield matters, and no test pins it | P4b (`p_shield.py`: the same, with a settle that awaits like the real one) on the commit and on mutation m6 | Commit: 24 of 24 settled. **m6 (shield removed): 19 of 24 never settled**, while the fast and integration suites stay green |
| Logs | P5 (`p_on.py` E) | No key, text or `user` in any line; the outcome line is complete |
| `execute_db_statement`'s broken log carries no pubkey | P6 (inline: an `OperationalError` with the pubkey as a parameter) | `Arguments:` prints the `repr`, which has no parameters |
| Wire format of `resets_at` | inline: `GetAiUsageResponse(...).model_dump_json()` | `"resets_at":"2026-12-16T15:58:48"`, with no `Z`. Compare `schemas.py:19–23` (`_instant_wire_format`) and `Instant` (`:42`) |
| Tests bite | Mutations in a scratch copy (`mutate.py`; fast = the three new fast files, integ = the integration file): m1 `_Relayed` without `on_end`: fast 2 failed. m2 settle overwrites a settled row: fast green, **integ 1 failed**. m3 any auth scheme: fast 1 failed. m4 in-flight counted 0: fast green, **integ 3 failed**. m5 no advisory lock: fast 4, integ 1 failed. **m6 settle unshielded: all green** | Five of six caught; m2 and m4 only outside the gate command (Note 3); m6 not at all (Should-fix 4) |
| Observer contract | read `/home/user/nosfabrica/the-nostr-observer` at `3272a3e`: `Writer.kt:248–313` (`chatRequestBody`), `FallbackWriter.kt` (`EndUserField`, `DEFAULT_MAX_OUTPUT_TOKENS` 32,000, `DEFAULT_PARALLELISM` 1), `ObserverRunner.kt:731–755` (the fallback forces `WritingEffort.STANDARD` and doesn't list models), `FrontPageNetwork.jvmAndroid.kt:93–140` | The fallback's body is `model`, `messages`, `stream`, `stream_options.include_usage` when streamed, `max_tokens`, and `user` (the owner's hex pubkey, which is what `get_scheduling_for_pubkey_on_db` takes). All are inside `ALLOWED_FIELDS`. No `reasoning_effort` on that path. Its `Authorization: Bearer` and printable-ASCII key fit AC3's rules. Its 400/422 retry drops `max_tokens` on the third try, which the gateway refuses, as SoundAI did. One ADR premise is off (Note 4). |
| No new dependency | `git diff --stat` on `pyproject.toml`, `poetry.lock` | Empty |

All probe scripts are in `/tmp/claude-0/s/709802474712/scratchpad/probes/` (`p_off.py`, `p_off_user.py`, `p_on.py`,
`p_db.py`, `p_shield.py`), with `mutate.py` and the mutation logs one level up. None makes a network call: SoundAI is
`httpx.MockTransport` at `soundai.invalid`, and the keys are dummies.

## Gate A classification: ratified

**ADR is right, and it names every trigger that is present.** I judged each one myself:

| Trigger | Present? | Reasoning |
| --- | --- | --- |
| A wire format or event shape | **Yes** | `/user/aiUsage`'s body (Brainstorm-UI will read it), the admin view, `SchedulingItem`'s two fields. No Nostr event. |
| An auth/trust default | **Yes** | A new credential type (caller keys) and a new trust: the caller names the reader whose quota is spent. Options A/B/C in the ADR are real alternatives (NIP-98 is a genuine option, deferred for a stated reason). |
| A schema or migration | **Yes** | `ai_usage`, two `scheduling` columns. |
| A new dependency | No | Lock file and `pyproject.toml` untouched. |
| A cross-repo contract | **Yes** | The Observer's `FALLBACK_URL`/`FALLBACK_KEY`, Brainstorm-UI's meter and Policy editor, brainstorm-k8s' variables. All in OPEN.md. |
| Request routing or middleware ordering | **Yes** | `/ai` at the root, `/user/aiUsage` ahead of `/user/{pubkey}`, `/admin/aiUsage` ahead of `/admin`. The off case leaks into routing (Should-fix 3). No middleware change. |
| Response headers or content-type | **Yes** | Four `X-Reason` values; `Retry-After` on the two 429s; SSE passed through (the server's only streaming route, now that the trial's is gone). |
| A value in more than one repo | **Yes** | The variable names and the `X-Reason` values the Observer is to learn. |

The ADR has Options considered for each of its five decisions and a Consequences section, per tapestry's template.
Its status is "Proposed", awaiting the operator's acceptance. One adjacent point for the record: with the flag on,
readers' prompt text and pubkeys go to a third party, now in production rather than on staging only. The ADR states
it, and it is the feature itself.

## Adversarial probes (beyond the test plan)

**Premise errors.**

- *"With `AI_GATEWAY_ENABLED` unset … none of … `GET /user/aiUsage` … exists (404)"* (AC1). The route doesn't
  exist, but the path does: `public_user_router`'s `/{pubkey}` takes it (Should-fix 3). The routers guide records
  this exact trap for `/user/support` and `/user/assistantDutyMenu`. The gateway avoids it only while it is on.
- *`tier` "as the subscription view calls it"* (`schemas.py:1040`). The subscription view calls it `policy`, and its
  docstring says "there is no tier string" (`schemas.py:441–442`, `:490`). CONTEXT.md's **Policy** entry says *Avoid:
  tier (a Tier is a GrapeRank score band)*. `/user/{pubkey}/overview` and `/connections` already put a `tier` (the
  band) in their answers (`schemas.py:248`, `:297`). Should-fix 2.
- *"The Observer … lists `/v1/models` before a print"* (ADR Context). That holds on the own-key path. On the fallback
  path, `ObserverRunner.kt:752–754` builds the listed model from settings and never calls `/models` (Note 4).
- *"A reader can go over their limit by at most one print's worth inside the grace window"* (ADR Consequences).
  This holds for the Observer (one edition a day per reader). It is a time bound, not a count bound: any caller
  naming that reader within 600 s of an `under_limit` row is admitted, limited only by the slot. The ADR's trust
  model (callers name the reader) already covers that.
- *"An unsettled row over-counts until it leaves the window"* (ADR). True, and it is larger than it reads (Note 1).

**Collateral damage outside the diff.**

- *Deployments with the flag off* (production today). Settings load, the route table is unchanged except for
  `/user/aiUsage`'s meaning (Should-fix 3), and the `ai_gateway` router modules are never imported.
- *Staging.* The deploy removes the trial route that staging benchmarks use, and the gateway stays off until ops set
  three variables. That is the OPEN.md row, and worth saying in the PR so the benchmark isn't broken by surprise.
- *`/admin/scheduling`.* Three responses gain two fields, which is additive. The admin UI ignores unknown fields
  unless it validates strictly, which isn't checked here.
- *The database.* The chat route takes no `get_db` session (it improves on the trial's Note 6). `admit` holds one
  pooled connection for a brief transaction, and `settle` holds another after the call. The advisory lock has no
  timeout, but its transaction does no I/O beyond five statements. Collisions of `hashtext` across pubkeys only
  serialize two readers.
- *Tests.* `test_user_ai_usage_is_not_answered_as_a_profile` reloads `app.routers.router`. The full suite stays
  green with it, so no order dependence showed up in this run.

**Error paths.**

| Path | Result |
| --- | --- |
| PostgreSQL down at admission (5 real exception types, plus an engine at a closed port) | 503 `ai-usage-unavailable`, nothing sent, slot freed (U7c, I7) |
| PostgreSQL down at settlement | logged; answer whole; row `in_flight` at its reservation (U9e). Nothing ever settles it later (Note 1) |
| Process killed mid-call (a deploy, an OOM) | the same as above: an orphan `in_flight` row. P3's arithmetic: a 32,000-`max_tokens` call reserves ≥ 32,000 tokens for the whole window. A refusal caused by such a row has `Retry-After` ≈ the window (inline probe: 30 days) |
| Caller gone mid-stream | freed, settled `left`, upstream closed (P4, 24 of 24) |
| Caller gone before the first chunk | `_Relayed`'s `finally` calls `end` (m1 is caught) |
| Caller gone while waiting for headers, or during a non-streamed read | Starlette doesn't cancel the handler: the call completes and settles `answered` with real usage, holding the slot until then. Acceptable: SoundAI bills it anyway |
| Undecodable answer: non-2xx, 2xx non-streamed, 2xx stream, models | 502 / 502 settled `dropped` by estimate / stream ends, `dropped` / 502 (U8c, U9g, U4) |
| Unexpected exception mid-stream | `failed`, by estimate, re-raised (U9g) |
| `stream: 1` or `"true"` | accepted without `include_usage` (inline probe); a lenient server streams without a usage frame, and the call is charged by estimate (Note 2) |
| A configured model name over 100 characters | the reservation insert fails (`String(100)`), so every call is a 503 (Note 6) |

**Security: what can leak, and where.**

- *Both keys.* They are not in `repr`, a settings error, OpenAPI or any log (U2d, P2, P5). SoundAI's key is never
  returned (S1), and the caller key is never forwarded (S1).
- *The `user` pubkey and the text.* They appear in no log line, including `log_requests` and the DB-error path (P5,
  P6). The 422 reasons name rules, except the unknown field *names*, which are the caller's own input.
- *Caller keys over a browser.* CORS is `*` with no credentials. A browser can call `/ai/v1` only with a key in hand,
  so this is not a new exposure.
- *Who may spend.* Any caller-key holder can spend any reader's quota and Brainstorm's money. That is ADR Option A's
  stated cost, with per-caller names in the ledger for audit.

## Things tests can't catch

- [x] No secrets in code or tests. Test keys are dummies, and `env.example` has no values.
- [x] No debug output: no `print`, `breakpoint` or TODO in the new modules (grep). Logging goes through `loggr`.
- [x] Everything is async. The only sync work is JSON parsing.
- [ ] Wire formats a browser will read: Should-fix 1 and 2.
- [ ] The off state as a client sees it: Should-fix 3.
- [x] Removability of the trial: nothing references it outside the records and U15.
- [ ] Real GetSoundAI and the Observer pointed here: M1, after ops (OPEN.md).

## Findings

### Blocking

None.

### Should-fix

1. **`app/schemas/schemas.py:1039, 1058–1059` and `app/services/ai_quota.py:84`: the reset and call times go out as
   naive ISO strings, with no `Z`.**
   - `AiUsageSummary.resets_at` serializes as `"2026-12-16T15:58:48"`, and so do `AiUsageCallItem.started_at` /
     `ended_at`.
   - The repo has `Instant` (`schemas.py:42`) for exactly this. Its comment says that without an explicit `Z`,
     `new Date()` in the browser reads it as local time and shifts it by the viewer's offset.
   - The OPEN.md row asks Brainstorm-UI for a meter showing "used, limit, reset". Built on this, it would show every
     reader outside UTC the wrong reset time.
   - The 429's detail ("Resets at 2026-12-16T15:58:48.127676.") has the same ambiguity, for whoever reads it.
   - **Asked change.** Type those three fields as `Instant`, and append `Z` (or say "UTC") in `QuotaRefused.detail`.
     Pin the `Z` in U12 and U13. It is cheap now and a breaking change once the UI ships.
2. **`app/schemas/schemas.py:1041`: `/user/aiUsage` names the Policy `tier`.**
   - CONTEXT.md, **Policy**: *Avoid: tier (a Tier is a GrapeRank score band)*. The root guide says to read it
     "before naming anything".
   - The same client already reads a `tier` that means the band, from `/user/{pubkey}/overview` and `/connections`.
     The subscription view, which this docstring cites, calls the same thing `policy` and says there is no tier
     string.
   - **Asked change.** Rename it to `policy`, as the subscription view does, before Brainstorm-UI reads it (it's a
     wire format: ADR D7 and `AdminAiUsageView` both change).
3. **`app/routers/ai_gateway/__init__.py:19–20`: with the gateway off, `GET /user/aiUsage` is a profile, not a 404.**
   - Nothing is mounted at `/user/aiUsage`, so the public `/user/{pubkey}` answers it with pubkey `aiUsage` (P1): an
     enveloped 200 with an empty graph wherever Neo4j is up.
   - That is AC1 unmet as written. U1 checks route tables and OpenAPI, not a request.
   - It matters because production runs with the gateway off until ops act, and the UI meter is an OPEN.md follow-up.
     The routers guide warns that Brainstorm-UI reads a wrong-shaped 200 badly (`/assistantDutyMenu`'s note).
   - **Asked change.** Always mount the user read. When the gateway is off, answer a 404 (for example with
     `X-Reason: ai-gateway-off`), or answer the summary itself, since it reads only the ledger and the Policy. Either
     way, add a GET to U1 on the real app that asserts the answer isn't a profile.
4. **`tests/ai_gateway_support.py:146` (`Metering.settle`): the settle's cancellation shield (`router.py:341`) is
   pinned by no test.**
   - The recorder never awaits, so a cancelled caller can't interrupt it.
   - Removing the shield (mutation m6) leaves all 219 fast tests and all 8 integration tests green.
   - Through the real stack, with a settle that awaits as the real one's database I/O does, it then leaves 19 of 24
     mid-stream disconnects unsettled. The row stays `in_flight`, so the reader is charged the reservation for the
     window (P4b). The code as committed is right (24 of 24).
   - **Asked change.** Have the recorder `await asyncio.sleep(0)` before recording, and check that
     `test_slot_is_freed_and_settled_left_when_the_caller_disconnects` then fails on m6. That is AC9's money
     invariant, and a one-line test fix.

### Notes

1. **`app/services/ai_quota.py:215–240` / ADR D5: orphaned `in_flight` rows have no way out.**
   - A failed settlement, or a pod killed mid-call (every deploy during printing hours), leaves a row counted at its
     reservation, which is at least `max_tokens` (32,000 for the Observer), for the whole window (30 days by
     default).
   - A refusal caused by it gets `Retry-After` ≈ the window.
   - No admin route clears it; that takes SQL.
   - "Conservative" is the right direction, but consider a follow-up sweep that settles an `in_flight` row older than
     the slot reclaim plus the read timeout as `failed` at its estimate, or an admin action. An OPEN.md row would do.
2. **`router.py:149`: `stream` that isn't the boolean `true` skips the `include_usage` rule.**
   - `"stream": 1` and `"stream": "true"` are accepted with no `stream_options`. A server that coerces them streams
     with no usage frame, and the call is charged by estimate.
   - **Optional fix.** Refuse a `stream` that isn't a JSON boolean, as `max_tokens` refuses a bool.
3. **Two ledger invariants are pinned only outside the gate command.** "Settled once" (m2) and "in flight counts its
   reservation" (m4) fail only `tests/integration/test_ai_usage_integration.py`, which `poe check_all` deselects. Here
   that file was run by hand. Make sure whoever runs CI or the next story runs it too, or add a fast check on
   `_COUNTED` and on the settle's `WHERE`.
4. **ADR Context: "It lists `/v1/models` before a print".** The Observer's fallback path doesn't
   (`ObserverRunner.kt:752–754`). It is harmless, since `/ai/v1/models` still serves benchmarks. Correct the sentence.
5. **Benchmarks share the Observer's slot.**
   - At the default of one call per process, a bench call through `/ai/v1` makes any print in that window a 429
     `ai-gateway-busy`.
   - The Observer reads that as `FALLBACK_UNAVAILABLE` and waits 15 minutes.
   - It is per AC10. Say it in M1 and in the bench's notes.
6. **`app/db_models/__init__.py` (`AiUsage.model`, `String(100)`) against `AI_GATEWAY_MODELS`, which has no length
   limit.**
   - A configured model name longer than 100 characters makes every admission's insert fail, so every call is a 503.
   - It is an operator error. A length check in the settings validator closes it.

### Harness friction

*(Each becomes an `engineering-team/OPEN.md` row, type `meta`, if the operator agrees.)*

1. **Order of phases.** The process record says implementation began while J1 and J2 were still out, and that J1's
   blinding broke twice (the artifacts were edited mid-judgment, and the process record sat in the story). It records
   this candidly, and each was re-judged to an APPROVE. But the story escalated to Standard phases, and the record
   shows Light's judged gates, not Standard's phase artifacts. The trial's §7 should say which one this book counts
   as.
2. **Plan handles drifted from test names.** Five names in the coverage map aren't the tests' names, for example
   `test_reset_at[…]` against `test_reset_at_one_row` and `test_reset_at_waits_for_enough_rows_to_leave`. J3 item 3
   ("no planned handle silently dropped") passed, but a grep can't confirm it. Update the map, or name tests as
   planned.
3. **Red-first is still not in git.** As in the trial: one commit, with the mutation log only in a scratchpad. This
   review's six mutations stand in for it. Committing the failing tests first, or the mutation summary lines in the
   plan, would make Gate B reproducible later.

## Recommended verdict

**PASS with should-fix.** Every AC but AC1 is met, and AC1 misses only on `/user/aiUsage` (Should-fix 3). The
metering holds where it matters:
- The reservation is committed before SoundAI is called.
- Admissions are serialized per reader.
- Every ending, the caller's leaving included, frees the slot and settles once. This was verified through the real
  middleware stack and a real ledger.
- Metering never fails open.
- No key, text or pubkey reaches a log or an answer.

The ADR classification is ratified, with all seven triggers present named.

The four should-fixes are small:
- Three are on a wire format nobody reads yet (the `Z`, the name `tier`, and the off state of `/user/aiUsage`).
  Fixing them before Brainstorm-UI builds its meter costs minutes, and after, a breaking change.
- One is a one-line test fix that pins the settle's shield.

The six notes are optional or follow-ups.

## Response (implementer, 2026-12-15)

### Should-fix

1. **Done.** `AiUsageSummary.resets_at` and `AiUsageCallItem.started_at` / `ended_at` are `Instant`
   (`app/schemas/schemas.py`), so they go out with a `Z`, and the 429's detail says "Resets at …Z.". The fix also
   turned up a bug: `admin_usage_view` rebuilt the summary through `model_dump()`, which runs the serializer, so the
   admin read would have sent `…+00:00Z`. It now passes the summary's fields as they are (`**dict(summary)`). U6c,
   U12 and U13 assert the `Z`.
2. **Done.** The field is `policy`, in code, tests, the ADR's contract and the story.
3. **Done.** Off, `include_ai_gateway_routers` mounts only a hidden `GET /user/aiUsage` that answers 404, so the
   public `/user/{pubkey}` never sees it. U1 asserts the 404 and that no gateway path is in the OpenAPI document;
   U1b asserts the stub is all that's mounted. Both guides say so.
4. **Done.** `Metering.settle` yields once before it records, as the real one awaits. A new test,
   `test_a_caller_cancelled_mid_stream_is_still_settled`, cancels the task group that consumes the body and asserts
   the row settled `left`, the slot freed and SoundAI's stream closed. It fails on m6.

### Notes

1. **OPEN.md row.** The orphaned `in_flight` rows are recorded there, with the check to watch for (rows older than
   the slot lease) and the two ways out (a sweep, or an admin route). No sweep in this story: the conservative
   direction holds until such a row is seen.
2. **Done.** `stream`, when present, must be a JSON boolean (`router.checked`); U5 has `"true"` and `1`.
3. **Done.** Two fast tests now hold the invariants without PostgreSQL: `test_a_row_in_flight_counts_its_reservation`
   (the `_COUNTED` case) and `test_settle_only_touches_a_row_in_flight` (the settle's `WHERE`). m2 and m4 each fail
   one of them. The plan's new mutation record still asks for the integration file before merging.
4. **Done.** The ADR now says the fallback doesn't list `/v1/models` (only an owner's own key is listed), so the
   gateway's `/models` is for other callers and checks.
5. **Done.** M1 says to run the bench outside printing hours, and the gateway guide says every caller shares the
   slots.
6. **Done.** The settings validator refuses `AI_GATEWAY_MODELS` with no name or a name over 100 characters (U2c);
   `env.example` says so.

### Harness friction

1. **Left for the operator.** Which phases this book counts as is the trial's §7 question; no OPEN.md row without
   the operator's agreement, as the review asks.
2. **Done.** The coverage map names the tests as they are; every `test_…` handle in the plan now matches a test.
3. **Partly.** Still one commit, but the plan now carries a mutation record (the implementer's eight, this review's
   six, and m2/m4 in the fast suite).
