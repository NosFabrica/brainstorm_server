# ADR 0001: A metered gateway to SoundAI, with token limits on the Policy

**Status:** Proposed (for David to accept; the Gate B reviewer ratifies the classification)
**Date:** 2026-12-15
**Story:** [`stories/ai-gateway/1-metered-soundai-gateway.md`](../../stories/ai-gateway/1-metered-soundai-gateway.md)

## Context

Brainstorm pays GetSoundAI for its own model (`brainstorm-observer`, an OpenAI-compatible server). The model's one
production caller is the Observer service (NosFabrica/the-nostr-observer, `service/README.md` § Brainstorm's
fallback writer, as of `3272a3e`): for a reader with no AI model of their own it prints that reader's daily Observer
with SoundAI, calling it directly with the deployment's `FALLBACK_URL`/`FALLBACK_KEY` and OpenAI's `user` field set to
the reader's pubkey (its `EndUserField` interceptor). It is limited to one edition a day per reader, and
`FALLBACK_PARALLELISM` calls at once. Its writer already asks for `stream_options.include_usage` on every streamed
call and reads the `usage` frame (`generator/…/frontpage/Writer.kt`). Its fallback doesn't list `/v1/models` (its model
is `FALLBACK_MODEL`; only an owner's own key is listed before a print), so the gateway's `/models` is for other
callers and checks. A failure
before the first answer spends nothing on its side: it forgets the run and tries again 15 minutes later
(`FALLBACK_UNAVAILABLE`).

Nothing counts what each reader spends, and nothing ties it to what they pay for. On this server, a plan grants a
Policy (`billing_plan.scheduling_id` → `scheduling`; "entitlement is the scheduling assignment",
`app/services/CLAUDE.md`), admins can comp or move anyone, and the Policy already carries per-plan features
(`support_included`, ADR 0003; `manual_quota_limit` / `manual_quota_window_seconds`, enforced by
`app/services/manual_quota.py`). A staging-only, admin-only pass-through to SoundAI exists (story
`soundai-trial/1`, PR #199) for benchmarking.

Gate A (2026-12-15) approved the gateway approach, a service key for callers, a rolling window per Policy, and
replacing the trial. The change trips these Light-profile triggers: a schema and migration (`ai_usage`, two
`scheduling` columns); an auth default (a new way for a service to authenticate, caller keys); a cross-repo contract
(the Observer's `FALLBACK_URL` points here; Brainstorm-UI reads `/user/aiUsage` and edits the Policy's fields);
response headers (`X-Reason: ai-token-quota`, `ai-gateway-busy`, `ai-usage-unavailable`, `soundai-unreachable`);
request routing (`/ai` at the root, `/user/aiUsage` ahead of `/user/{pubkey}`, `/admin/aiUsage` ahead of `/admin`); a
wire format (`/user/aiUsage`'s answer, which Brainstorm-UI reads); values that exist in more than one repo (the
`SOUNDAI_*` and `AI_GATEWAY_*` names brainstorm-k8s sets, the `X-Reason` values the Observer may learn to read).

## Options considered

### Where calls are counted and limited

**Option A — this server is the gateway** *(chosen)*. The Observer's `FALLBACK_URL` becomes
`https://<api host>/ai/v1`; this server checks the reader's quota, forwards to SoundAI with the key only it holds, and
records what the call cost. *Pro:* plans, Policies and admin overrides already live here, so the limit is read where
it is defined; one ledger whatever the caller; SoundAI's key and IP allowlist move to one place; the Observer changes
configuration only. *Con:* a long stream runs through one more hop, and printing now depends on this server being up.

**Option B — the Observer meters itself**, reading the reader's Policy through new grants on this server's database
(as it already reads four `brainstorm_nsec` columns). *Pro:* no extra hop. *Con:* the limit's meaning is split across
two codebases (Kotlin and Python must agree on windows, grace and estimates), the schema grant becomes a contract on
`scheduling` and `brainstorm_nsec.scheduling_id`, and any second caller (a benchmark, the MCP, the UI) must repeat it.

**Option C — SoundAI enforces per-user limits.** GetSoundAI's rules (story `soundai-trial/1` § Background) require
the `user` field but offer no per-user budget we can set, and the plans would then be configured in a vendor's
console instead of next to billing. Not available, and wrong place if it were.

### How a caller authenticates

**Option A — named caller keys in settings** *(chosen)*: `AI_GATEWAY_CALLER_KEYS="observer:<key>,bench:<key>"`, a
Bearer token compared in constant time; the name goes in the ledger. *Pro:* the Observer only sets `FALLBACK_KEY`;
two keys under one name make rotation a two-step deploy without 401s; a benchmark gets its own key. *Con:* the caller
is trusted to name the right `user`, exactly as SoundAI's key is trusted today; a leaked key spends readers' quotas
(and Brainstorm's money) until rotated.

**Option B — NIP-98, signed by the reader's Assistant.** The Observer holds each reader's Assistant key, so each call
could be signed by it and the server would check that the signer is the `user`'s Assistant. *Pro:* binds every spend
to the reader cryptographically; no shared secret. *Con:* an Observer code change in its OkHttp stack (and its
`/models` call), a per-call event and signature, and a lookup per call; nothing but the Observer could call it.
Deferred: worth it if a second, less trusted caller appears.

**Option C — an admin JWT, as the trial.** Ties a service to a person's session, which expires; refused.

### Where the limit is defined

**Option A — two columns on the Policy** *(chosen)*: `ai_token_limit` (nullable; null = uncapped, 0 = no AI) and
`ai_token_window_seconds` (default 30 days), rolling, the shape of the manual quota. *Pro:* a plan's limit follows its
Policy, so billing grants, lapses, admin comps and bulk moves need no new code; the default Policy is the free tier's.
*Con:* two plans that share a Policy share a limit (they already share every other feature).

**Option B — a table keyed by billing plan.** Lets monthly and yearly plans of one Policy differ, but a comped or
admin-assigned user has no plan, so a second resolution path would be needed; rejected.

**Option C — calendar month (UTC).** Easier to say on a pricing page; a burst at month's end refills at once, and it
differs from the manual quota. Rejected at Gate A.

### How usage is stored

**Option A — a Postgres ledger, one row per call** *(chosen)*, summed over the window on each admission (index
`(pubkey, started_at)`). *Pro:* durable, auditable, what an admin and a reader are shown; a reader makes a handful of
calls a day, so the sum is cheap. *Con:* a write before and after every call.

**Option B — Redis counters per window.** Fast, but volatile (a flush forgives everyone), approximate for a rolling
window, and no per-call record to show or audit. Rejected.

### When a call is admitted

**Option A — under the limit, or inside a print already under way** *(chosen)*. Admit while `used < limit`; past it,
admit only within `AI_QUOTA_GRACE_SECONDS` (600) of the reader's last `under_limit` admission. A print (a plan call,
the page, up to three repairs, at most 438 s on the Observer's side) is never stopped halfway, and the overshoot is
bounded by what the caller sends within the grace window: one print for the Observer (see Consequences). **Option B — strict**: admit only if `used + reservation ≤ limit`. A 32,000-token maximum with a
small actual answer would be refused with most of the quota left, and a print could stop between its calls, wasting
what it had already spent. Rejected.

## Decisions

### D1 — Routes, and how they are mounted

`GET /ai/v1/models` and `POST /ai/v1/chat/completions` (OpenAI's paths under `/ai/v1`, so a client takes
`https://<host>/ai/v1` as its root), `GET /user/aiUsage`, `GET /admin/aiUsage/{pubkey}`. All four only when
`AI_GATEWAY_ENABLED`, by `include_ai_gateway_routers` at the trial's old place in `app/routers/router.py`: before
`admin_router`, as `/admin/billing` is (the more specific prefix registered first, with its own admin dependencies),
and before `public_user_router` (whose `/{pubkey}` would answer `/user/aiUsage` as a profile). `/ai/v1` answers SoundAI's own
shapes, unwrapped (the trial's pass-through exception); `/user/aiUsage` uses the success envelope and
`/admin/aiUsage/{pubkey}` answers its raw shape, as the admin surface does (routers guide).

### D2 — Caller keys

`AI_GATEWAY_CALLER_KEYS`: comma-separated `name:key`; name `[a-z0-9-]{1,32}`; key 32–256 printable ASCII, no `,`, `:`
or space; a key may not appear twice; the same name may (rotation). `verify_ai_caller` reads `Authorization: Bearer`,
compares against every key with `hmac.compare_digest` (no early exit), and sets `request.state.ai_caller` to the
name. Failure is 401 with `WWW-Authenticate: Bearer` and a fixed detail. The gateway accepts no JWT and no NIP-98.

### D3 — The request rules

The trial's checks (SoundAI's rules) stand, with one added for metering: `stream: true` needs
`stream_options.include_usage: true`. The body is still forwarded byte for byte: the server never rewrites a request
to get its numbers. The Observer already sends it.

### D4 — The Policy's columns and the window

`scheduling.ai_token_limit INTEGER NULL`, `scheduling.ai_token_window_seconds INTEGER NOT NULL DEFAULT 2592000`. The
migration leaves every existing Policy uncapped, so deploying it changes nothing until an admin sets a limit. Tokens
counted are prompt plus completion: what SoundAI bills for. The admin's `PATCH` refuses an explicit `null` window with a 422
rather than letting the NOT NULL column answer a 500.

### D5 — The ledger: reserve, then settle

`ai_usage`: `id`, `pubkey`, `caller`, `model`, `admission` (`uncapped`|`under_limit`|`grace`), `status`
(`in_flight`|`answered`|`cut_short`|`dropped`|`left`|`failed`|`refused_upstream`|`unreachable`), `reserved_tokens`,
`prompt_tokens`, `completion_tokens`, `charged_tokens`, `estimated`, `upstream_status`, `started_at`, `ended_at`
(naive UTC, as every new column), index `(pubkey, started_at)`. No foreign key: a reader is a pubkey, with or without
a `brainstorm_nsec` row.

- **Admit** (`ai_quota.admit`), in its own `db_session()`: take `pg_advisory_xact_lock` on the pubkey, resolve the
  Policy, sum `used`, decide, insert the `in_flight` row with `reserved_tokens = max_tokens + ⌈body bytes / 4⌉`, and
  commit before SoundAI is called. In-flight rows count at their reservation.
- **Settle** (`ai_quota.settle`), in its own `db_session()`, once, when the call ends: SoundAI's reported usage when it
  came (`charged_tokens = prompt + completion`), else an estimate (`⌈body bytes / 4⌉ + ⌈answer text seen / 4⌉`,
  `estimated = true`); 0 for a call SoundAI refused or that never reached it. Shielded from cancellation. A settle that
  fails leaves the row `in_flight`, counted at its reservation for the rest of the window: conservative, and the
  admin view shows it.

This commits outside `get_db`, the services guide's declared exception, for the webhook's reason (the reservation
must be durable before the money is spent) and because settlement happens after the response.

### D6 — Refusals and their headers

| Situation | Answer |
|---|---|
| No or wrong caller key | 401, `WWW-Authenticate: Bearer` |
| A rule broken | 422, detail naming the rule |
| All `AI_GATEWAY_MAX_CONCURRENT_CALLS` slots in use | 429, `Retry-After: 30`, `X-Reason: ai-gateway-busy` |
| Over the limit, no grace | 429, `Retry-After: <seconds to reset>`, `X-Reason: ai-token-quota` |
| The quota can't be read or the reservation written (database down), or no Policy resolves | 503, `X-Reason: ai-usage-unavailable`; nothing sent (never fails open). The reads (D7) answer the same |
| SoundAI unreachable, or its answer won't decode | 502, `X-Reason: soundai-unreachable` |
| SoundAI's own error | its status, body, `Content-Type`, `Retry-After`; no `X-Reason` |

The slot is checked before the quota, so a busy refusal reads no database. The Observer reads any of these before an
answer as `FALLBACK_UNAVAILABLE`: nothing spent, tried again 15 minutes later.

### D7 — The reads

`GET /user/aiUsage`: `{used_tokens, limit_tokens, window_seconds, resets_at, policy}` for the caller's own pubkey.
`resets_at` is null unless `used ≥ limit`; then it is the earliest time at which the rows still in the window sum
below the limit (the start of the oldest row whose expiry gets there, plus the window). `GET /admin/aiUsage/{pubkey}`:
the same summary plus `pubkey` and `calls`, a page of the reader's rows, newest first. Both answer 503 with
`X-Reason: ai-usage-unavailable` when the Policy or the ledger can't be read, as admission does (D6).

A reader for whom no Policy resolves (no assignment and no default, which the admin refuses to leave the estate
without) is refused by admission and by both reads with that 503: nothing says what they may spend, and metering
never fails open. (The manual quota lets such a call through; it spends no money.)

### D8 — The trial is replaced

`app/routers/soundai_trial/`, its test and the `SOUNDAI_TRIAL_*` settings are deleted. `SOUNDAI_BASE_URL` and
`SOUNDAI_OBSERVER_KEY` keep their names and meaning. Benchmarks call `/ai/v1` with a caller key of their own, and are
metered like anyone (on the `user` they name).

## Consequences

- Every SoundAI token Brainstorm pays for is attributable to a reader, a caller and a model, and limited by the plan
  the reader is on. Setting a plan's allowance is an edit to its Policy in the admin.
- The Observer's fallback printing depends on this server's availability and adds one hop to each stream. A quota
  refusal reaches the Observer as an ordinary pre-answer failure, so it retries every 15 minutes until the occurrence
  ends. Each retry costs two refused requests, not one: the Observer reads a failed plan call (429 as `RATE_LIMITED`,
  502/503 as `HTTP`) as "no plan" and goes on to the page call (`FrontPagePress.kt`, `FrontPageNetwork.kt`), which is
  refused too; the same holds for `ai-gateway-busy` and `ai-usage-unavailable`. Cheap (neither reaches SoundAI or
  writes a row) but noisy; teaching it `X-Reason: ai-token-quota` is an Observer follow-up.
- Reported usage is SoundAI's word; estimates (≈ 4 bytes a token) are marked `estimated`. Past their limit, a reader
  can be charged for whatever one caller sends for them within `AI_QUOTA_GRACE_SECONDS` of that caller's last
  `under_limit` admission for them (grace is per caller, and never for a reader's own calls: ADR 0002 D9). A grace
  admission doesn't renew the window, so the bound is the calls one caller makes in 600 s, not "one print": for the
  Observer, whose print takes at most 438 s, that is one print, but nothing in the gateway caps a service's calls
  to a print's (audit, 2026-12-15). An unsettled row over-counts until it leaves the window.
- Concurrency is per process: with several replicas the total is replicas × `AI_GATEWAY_MAX_CONCURRENT_CALLS`, while
  the quota (in Postgres) holds across replicas.
- A whole call has 30 minutes, admission to the answer's last byte; the client's own timeouts are only between bytes.
  An answer slower than that (32,000 tokens under about 18 a second) ends cut off and is charged by estimate. The
  leaked-slot reclaim is 35 minutes, so it never takes a live call's slot (the audit of 2026-12-15).
- Ops, outside this repo: brainstorm-k8s sets `AI_GATEWAY_ENABLED`, `AI_GATEWAY_CALLER_KEYS` (a Secret) and drops
  `SOUNDAI_TRIAL_ENABLED`; GetSoundAI allowlists the API's egress address in each environment; the Observer's
  `FALLBACK_URL` becomes `https://<api host>/ai/v1` and `FALLBACK_KEY` its caller key. Brainstorm-UI shows
  `/user/aiUsage` and the two Policy fields.
- Retention: rows are kept; a reader makes a few a day. A prune past the longest window is a follow-up if it matters.

## Out of scope

Signed-in readers calling the gateway themselves (JWT/NIP-98 callers; since decided in
[ADR 0002](0002-signed-in-readers-call-the-gateway.md)); per-caller rate limits; pricing tokens in
money; NIP-98 caller authentication (Options, above); pruning the ledger; the Observer's and the UI's changes.
