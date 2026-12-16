# Review: Story 2 — Signed-in readers call the AI gateway with their session

**Reviewer:** Claude (acting as Reviewer, independent of the authoring session)
**Date:** 2026-12-15
**Diff:** `git diff 6c4c8b3 eba1020 -- . ':(exclude)engineering-team/reviews'` (HEAD `3cf7986` differs from `eba1020`
only in the process record, which this review did not read)
**Story:** `engineering-team/stories/ai-gateway/2-signed-in-readers-call-the-gateway.md` (ADR classification; Gate A
2026-12-15)
**Test plan:** `engineering-team/stories/ai-gateway/2-signed-in-readers-call-the-gateway.test-plan.md`
**ADR:** `engineering-team/decisions/ai-gateway/0002-signed-in-readers-call-the-gateway.md`
**Profile:** Light (trial), escalated to Standard phases by its triggers; Gate B at full rigor. The story is
security-adjacent and money-adjacent: a browser session now spends SoundAI tokens, so whose quota a call spends, and
how hard the limit holds, are this review's centre. The prose is full depth.

This review was formed from the story, the plan, the ADRs and the code. The implementer's process record and the
commit messages were not read. Red-first order can't be read from git (one implementation commit, `2d69caf`, and a
test fix, `eba1020`). I ran 18 mutations of my own, plus an unmutated baseline (see the Evidence table), and those are the evidence I rely on.

## Quality gates (run by reviewer, not trusted)

The gate is the deviation approved at Gate A: `poe check_all` with the integration tests deselected. The integration
tests need Neo4j, which isn't here (README § How to run the tests). This story adds no integration test and changes no
SQL, so nothing in the integration suite covers it. Poetry env: Python 3.12, FastAPI 0.165.0, Starlette 1.10.0.
Each stage ran in the foreground, with its exit code captured by brace-redirect and nothing piped through `tail`.
Logs are in `/tmp/claude-0/s/709802474712/scratchpad/gateb/`.

| Stage | Command | Result |
| --- | --- | --- |
| black | `{ poetry run poe check_fmt; } > check_fmt.log 2>&1; echo $?` | **exit 0**, 252 files unchanged |
| isort | `poetry run poe check_imports` (same capture) | **exit 0** |
| flake8 | `poetry run poe check_lint` | **exit 0** |
| mypy | `poetry run poe check_types` | **exit 0**, "Success: no issues found in 252 source files", plus the existing `annotation-unchecked` notes in `nostr_event_transferer.py` |
| Fast suite | `{ poetry run pytest ./tests -q -m "not integration" -p no:cacheprovider; } > pytest.log 2>&1; echo $?` | **exit 0: 3249 passed, 269 deselected, 11 warnings in 42.18s.** The Gate-A baseline was 3,166, so this story adds 83 (parametrized cases included). No skip or xfail marker anywhere in the run (`grep -ci "skipped\|xfail"` = 0). The 11 warnings are all in untouched suites (`test_alembic_heads.py`, `test_scorecard_timeouts.py`, `test_user_ids.py`, `test_auth_challenge.py`, `test_billing_repo.py`). |
| The story's fast files alone | `pytest -q -p no:cacheprovider tests/test_ai_gateway_readers.py tests/test_ai_gateway.py tests/test_ai_quota.py tests/test_ai_usage_reads.py` | exit 0, 318 passed in 4.13s |

`git status` was clean after every run, apart from this file. Mutations ran in a scratch copy
(`/tmp/claude-0/s/709802474712/scratchpad/gateb/mut/`), never in the checkout.

## Diff walk (file by file)

- **`app/routers/ai_gateway/reader.py` (new, 172 lines).**
  - `verify_reader_session` calls `keep_capped_body` first. That reads the body under `READER_MAX_BODY_BYTES`
    (2,097,152) and refuses it on a numeric `Content-Length` above the cap, or as soon as the bytes read pass it. It
    then stores the bytes in `request._body`.
  - Next it runs `verify_token(request, auth_token, db)` inside `async with db_session()`. A 5xx `HTTPException` or
    a store error (`SQLAlchemyError`, `OSError`, `asyncio.TimeoutError`) becomes 503 `ai-usage-unavailable`. Each
    is logged by type name only. 401s pass through.
  - The handler reads `request.state.jwt_data.nostr_pubkey` and runs `checked(raw, user_required=False)`. It then
    applies the not-you rule (`body.get("user", pubkey) != pubkey`, `:152`), sets `user`, and re-serializes with
    `ensure_ascii=False, allow_nan=False` (`ValueError` → 422 "the body must be JSON").
  - Then the rate check: the limiter's 429 is re-answered with `X-Reason: ai-reader-rate` and its `Retry-After`, and
    `RedisError`/`OSError` becomes the 503. Last comes `forward_chat(sent, body, caller="reader", reader=pubkey)`.
  - The model list is built from settings, with `max_tokens` = `gateway.MAX_TOKENS`.
- **`app/routers/ai_gateway/router.py`.**
  - `ALLOWED_FIELDS` gains `tools` and `tool_choice`, and `_breaks_a_rule` checks their types (`:189–194`).
  - `user_required` defaults to true, so the service route is unchanged (`:166`).
  - `Slots._held` now maps a token to `(since, reader)`. `take(reader)` (`:86–104`) answers a token or the
    `X-Reason` it refused with, in this order: total slots, then the readers' share, then the per-reader cap. A
    service (`reader=None`) is checked against the total alone.
  - `_busy(reason)` answers `ai-reader-busy` with `Retry-After: 10`. `configured_models()` keeps the configured
    order, and `forward_chat` passes `reader` to `take`. Nothing else in `forward_chat` changes.
- **`app/routers/ai_gateway/__init__.py`.** Readers mount at `/user/ai`, with `Depends(verify_reader_session)`,
  between the service router and `/user/aiUsage`, and only when both switches are on. The reader module is imported
  only then.
- **`app/core/config.py`.**
  - New: `READER_CALLER = "reader"`, refused as a caller-key name in `parse_caller_keys` (`:26`).
  - Four settings: `ai_gateway_readers_enabled`, plus three `gt=0` ints with defaults 1, 1 and 30.
  - Two cross-checks at the top of the existing validator (`:349–355`). Both run before its "off: return" (`:357`),
    so they run with the gateway off too (Note 2).
- **`app/utils/rate_limiting/rate_limiting.py`.** `validate_ai_reader_call_allowed` sits on `_enforce_window`. Its
  key is `rate_limit:ai_reader:<sha256(pubkey)[:32]>` (`:236–238`) and its window 60 s.
- **`app/services/ai_metering.py`.** `_text_in` adds each tool call's `function.name` and `function.arguments`
  (`:74–83`), and skips non-dicts and non-strings.
- **Comments and docs.** `app/routers/router.py` and `app/db_models/__init__.py` change only in comments. So do the
  ADR 0001 Out-of-scope pointer, the five CLAUDE.md files, `env.example` (four variables) and `OPEN.md` (three rows).
- **Tests.**
  - `tests/test_ai_gateway_readers.py` (new, 45 test functions) and `tests/ai_gateway_support.py` (`FakeRedis`, the
    reader paths).
  - `tests/test_ai_gateway.py`: `Slots.take`'s new return type, plus the tool fields and `reader` cases, which the
    readers file holds.
  - `tests/test_ai_quota.py`: R11.

The diff stays inside the declared blast radius plus its "Beyond the blast radius" list. `app/api.py`,
`pyproject.toml`, `poetry.lock` and `alembic/` are untouched (`git diff --stat` empty). Every `test_…` handle the plan
names exists under that name (grep).

## Spec adherence: AC verdict table

| Criterion | Tests | Code | Verdict |
| --- | --- | --- | --- |
| **AC1** off unless both switches; 404 and absent from OpenAPI; `/ai/v1` unchanged; cross-checks; defaults 1/1/30 | R1, R1b, R1c (4 tests, 0 and -1 each) | `__init__.py:45–55`, `config.py:341–355` | **Met.** P1 on the real `app.api` in three modes: off and gateway-only, every reader path (and `/user/ai/v1`, `…/models/`) is a 404 by request, and none is in `openapi()["paths"]`; both on, the two paths are in it. P2: every switch combination; the share check also runs with the gateway off (Note 2). |
| **AC2** `verify_token` sign-in; 401s; store failure 503 `ai-usage-unavailable`; session closed before admission | R2 (6 cases × 2 routes), R2b–R2f | `reader.py:49–72` | **Met.** Live (L1, L3, L3b, L4, L9): JWT and NIP-98 both admit, a wrong NIP-98 payload is a 401, and a session token on `/ai/v1` is a 401. R2e is meaningful: the recorder sees `(opened 1, closed 1)` at `admit`, on a stream. Mutations m8 and m14 (5xx and store errors passed through) are caught. |
| **AC3** `user` absent or yours, else 422; charged and forwarded as you; ledger `caller=reader`; `reader` refused as a key name | R3, R3b, R3c, R3d | `reader.py:149–154`, `config.py:26` | **Met.** Live: another pubkey is 422 "user must be left out, or be you"; upper-case is 422 (the hex rule). L6 and L3 rows: `caller=reader`, pubkey = the signed-in one. m1 (no not-you rule) and m9 (`user` required) are caught. Quota behaviour past the limit: Should-fix 1. |
| **AC4** 2 MiB cap, declared or read; nothing sent; before sign-in | R4 (both modes, at the boundary), R4b | `reader.py:79–102` | **Met.** Live (L5a–d): `Content-Length` 2,097,153 → 413; chunked 3 MiB → 413; over the cap with no auth → 413; exactly 2 MiB with no auth → 401. m4 (cap after sign-in) and m15 (no streaming check) are caught. |
| **AC5** same rules, same function; NaN/Infinity 422 | R5, R5b | `checked(…, user_required=False)` | **Met.** m10 (`allow_nan=True`) is caught. P3: no nesting depth parses but then fails to re-serialize (the parser refuses at 10,000, `dumps` succeeds below it), so `json.dumps` can't raise an uncaught `RecursionError`. |
| **AC6** `tools` / `tool_choice` on both routes, types checked; reader re-serialized, service byte for byte | R6, R6b, R6c, S3 | `router.py:189–194`, `reader.py:156–158` | **Met.** m11 (`ensure_ascii=True`), m12 (no `tools` type check) and m20 (service route re-serialized) are each caught. |
| **AC7** per-reader rate in Redis after 413/401/422; 429 `ai-reader-rate` + `Retry-After`; Redis down 503; no slot, row or SoundAI; model list not counted | R7, R7b, R7c | `reader.py:163–171`, `rate_limiting.py:232–241` | **Met.** Live (L6), at 5 a minute: the 5th counted call is 429 with `X-Reason: ai-reader-rate` and `Retry-After: 49`; 422s didn't count; one Redis key, a 32-hex digest. m6 (raw pubkey as the bucket) and m16 (Redis error → 500) are caught. A 32-character *prefix* of the pubkey is not (m21: Should-fix 2). |
| **AC8** shared slots, readers' share, per-reader cap; `ai-gateway-busy` 30 / `ai-reader-busy` 10; service admitted while readers hold their share; freed on every ending; reclaimed | R8, R8b, R8c, R8d (5 endings + mid-stream + leak), R8e | `router.py:86–104` | **Met.** m2 (no share), m3 (no per-reader cap) and m13 (`reader` not passed) are each caught. With the default settings the share equals the total, so readers can hold the Observer's only slot (Note 1). |
| **AC9** the rest is story 1's `forward_chat` | R9 (3 tests), S2 | `reader.py:172` | **Met as written.** But story 1's grace window now applies to a caller that controls its own timing (Should-fix 1). |
| **AC10** model list from settings, in order, `max_tokens` 32000; no SoundAI, quota or rate | R10, R7c | `reader.py:125–138`, `router.py:117` | **Met.** Live L1 shows the exact shape. |
| **AC11** estimates count tool calls | R11, R11b | `ai_metering.py:74–83` | **Met.** m7 is caught by R11b. |
| **AC12** CORS preflight from any origin, `Authorization`/`Content-Type`, exposes `X-Reason`/`Retry-After`; SSE not gzipped | R12, R12b | `app/api.py` (unchanged) | **Met.** Live L7: the preflight is 200 with `allow-origin *` and the requested headers echoed. L8: a streamed answer with `Accept-Encoding: gzip` comes back `text/event-stream` with no `Content-Encoding`, `X-Reason, Retry-After` exposed. |
| **AC13** docs | R13 + review | `env.example`, five CLAUDE.md | **Met.** One stale line count (Note 7). The OPEN.md UI row leaves out the body contract (Note 6). |
| **AC14** logs `caller=reader`; never the pubkey, a token or text; rate warning by digest | R14 | `router.py` `_log`, `rate_limiting.py:236` | **Met in code.** Live (P5): the server log holds `caller=reader` lines and the bucket digest, and no token or message text. Every occurrence of the pubkey comes from the login routes (`/authChallenge/<pubkey>` access lines, an `auth_service` error), never from the gateway. The test pins "not the whole pubkey", not "a digest" (Should-fix 2). |

No criterion was dropped silently. Every edge case in the story's list has a test, and so do sentinels S1–S4.

## Evidence table

| Claim | Evidence | Result |
| --- | --- | --- |
| Gate green under the approved deviation | gate logs, every exit 0 | 3249 passed / 269 deselected; no skips |
| `request._body` is what NIP-98 and the handler read | Starlette 1.10.0 source (`Request.stream` yields `self._body` when set; `body()` returns it); live L3: a NIP-98 POST whose `payload` tag hashes the body is admitted, and L4 (hash of other bytes) is a 401 | Holds. It is a private attribute, but R4b goes through real Starlette and m4 fails it, so a rename would turn the suite red |
| `get_db` would stay open through a stream (the ADR's premise) | FastAPI 0.165 `Depends(scope=None)` defaults to request scope (exit after the response) | Holds. `scope="function"` would still hold the connection through `admit` and SoundAI's headers, so the chosen design is better |
| Routing against `/user/{pubkey}` | P1 (`probes/p_routes2.py`, `p_openapi.py`: real `app.api`, three modes, by request) | Off and gateway-only: 404 for all seven probes. Both on: 401 from `verify_reader_session`; `POST …/models` and `GET …/chat/completions` are 405; `…/models/` is a 307 to the path. Never a profile |
| Settings in every combination | P2 (`probes/p_settings.py`) | readers without gateway → refused; share > total → refused, **gateway off too**; `reader` key name → refused when on, ignored when off; per-reader above the share → accepted; rate 0 → refused |
| Reader can't spend another's tokens | code: the pubkey comes only from `verify_token` (a JWT's `sub`, or a NIP-98 signature); not-you rule; m1 | Holds. MCP access tokens (`at+jwt`) are refused by `decrypt_jwt_token`; caller keys are 401 here (R2) |
| 2 MiB cap can't be bypassed | live L5a–d; uvicorn refuses a non-ASCII-digit `Content-Length` (P4: 400 before the app) | Holds |
| Slot share can't be bypassed | m2, m3 and m13 caught; a reader has no caller key for `/ai/v1` | Holds per process (replicas multiply it, as the ADR says) |
| The ledger records readers | live: `ai_usage` rows `caller=reader`, the signed-in pubkey, `answered`, charged 800 (the fake's usage), reservation 92–121 (`max_tokens` 50 + ⌈bytes/4⌉ of the re-serialized body) | Holds |
| No pubkey, token or text in logs | live server log (P5), grep for the hex pubkey, the token and the non-ASCII test text | 0 token and 0 text hits; the 10 pubkey hits are all login routes |
| Client gone mid-body | live P6 (raw socket: `Content-Length` 100000, 1000 bytes, close) | Unhandled `starlette.requests.ClientDisconnect`: "Exception in ASGI application" traceback at ERROR, before any sign-in (Note 3) |
| Grace applies to readers | `ai_quota.py:186–193` (grace looked up for any caller), `ai_usage_repo.py:57–69` (no `caller` filter), ADR 0001 `:96–99`, `:199` (bound "one print"), ADR 0002 (no mention of grace) | Holds as read: Should-fix 1 |
| Tests bite | 18 mutations and a baseline in a scratch copy (`gateb/mutate.py`, `mutate2.py`; run with the venv's Python, cwd at the copy): m1 not-you, m2 share, m3 per-reader, m4 cap after sign-in, m6 raw-pubkey bucket, m7 no tool estimate, m8 5xx passthrough, m9 `user` required, m10 `allow_nan`, m11 `ensure_ascii`, m12 no `tools` type, m13 `reader` not passed, m14 store error → 500, m15 no streaming cap, m16 Redis → 500, m19 handler logs the pubkey, m20 service re-serialized: **each fails at least one test**. m0 (no change) passes. **m21 (bucket = the pubkey's first 32 hex) passes everything** | 17 of 18 real mutants caught; m21 is Should-fix 2 |
| No new dependency, no schema change | `git diff --stat` on `pyproject.toml`, `poetry.lock`, `alembic/` | Empty |
| Brainstorm-UI's senders against the gateway's rules | read `/home/user/brainstorm-ui` at `91c6168`: `client/src/services/addModel.ts:133–143`, `client/src/lib/frontPage/writer.ts:344–346` | The chat sends `tools`, `tool_choice: "auto"`, and `max_tokens` only to Anthropic. The writer sends `max_completion_tokens` to OpenAI URLs and nothing when it has no limit. The gateway refuses both shapes (Note 6) |

Probe scripts are in `/tmp/claude-0/s/709802474712/scratchpad/gateb/probes/`. The live ones (`live1.py`–`live3.py`) ran
against the local stack's fake SoundAI and touched only the test reader's own rows and rate bucket. The in-process ones
use `soundai.invalid` and dummy keys. No key, token or nsec is written here.

## Gate A classification: ratified

**ADR is right, and it names every trigger that is present.** I judged each one myself:

| Trigger | Present? | Reasoning |
| --- | --- | --- |
| A wire format or event shape | **Yes** | The `/user/ai/v1/models` answer (`max_tokens` read by Brainstorm-UI), and the reader body's rules (`user` optional, tool fields). No Nostr event. |
| An auth/trust default | **Yes** | A session token, JWT or NIP-98, now spends SoundAI tokens. Its trust is narrower than a caller key's (only its own quota), and that is the point of ADR 0002's "whose tokens" options. |
| A schema or migration | No | `ai_usage.caller` is `String(32)`; `reader` fits. Only a comment changes. |
| A new dependency | No | Lock file and `pyproject.toml` untouched. |
| A cross-repo contract | **Yes** | Brainstorm-UI calls the route and reads its `X-Reason` values; brainstorm-k8s sets four variables. In OPEN.md, with a gap (Note 6). |
| Request routing or middleware ordering | **Yes** | `/user/ai` ahead of `/user/{pubkey}` (P1), and the body read before sign-in, a dependency-ordering decision (D4) with the same character. No middleware change. |
| Response headers or content-type | **Yes** | `X-Reason` `ai-reader-rate` and `ai-reader-busy`; `Retry-After: 10`; 413. |
| A value in more than one repo | **Yes** | The variable names, the `X-Reason` values, `max_tokens` 32000. |

ADR 0002 has Options considered for each of its four questions and a Consequences section, per tapestry's template.
One decision it never makes is whether ADR 0001's grace window applies to readers (Should-fix 1). That is a gap in a
decision the ADR already covers ("how a reader is admitted"), not a missed trigger.

## Adversarial probes (beyond the test plan)

**Premise errors.**

- *ADR 0001: "the overshoot is bounded by one print"* (`:96–99`, `:199`). That premise held because the only caller
  was the Observer, which prints once a day per reader. ADR 0002 adds a caller that decides its own timing and
  doesn't revisit it. A reader who is just under the limit gets one `under_limit` admission, and then every call for
  600 s is admitted as `grace`. The only bounds left are the rate (30 a minute) and the per-reader cap (1 per
  process). That makes the overshoot a matter of how hard the reader works the chat for ten minutes, not one print.
  See Should-fix 1.
- *Story background: "the limits that keep readers from crowding out the Observer".* At the defaults
  (`MAX_CONCURRENT_CALLS` 1, `MAX_READER_CALLS` 1) they don't. ADR 0002's Consequences say so, and the OPEN.md row
  says only "at least the readers' share" (Note 1).
- *"`request._body`, where Starlette's `body()` caches them".* True on the locked Starlette 1.10.0, and pinned by R4b
  through real Starlette.
- *"`verify_token` … its session would stay open … for the whole call".* True (FastAPI 0.165, request scope by
  default).
- *"The public router's `/{pubkey}` patterns have one or two segments and never match `/user/ai/v1/…`".* True by
  request on the real app (P1). `/user/ai/v1` (two segments) is a 404, not a profile.
- *ADR Context: the Assistant's chat "sends `tools` and `tool_choice: "auto"`".* True (`addModel.ts:136–141`). It
  also sends no `max_tokens` to a non-Anthropic host, which D5 requires (Note 6).

**Collateral damage outside the diff.**

- *Deployments with readers off* (every deployment today): the route table and the OpenAPI document are unchanged
  (P1), and `reader.py` is never imported.
- *Deployments with the gateway off:* settings load, except one that sets `AI_GATEWAY_MAX_READER_CALLS` above
  `AI_GATEWAY_MAX_CONCURRENT_CALLS`, which now fails to boot (Note 2).
- *The service route `/ai/v1`:* same bytes forwarded (m20 caught), and `reader` is refused as a key name. The tool
  fields are newly accepted, and the Observer doesn't send them. `Slots.take`'s return type changed (`None` → `str`).
  Its only callers are `forward_chat` and tests, all updated (grep).
- *The Observer:* it now shares the slots with readers. A busy refusal makes it wait 15 minutes (Note 1).
- *Redis:* one new key family, a 60 s TTL each. `_enforce_window`'s non-atomic `INCR`/`EXPIRE` is shared, and is
  newly reader-facing (Note 5).
- *PostgreSQL:* the sign-in check's session is closed before the handler (R2e). With a JWT whose session version is
  cached, it never takes a connection, since the session connects lazily. On a 401 raised inside it, `db_session`
  rolls back and closes (`database.py:49–62`).

**Error paths.**

| Path | Result |
| --- | --- |
| `verify_token` raises 401 inside `db_session()` | rolled back, closed, 401 passed through (code; R2) |
| PostgreSQL down at sign-in (5 real exception types, a repo's 500) | 503 `ai-usage-unavailable`, nothing sent (R2d; m8, m14) |
| Redis down at sign-in (session-version cache) | falls back to PostgreSQL, admitted (R2f) |
| Redis down at the rate check (`ConnectionError`, `OSError`) | 503 `ai-usage-unavailable`, nothing sent, no slot (R7b; m16) |
| Redis fails between `INCR` and `EXPIRE` | a counter with no TTL; past 30, every call is 429 with `Retry-After: 60` until the key is deleted (Note 5) |
| Client gone while the body is read (before sign-in) | unhandled `ClientDisconnect`, ERROR traceback (P6, Note 3) |
| Body nested deep enough to break the parser | 422 "the body must be JSON" (story 1's `RecursionError` catch); `dumps` never fails where `loads` succeeded (P3) |
| A Content-Length that `isdigit()` but isn't ASCII | uvicorn answers 400 before the app (P4) |
| Two tabs, one reader | the second is `ai-reader-busy`; admitted once the first ends, on any ending (R8, R8d) |

**Security: what can leak, and who can spend.**

- *Whose tokens:* only the signed-in pubkey's. There is no path from the body, a header or another credential to
  another reader's quota (Evidence). NIP-98 events can be replayed inside their 60 s window. That is unchanged
  (`nip98.py`), and a replay spends only the signer's tokens.
- *The pubkey in logs:* never in a gateway line (P5). The rate bucket's digest is an unsalted SHA-256 of a public
  value, so anyone who can read the logs can match it by hashing known pubkeys (Note 4).
- *Tokens:* never logged; the 401 details name no token.
- *Unauthenticated work:* anyone can make the server read up to 2 MiB before sign-in. That is by design (D4, a 413
  before a 401). It is the same order of work FastAPI does for any body-param route, and it is where Note 3's
  traceback comes from.
- *Third party:* each reader's prompts and pubkey go to GetSoundAI. ADR 0002 says so and that Brainstorm-UI must
  notify, which is the feature itself.

## Things tests can't catch

- [x] No secrets in code or tests. Test keys are dummies; `env.example` has no values.
- [x] No debug output: no `print`, `breakpoint` or TODO in the new module (grep). Logging goes through `loggr`.
- [x] Everything is async; the only sync work is JSON parsing and re-serializing.
- [ ] How hard the limit holds for a caller who controls timing: Should-fix 1.
- [ ] Whether SoundAI's model takes tool calls, and a real browser streaming from Brainstorm-UI's origin: M1, M2
  (OPEN.md).
- [ ] Brainstorm-UI's request bodies against the gateway's rules: Note 6.

## Findings

### Blocking

None.

### Should-fix

1. **`app/services/ai_quota.py:186–193` with `app/repos/ai_usage_repo.py:57–69`: story 1's grace window applies to
   readers, so a reader's limit is soft by ten minutes of their own calls each time they cross it.**
   - `admit` looks up "an `under_limit` admission for this pubkey in the last 600 s" for every caller. The query has
     no `caller` filter, and `admission_decision` never sees the caller.
   - ADR 0001 accepted the overshoot as "bounded by one print", because its only caller was the Observer (`:96–99`,
     `:199`). ADR 0002 makes the reader a caller and doesn't mention grace.
   - *Failure scenario.* A Policy has a 200,000-token limit, and a reader has used 199,000.
     - Their next chat call is admitted `under_limit`.
     - For the next 600 s every call is admitted `grace`.
     - Each call may ask for `max_tokens` 32,000 and send a prompt up to the model's context.
     - The rate allows 30 calls a minute, and the per-reader cap allows one at a time per replica.
     - Ten minutes of back-to-back 32,000-token answers is several times the monthly limit.
     - It is all recorded honestly in the ledger, and none of it is refused.
   - It needs no malice: a reader working in the chat crosses the limit mid-conversation, and gets ten more minutes
     each time. In the rolling window, the limit opens again each time their usage dips back under it.
   - It also crosses callers. A reader's chat call admitted under the limit opens grace for the Observer's print, and
     the reverse.
   - AC9 is met as written ("admitted against their quota … exactly as a service's"). The defect is in the design
     premise, and it is the money invariant this story exists to keep.
   - **Asked change, before `AI_GATEWAY_READERS_ENABLED` is turned on anywhere.** Give `reader` calls no grace (in
     `admit`, skip the lookup when `caller == READER_CALLER`), or count only the same caller's `under_limit` rows.
     Add a fast test: a reader over the limit within 600 s of an `under_limit` row is refused. Or, if the operator
     wants a soft limit for chat, write it into ADR 0002 as a decision with its bound. Either way, one line in D6.
2. **`tests/test_ai_gateway_readers.py:585–586` (R7): the rate bucket's name is pinned only as "not the whole
   pubkey".**
   - AC14 and D6 say the bucket is named by a digest. The plan's R7 says "the rate key is the pubkey's digest".
   - The test asserts `READER not in key`, and R14 asserts the full pubkey is in no log line.
   - Mutation m21 changes the bucket to the pubkey's first 32 hex characters, which identifies a person as well as
     the whole key does. It passes all 287 tests in the story's files, so a regression would log that half-pubkey on
     every rate refusal unnoticed.
   - **Asked change.** Assert
     `key == "rate_limit:ai_reader:" + hashlib.sha256(READER.encode()).hexdigest()[:32]`, and in R14 that no
     32-character slice of READER is logged. Check that m21 then fails.

### Notes

1. **Defaults let readers hold the Observer's only slot.**
   - At `AI_GATEWAY_MAX_CONCURRENT_CALLS` 1 and `AI_GATEWAY_MAX_READER_CALLS` 1, one reader's chat (up to the
     30-minute deadline) makes every print in that window a 429 `ai-gateway-busy`, and the Observer then waits 15
     minutes.
   - ADR 0002's Consequences state it. The OPEN.md row says the total "must be at least the readers' share".
   - Say "above the readers' share, if the Observer must keep a slot". `gt=0` makes a share below 1 impossible, so
     with one SoundAI slot, readers and the Observer always contend.
2. **`app/core/config.py:351`: the share check runs with the gateway off.**
   - It sits before story 1's "Checked only when on" return (`:357`), so a deployment with no gateway that sets
     `AI_GATEWAY_MAX_READER_CALLS=2` fails to boot (P2).
   - It is harmless at the defaults. Moving the check after the off return keeps story 1's rule.
   - A per-reader cap above the share is accepted silently: the share wins. Harmless, but the check is one line if
     wanted.
3. **`app/routers/ai_gateway/reader.py:97–101`: a client leaving mid-body is an unhandled `ClientDisconnect`.**
   - Live (P6), it logs "Exception in ASGI application" with a full traceback at ERROR, and it happens before sign-in,
     so anyone can cause it.
   - FastAPI's own body parameters turn the same failure into a 400. A mobile reader whose send is cut off makes the
     same traceback.
   - Catch `ClientDisconnect` in `_capped_body` and answer a 400 (nobody reads it), or log one line at INFO.
4. **`app/utils/rate_limiting/rate_limiting.py:236`: the digest is linkable.**
   - It is an unsalted SHA-256 of a public key. The same log holds `/authChallenge/<pubkey>` access lines, so one
     `sha256` over them puts a name on every `ai_reader` bucket.
   - It keeps the pubkey out of a grep, not out of reach.
   - If D2 means "logs don't identify the reader", key the digest (an HMAC with a server secret). If it means "no
     pubkey in plain text", say so in D2.
5. **`app/utils/rate_limiting/rate_limiting.py:30–32` (pre-existing, newly reader-facing): `INCR` then `EXPIRE` is
   not atomic.**
   - If Redis fails between them, the counter has no TTL. Past the limit, `ttl` is -1, so `Retry-After` is 60
     forever, and that reader's AI is refused until someone deletes the key.
   - This is shared by every limiter. Here a reader would see it as "AI broken for me".
   - `SET key 0 EX window NX` before `INCR`, or a small Lua script, closes it for all limiters; an OPEN.md row would
     do.
6. **Brainstorm-UI's bodies don't meet the gateway's rules yet, and the OPEN.md row doesn't say so.**
   - The Assistant's chat (`client/src/services/addModel.ts:133–143`) sends `max_tokens` only to Anthropic. The
     writer (`client/src/lib/frontPage/writer.ts:345–346`) sends `max_completion_tokens` to OpenAI URLs and nothing
     when it has no limit.
   - The gateway answers each with a 422 (`max_tokens` required; unknown field). D5 states the rule.
   - Add to the UI row: every call sends `max_tokens` 1..32,000 (the model list's `max_tokens`), and a stream sends
     `stream_options.include_usage: true`.
7. **`app/services/CLAUDE.md:57`**: `ai_metering.py`'s row says 168 lines; it is 182.

### Harness friction

*(Each becomes an `engineering-team/OPEN.md` row, type `meta`, if the operator agrees.)*

1. **A planned assertion can shrink without J3 seeing it.** R7's coverage line promises "the rate key is the pubkey's
   digest", but the test asserts something weaker (Should-fix 2). J3 item 3 checks that each handle exists, not that
   its assertion matches the plan's words. A reviewer's mutation is what caught it.
2. **Mutation runs in a scratch copy must not use `poetry run --directory <repo>`.** That command changes the working
   directory to the checkout, so `app` is imported from the real tree and every mutant "survives". My first pass
   showed 15 of 15 surviving. Use the venv's Python with the working directory at the copy, and check
   `app.__file__`. Worth a line in the review template's mutation guidance.

## Recommended verdict

**PASS with should-fix.** Every AC is met as written, and the implementation is careful where the story is
security-critical:
- a session spends only its own pubkey's tokens;
- the cap comes before a NIP-98 hash, and both read the same bytes (verified on the installed Starlette and live);
- no database connection is held through a call;
- the readers' share and the per-reader cap hold;
- no pubkey, token or text reaches a gateway log line.

17 of 18 real mutations are caught. The ADR classification is ratified, with all six triggers present named.

Should-fix 1 isn't a coding error: AC9 asked for story 1's admission, and got it. But story 1's grace bound rested on
a trusted, once-a-day caller, and this story adds a caller that sets its own pace. It should be decided, in code or in
ADR 0002, before readers are turned on (they are off by default, so nothing ships uncapped meanwhile). Should-fix 2 is
a test assertion. The seven notes are small or follow-ups.

## Response (implementer, 2026-12-15)

### Should-fix

1. **Fixed (ADR 0002 D9, AC15, R15).** `admit` reads no grace for caller `reader`, and the grace lookup
   (`has_under_limit_admission_since_on_db`) now takes the caller, so a service's grace is opened only by its own
   `under_limit` rows for that reader. A reader past their limit is refused at once; the Observer's print keeps its
   grace. Tests: `test_a_reader_past_the_limit_gets_no_grace` (no grace lookup, no insert, `QuotaRefused`), the grace
   test now asserts the lookup is for the same caller, and the lookup's SQL is asserted to name the caller. Mutants
   "reader gets grace" and "grace across callers" are both killed. The integration test's grace case uses one caller
   (`observer`) throughout; `tests/integration/test_ai_usage_integration.py` run on the local stack's PostgreSQL 16
   (`DB_URL` pointed at it): 8 passed, so the new `caller` filter holds in real SQL.
2. **Fixed.** R7 asserts the exact key, `rate_limit:ai_reader:` + `sha256(pubkey)[:32]`; the "pubkey prefix" mutant
   is killed.

### Notes

1. **Fixed in OPEN.md and ADR 0002's Consequences:** the total must be *above* the readers' share.
2. **Fixed.** The share check runs only with readers on; R1c also asserts that a deployment with readers off boots
   with a share above the total. Mutant killed.
3. **Fixed.** A `ClientDisconnect` while the body is read is a quiet 400 (no traceback); a unit test drives
   `keep_capped_body` with a stream that hangs up. Mutant killed.
4. **Accepted as is.** The pubkey is public, and the same log already names it on the login lines (outside this
   story). The digest keeps it out of the gateway's own lines, which is what D2 and D6 ask; a keyed digest would add a
   secret's rotation to a rate bucket for no gain in what a log reader can link.
5. **Recorded in OPEN.md** (pre-existing; the fix is in `_enforce_window`, outside this story's radius).
6. **Recorded in OPEN.md**, on the Brainstorm-UI row: its requests must change (`max_tokens` for every model, no
   `max_completion_tokens`) when the UI half is built.
7. **Fixed**, with `ai_quota.py`'s count (309).

### Harness friction

Both kept for the trial's process findings. (1) is real: J3 matched handles to test names, not assertions to the
plan's wording. (2) is the reviewer's own and is noted in the process record.

Gate after the fixes: black, isort, flake8, mypy exit 0; 3251 passed, 269 deselected.

## Verdict (human, 2026-12-15)

Accepted: PASS, with the should-fix items answered above.
