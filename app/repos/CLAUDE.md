# app/repos

Data-access layer. Every DB read/write goes through here — services and routers
never touch SQLAlchemy `Select`s or Cypher strings directly.

## Files

| File | Backing store | Purpose |
|---|---|---|
| `brainstorm_request_repo.py` | PostgreSQL (`brainstorm_request`) | GrapeRank job lifecycle: CRUD, status transitions, stale sweep, recent-activity statement builders |
| `brainstorm_nsec.py` | PostgreSQL (`brainstorm_nsec`) | Per-user observer keypair + preset params + last-published-pubkeys binary blob |
| `session_version_repo.py` | Redis over PostgreSQL (`brainstorm_nsec.session_version`) | Read-through cache of a user's session version (60s TTL, the revocation bound) + `cache_session_version` for write-through on a bump. The one read path for both `verify_token` and login |
| `graperank_preset_repo.py` | PostgreSQL (`graperank_preset`, `graperank_preset_history`) | Builtin preset CRUD + audit-log helpers + camelCase ↔ snake_case converters |
| `brainstorm_nostr_transferer.py` | PostgreSQL (`brainstorm_nostr_relay_transfer`) | Relay-sync state machine (per-kind cursor + completion) |
| `short_url_repo.py` | PostgreSQL (`short_url`) | Share-link records: resolve by code, dedup lookup by (pubkey, relay-set fingerprint), insert |
| `passkey_vault_repo.py` | PostgreSQL (`passkey_vault`) | Passkey vault rows: by credential hash, by owner, an owner-only `ON CONFLICT DO UPDATE` upsert (returns nothing for someone else's hash; resets the counter), a conditional mark-used that only moves the counter forward, owner-scoped delete |
| `tagging_repo.py` / `event_tagging_repo.py` | PostgreSQL (`nostr_tag_element`, `nostr_user_tagging` / `nostr_tagging_header`, `nostr_event_tagging`, `nostr_tagged_event`) | Trusted Lists input: tag elements and pubkey taggings; tagging headers, event taggings and the by-id lookup cache. See the sections below |
| `compromised_pubkey_repo.py` | PostgreSQL (`compromised_pubkey`) | Accounts marked compromised: list, upsert, delete; the zeroing's report and what is due again, for blocked accounts too |
| `blocked_pubkey_repo.py` | PostgreSQL (`blocked_pubkey`) | Accounts our services don't show, and `select_held_pubkeys_on_db`: those and the compromised ones, the set each pipeline stage reads once per run to hold at 0; with the run's Observer and `LABELS_ENFORCE`, labelled ones too |
| `label_repo.py` | PostgreSQL (`account_label`, `label_campaign`, `account_label_history`) | Labels in force, those that zero an account, campaigns and their decisions, the review page's lists |
| `user_id_repo.py` | PostgreSQL, **Scorecard database** (`nostr_user`) | Pubkey ↔ User id: `ids_for(pubkeys, create=True)` and `pubkeys_for(user_ids)`. The only code that writes `nostr_user`. Opens and commits its own session (no `db` argument), so an id is durable before the caller writes it to Neo4j. A known pubkey never draws from the sequence. Also `count_users`, `all_user_ids` and `restore_users` (explicit ids, after a restore only) for `scripts/backfill_user_ids.py` |
| `scorecard_repo.py` | PostgreSQL, **Scorecard database** (`scorecard`) | One row per (Observer, Observee): `influence`, `hops`, `verified_followers`. Callers pass pubkeys and the caller's session; the statements translate through `nostr_user` (rows are `COPY`'d into a temp table and joined). Set (upsert, unchanged rows skipped), clear by pubkey, clear everyone not reached, list, and clear one Observee for every Observer (a table scan, used when an account is marked compromised). A scored pubkey with no user id raises `MissingUserIds`. `scorecard_observer` holds when each Observer's Scorecards last changed (`mark_observer_written_on_db`, called in the transaction that changes them; `observer_written_at`): the whitelist endpoint's version stamp. Also the reads that need no graph and open their own session: an Observer's Influence for a list of pubkeys, the asserters above a rank, the Observees the publisher would assert |
| `mcp_oauth_repo.py` | PostgreSQL (`mcp_client`, `mcp_grant`) | The MCP's registered clients and grants: insert/select, the grant's id by any refresh hash it holds (live, sibling, previous, or in `retired_refresh_hashes`, `@>` on its GIN index), the grant locked by id and read fresh (`FOR UPDATE`, `populate_existing`: refreshes of one grant run one at a time), the grant with its person's account row in one statement (`select_mcp_grant_with_account_on_db`: `/mcp`'s only read; session version, scores' time, saved preset, no key columns), the session version read plainly (`select_session_version_on_db`: no cache, a store failure as itself), rotate (stamps `refresh_rotated_at`, clears the sibling, writes the retired tokens and their times as the service computed them), a sibling for a retry within the grace (the previous token and the stamp kept), the count of registrations no grant names made since a time (the registration cap, a range on `ix_mcp_client_created_at`), a person's live grants newest first (Connected apps), a conditional end that keeps the first reason, end every grant of a pubkey, touch, and the sweep's two deletes (stale grants, then registrations no grant names) |
| `user_repo.py` | **Neo4j**, scores through `scorecard_repo` | All Cypher for the social graph (follows/mutes/reports): the graph says who, then the Scorecards score, tier, count and page them |
| `graph_members.py` | **Neo4j**, held in-process | Who is in a user's section (`read_sections`: User ids as compact arrays, at most 45 s and 60 MB in all) and every REPORTS edge (`report_edges`). Both are the same for every Observer. **`read_degrees` first, on every request**: it reads the graph's own edge counts (stored, so a hub costs nothing), and a section whose count moved is read again, whoever wrote the edge (graph-streamer writes too). **How late a report may show**: written or retracted by this process, at once (`report_edges.add` / `.remove`; a load already running can't undo them). Written by another process: at once where the sections asked for have up to `DIRECT_MAX_MEMBERS` (20,000) members, whose reports are read from the graph when the held edges don't match its count (`reporters_among`); at most 5 s on a larger account (`REPORTS_MAX_LAG_SECONDS`), served while the edges are read again behind it, at most one load per 3 s; network alerts wait for that read instead (`max_lag=0`). Someone who joins a load already running gets the graph as it was when the load began (about 1 s at 300k edges). One edge gone and another come leaves the count as it was: for that, held edges past 60 s are read again behind the reader. The House's finished answers add up to their own minute (`services/house_answers.py`). `forget_author` drops an author's sections when their list is replaced. Call these from any new code that writes these edges. The loads open their own sessions, shared by the callers that ask together (`core/shared_cache.py`) |
| `billing_plan_repo.py` | PostgreSQL (`billing_plan`) | Mapping CRUD — Flash plan → scheduling policy, and whether we sell it. Listed by `id`, which is a stable order rather than a meaningful one: display order is Flash's `sortOrder`. `is_active` means *sellable*: only the plans-for-sale listing filters on it, never the entitlement lookup. There is **no** scheduling-id → plan lookup — a subscriber's tier is their policy, read straight off the assignment |
| `support_repo.py` | PostgreSQL (`support_ticket`, `support_message`, `support_event`) | Ticket list statement builders (newest activity first), the unclosed-ticket count behind the cap and the per-pubkey advisory lock that makes it hold, plain inserts, the thread reads — messages and events ordered by **`id`**, not `created_at`, which ties when two rows land in the same millisecond — `lock_support_ticket_on_db` (the `FOR UPDATE` read every mutation opens with), and `build_admin_support_tickets_stmt` — the queue, with each filter applied only when given, so an unfiltered queue constrains nothing. `build_expired_diagnostics_stmt` / `clear_expired_support_diagnostics_on_db` clear the snapshot past its retention window — dated from filing, skipping rows already cleared. `select_user_support_digest_on_db` / `select_admin_support_digest_on_db` back the conditional GET: `max(updated_at), count(*)` over the same rows the listing would return, through the shared `_admin_support_filters` so the two can never disagree about scope. **`updated_at`, never `last_message_at`** — resolving, recategorizing and a message-less reopen change what the client renders while touching no message, and a validator keyed on message activity reports those as unchanged forever. **Unindexed on purpose (for now):** nothing indexes `updated_at`, `status` or `category`, so the admin digest is a scan. It is still strictly cheaper than the listing it guards — same rows, no sort, no limit, no serialization — which is the bar. If polling ever shows up in slow queries, `(pubkey, updated_at desc)` and `(updated_at desc)` are the indexes to reach for; pick them off a real plan rather than a guess. No ticket-field writes beyond insert — the service's private helpers own those |
| `login_client_repo.py` | PostgreSQL (`login_client`, `brainstorm_nsec.signup_client`) | Login attribution: the per-(pubkey, client) upsert at `/verify`, the signup client, a user's rows newest first |
| `ai_usage_repo.py` | PostgreSQL (`ai_usage`) | The AI gateway's ledger: the per-reader admission lock (`pg_advisory_xact_lock(hashtext('ai_usage:' \|\| pubkey))`, namespaced off the support desk's), `used` in a window (a row in flight counts its reservation, else its charge), the counted rows oldest first (for the reset time), the grace lookup (`under_limit` rows of the same caller only, so grace never chains or crosses callers), insert and a settle that updates only an `in_flight` row, and the newest-first page statement. Uses `db.execute`, not `execute_db_statement`, so an outage reaches `ai_quota` as itself (a 503 there, not a 500) |
| `scheduling_repo.py` | PostgreSQL (`scheduling`) | Policy CRUD, the default policy, and the public-policies selector that gates `/billing/plans` |
| `user_subscription_repo.py` | PostgreSQL (`user_subscription`) | Subscription upsert, subscriber lock, reconcile/lapse candidates, divergence reads (policy mismatches, stale/failing syncs, unrecognised statuses, retired-plan subscribers), and the per-plan subscriber count that decides whether a mapping's Flash ids may still be rewritten |
| `flash_webhook_event_repo.py` | PostgreSQL (`flash_webhook_event`) | The inbox: insert/claim/replay, unresolved signups vs unmapped plans (two failures, selected apart), exhausted events, settling one by hand |

## Conventions (read these once, save yourself debugging)

### Async-first

Every public function is `async def` and takes the session/driver as the first
positional arg (the Scorecard reads that open their own session take none):
SQL repos take `AsyncSession`, `user_repo.py` takes
`AsyncNeoSession` (a Neo4j *session*, aliased; it was long mis-aliased as `AsyncNeoDriver` until the 2026-08-26 gate-greening). Don't sneak in sync calls.

### Transactions live in the caller

SQL repo functions do NOT commit. They `add()`, `update()`, `flush()`, or call
`db.execute()`. The caller wraps with `async with db_session() as db:` from
`app.core.database`, and the context manager handles commit on success /
rollback on exception.

**One exception**: `brainstorm_nostr_transferer.upsert_nostr_transfer_status_on_db`
calls `await db.commit()` itself. That's inconsistent with the rest — be aware
when reading the code; consider normalizing if you touch it.

### Naming

Functions end with `_on_db` to signal the side effect channel:
- `select_brainstorm_request_by_id_on_db`
- `update_brainstorm_request_status_by_id_on_db`
- `delete_brainstorm_request_by_id_on_db`
- `create_brainstorm_request_on_db`

Statement *builders* (return a `Select` to be paginated/executed by the caller)
use `build_*_stmt`:

- `build_recent_brainstorm_requests_stmt`
- `build_recent_active_pubkeys_stmt`

### Deferred / heavy columns

`select_brainstorm_nsec_history_fields_on_db` defers the binary
`last_published_pubkeys` column. Reach for `.options(defer(...))` whenever a
row's large enough to matter. (The old ~100MB `brainstorm_request.result` blob
was removed — the per-observer whitelist is read from Scorecards.)

### Encrypted nsec

`select_brainstorm_nsec_by_pubkey_on_db` decrypts the nsec on read via
`_resolve_plaintext_nsec`. Plaintext fallback exists for unmigrated rows. Don't
read `BrainstormNsec.nsec` directly outside the repo — go through the helper.
The Assistant pubkey (public half of the nsec) is derived by `_assistant_pubkey`
once, when the row is created, and stored with its NIP-05 local-part
(`assistant_pubkey`, `nip05_local_part`); rows that predate the columns are
filled at startup by `backfill_assistant_identities_on_db`.

### Binary-packed pubkey lists

`BrainstormNsec.last_published_pubkeys` is a `LargeBinary` with no separator —
back-to-back 32-byte hex pubkey strings. `_unpack_pubkeys` / `_pack_pubkeys`
in `brainstorm_nsec.py` are the only safe entry points.

## Public surface highlights

### `brainstorm_request_repo.py`

- `create_brainstorm_request_on_db(db, algorithm, parameters, pubkey, graperank_preset_used, graperank_params) → BrainstormRequest`
- `select_latest_brainstorm_request_on_db(db, pubkey) → BrainstormRequest | None` (+ `successful` variant)
- Status mutators: `update_brainstorm_request_status_by_id_on_db`, `…_ta_status_by_id_on_db`, `…_internal_publication_status_by_id_on_db`, `update_brainstorm_request_result_by_id_on_db`
- `fail_stale_in_pipeline_brainstorm_requests_on_db(db, stale_threshold) → list[int]` (reaped run ids; calc or TA publish non-terminal past the cutoff; used by the cronjob in `app/cronjobs/`). `update_brainstorm_request_result_by_id_on_db` only writes over a non-terminal calc status, so a reaped run can't be resurrected.
- `compute_admin_stats_on_db(db) → dict` (queue_depth, scored_users, sp_adopters — single round-trip)

### `brainstorm_nsec.py`

- `get_or_create_brainstorm_observer_nsec_by_pubkey_on_db(db, pubkey) → tuple[BrainstormNsec, bool]` (the bool is "created now")
- `select_assistant_pubkey_by_nip05_local_part_on_db(db, local_part) → str | None` — indexed lookup behind the NIP-05 well-known route (`pubkey` is the owner, `assistant_pubkey` the Assistant).
- Preset getters/setters: `get_graperank_preset_by_pubkey_on_db`, `set_graperank_preset_by_pubkey_on_db`, `get_graperank_custom_params_by_pubkey_on_db`, `set_graperank_custom_params_by_pubkey_on_db` (all auto-create the row if absent)
- `set_treasure_map_on_by_pubkey_on_db(db, pubkey, on)` — the Assistant's Treasure Map choice; written only by `POST /user/assistantTreasureMap`
- Timestamp updates: `update_last_time_triggered_graperank_on_db`, `update_last_time_calculated_graperank_on_db`
- Published-pubkeys list: `get_last_published_pubkeys_by_pubkey_on_db`, `update_last_published_pubkeys_by_pubkey_on_db`

### `graperank_preset_repo.py`

- `get_all_presets_on_db(db) → list[GrapeRankPreset]`
- `get_preset_on_db(db, preset_id) → GrapeRankPreset | None`
- `update_preset_on_db(db, preset_id, params_camel, changed_by) → GrapeRankPreset` (mutates + appends history row in one go)
- `get_preset_history_on_db(db, preset_id, limit=100) → list[GrapeRankPresetHistory]`
- `row_to_camel_dict` / `camel_dict_to_columns` — the snake↔camel bridge. Use them; never inline the mapping.

### `brainstorm_nostr_transferer.py`

- `get_nostr_transfer_status_by_kind_from_db(db, kind) → row | None`
- `upsert_nostr_transfer_status_on_db(db, kind, completed, total_events, oldest, started_at) → None` (commits internally — the inconsistency mentioned above)

### `user_repo.py` (Neo4j + Scorecards)

Raw Cypher for "who"; scores come from `scorecard_repo`. Callers name the
Observer by pubkey. The composite reads:

- `get_trust_signals_for_pubkeys(session, pubkeys, observer, *, verified_line, reporter_cutoff) → {pubkey: TrustSignalRow(influence, verified, flagged)}` — `/overview`'s verdicts for many subjects: one UNWIND for their reporters, then `classify_tier`.
- `get_subject_overview(session, pubkey, observer, *, verified_line, reporter_cutoff, with_flagged_count=True) → SubjectOverview(influence, following, muting, reporting, followed_by, muted_by, reported_by, flagged_by_observer, flagged_count, tier)` — one graph query. `flagged_count` is the only part that reads the whole neighbourhood; `with_flagged_count=False` skips it (None). The inbound counts are the node's stored degree (no label on the far end), so a hub costs the same as anyone. `tier` is the subject's *own* verdict, by `classify_tier`.
- `get_paginated_section_connections(session, pubkey, observer, rel_type, direction, limit, cursor_inf, cursor_pk, …)` → `(items, next_cursor, total)` — cursor = `(influence, pubkey)`; ordered influence DESC, pubkey ASC. **Drives `/user/{pubkey}/connections`**. `verified_cutoff` is that section's preset cutoff — every row reports whether it clears it (`verified`) and which bucket it lands in (`tier`), and `verified_only` narrows the page to the verified rows. `verified_line` is the tier fallthrough boundary. There is no client-supplied `min_influence`.
- `get_all_section_stats(...)` — all 6 sections: the members (`graph_members`, an empty section never read), then the counts in SQL.
- `get_user_graph_data(session, pubkey, observer, *, reporter_cutoff)` — unpaginated full graph; row `trusted_reporters` is the live count of reporters above the cutoff.
- `get_network_alert_candidates(...)` / `count_above_cutoff_followers_capped(...)` / `count_verified_muters(...)` — the three bounded steps behind **`/networkAlerts`** (orchestrated by `network_alerts_service`). Things to preserve if you touch them:
  - Candidates come from the held `REPORTS` edges (`graph_members`), never a `:NostrUser` label scan. The scores are not in the graph, so the graph can only narrow by edges.
  - `verified_reporter_count` is live: `REPORTS` edges from raters above the observer's preset reporter cutoff (strict `>`). `>= MIN_ALERT_REPORTERS` (5) prefilters before any arithmetic. Valid because `N = 4 + floor(tf/500) >= 4` for everyone. `BASE_REPORTER_THRESHOLD` (4) and `FOLLOWERS_PER_EXTRA_REPORT` (500) both live in `user_repo.py` so the prefilter and the service's arithmetic can't drift; raise the base without the prefilter and the cap below turns zero or negative.
  - The capped count's `cap` is **not** an arbitrary page size. A row alerts only when its verified follower count is below `500 * (reporters - 4)`, so a count reaching the cap belongs to a row that fails. That's why a count *below* the cap is exact and safe to publish, and why the service drops rows that hit it.
  - Step 2 runs only for candidates whose Scorecard has no `verified_followers`.

**Neo4j holds no scores.** A run's scores are Scorecards in the Scorecard database;
the graph holds who follows, mutes, reports and designates whom, with each node's `user_id`.
The edges update within seconds of a kind 3/10000/1984 event; Scorecards change only when
that Observer's GrapeRank run lands.

**One tier rule, two statements of it.** `tier_thresholds.classify_tier` (Python: the
subject's own tier, trust signals, the result writer's bucket counts) and
`scorecard_repo._TIER_SQL` (the paged and counted reads) must agree: verified is strict `>`
the verified line; at or below it, or with no Scorecard, a subject is `low`, or flagged with
2+ reporters above the preset's reporter cutoff, counted live off `REPORTS` edges. No endpoint
takes band overrides: a client that could move a band could make `/connections?tier=…` return
rows `/stats` counted in a different bucket. `get_subject_overview` and
`get_paginated_flagged_connections` share one reading of "flagged", which is why `/overview`'s
`flagged_count` matches `/connections?kind=flagged`.

**Score reads are graph first.** Cypher answers "who" by `user_id` and never touches a score property, then
`scorecard_repo.scores_by_id` / `scores_by_pubkey` (the one read helper, opening its own session)
give pubkeys and scores, and the verdicts (`verified`, `tier`, flagged, live reporter counts) are
computed in Python with `tier_thresholds.classify_tier`. A graph id
missing from `nostr_user` raises rather than returning a row without a pubkey.
The paged and counted reads (`/connections`, flagged, `/stats`, top inbound) take ids only from the
graph, and their reporters from `graph_members.reporters_among`, and
tier, filter, sort and page in SQL (`scorecard_repo.page_of_members` / `count_members`, whose
`_TIER_SQL` restates `classify_tier`). **Rank before joining pubkeys**: `page_of_members` finds how far
down the page reaches from Influence alone and looks up pubkeys for those members only (ties
included, since pubkey breaks them); joining `nostr_user` for a large account's every follower costs
more than the rest. So only the page's ids are checked against `nostr_user`; counts trust the graph,
and the user id cronjob compares the two stores. The unpaginated graph data reads every member's row.
Live counts (alert reporters, verified muters, the capped follower fallback) are two steps: the
graph returns each subject's raters as maps (`_raters`, `{id}` today, room for a report's reason),
`scorecard_repo.ids_above` says which sit above the Observer's cutoff. Reads that need no graph live in `scorecard_repo`: `batch_influence_for_pubkeys`,
`get_qualifying_asserters_for_observer`, and `get_ta_observees_for_observer` (one indexed range
over the Observer's rows).
`tests/integration/test_score_reads_integration.py` holds the reads to their answers on a seeded graph.

**The whitelist** (an Observer's Valid users) has no stored snapshot:
`user_service.get_whitelisted_pubkeys_of_observer` derives the list from Scorecards: Influence
rounded to two decimals in Python (as the snapshot was), at or above the validity cutoff, in pubkey
order. A changed cutoff therefore applies at read time, not at the Observer's next run.

## Common tasks

| I want to… | Do this |
|---|---|
| Add a new SQL table | Add the SQLAlchemy model in `app/db_models/`, run `alembic revision --autogenerate -m "…"`, then a new repo module here |
| Add a query over an existing SQL table | New function in the matching `*_repo.py`. Pattern: `async def <verb>_<noun>_<by_what>_on_db(db, ...) → …` |
| Add a new Cypher query | Append to `user_repo.py`. Parametrize with `$pubkey` etc., never f-string the values. Read scores through `scorecard_repo`, never off a node. |
| Paginate a new list | SQL → `build_*_stmt` returning a `Select`, the router calls `apaginate(db, stmt, …)`. Graph → cursor tuple pattern from `get_paginated_section_connections`. |
| Audit changes to a config table | Mirror the `graperank_preset_history` pattern (history table + repo append + `change_type` + `changed_by`) |

## Gotchas

- **No commits in repos** (except the one noted above). If your DB writes mysteriously don't persist, you forgot `async with db_session() as db:` around the call.
- **Never alias a Cypher value as `inf`, `infinity` or `nan`.** They are float literals: `WITH x AS inf RETURN inf` returns Infinity on every row.
- **`fastapi_pagination`'s `apaginate` requires a `Select`**, not a coroutine. Build the statement in the repo, hand the statement (not the result) to the router.

## `tagging_repo.py`

kind-39999 tag elements and taggings. **Replaceability is enforced at write
time**, not by a read-time dedupe: both upserts are latest-wins on the event's
own `created_at` (never ingest time), so an out-of-order delivery can't regress
a row and an apply→dispute flip replaces the prior stance rather than
double-counting. Reads are therefore plain aggregates.

`get_dictionary_on_db` joins through to the element table, so a tagging
referencing an element we never ingested is dropped rather than producing a
Trusted List with an empty title.

## `event_tagging_repo.py`

Tagging headers, event taggings and the by-id lookup cache (ADR
`trusted-lists/0002` D6). Same write-time replaceability as `tagging_repo`:
headers latest-wins at their coordinate, event taggings at (asserter, d-tag).
`get_event_taggings_on_db` joins each tagging through its header (by the
descriptor coordinate) to its Tag element (by coordinate or by event id), so a
tagging whose header or Tag hasn't arrived is dropped at read time. Neutral
polarities are returned: a newest neutral stance still replaces an older one.
`nostr_tagged_event` holds only lookups **by event id** (immutable, so cached
forever, and insert-only); nothing named by coordinate is stored.
