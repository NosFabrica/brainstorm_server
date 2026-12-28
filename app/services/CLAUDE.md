# app/services

Business logic. Sits between routers (HTTP) and repos (DB). Services orchestrate
the work — multiple repo calls, cross-store coordination, external HTTP, queue
publishing — and routers just thin-wrap them.

**Routers do not import repos directly. Services do.**

## Files

| File | LOC | Owns |
|---|---|---|
| `auth_service.py` | 93 | Nostr login: issue the single-use challenge (Redis), verify the signed login event against it, apply the new-Observer limit, give the account its User id (best-effort; a Scorecard error is logged, the login goes on), mint the session JWT at the user's current session version. |
| `session_service.py` | 32 | Session versions: `current_session_version` (the cached read, via `repos/session_version_repo.py` — the same path `verify_token` checks against) and `revoke_sessions` (bump, and end every MCP grant of the person in the same transaction, with or without an account row; commits itself, then writes the cache through — see **Transactions**). |
| `login_client_service.py` | 62 | Login attribution: `login_source` (the login event's `client` tag, else the `Origin` host, each cut to its column), `record_login_client` (the `login_client` upsert and, on signup, `signup_client`, inside a savepoint) and `list_login_clients` for the admin route. |
| `user_service.py` | 422 | Everything under `/user/*`: graph fetches, stats, connection pagination, assistant-profile publish, GrapeRank trigger throttling (`enforce_graperank_trigger_block`). The biggest service. |
| `graperank_readiness.py` | 33 | `ensure_follows_ready(pubkey)` (over `check_follows_ready`): `POST /user/graperank` queues a run only for an Observer with a User id (`ids_for(..., create=False)`) and follows (the scheduler's `has_grapevine`), else 409 with `detail={"code": "FOLLOWS_NOT_READY", "message": ...}`. A failing check fails open. |
| `brainstorm_request_service.py` | 157 | GrapeRank job lifecycle: create, status, result attach, error capture, throttle decisions. |
| `brainstorm_pubkey_service.py` | 54 | Create-or-get the per-user brainstorm-assistant pubkey (delegates to `brainstorm_nsec` repo + GrapeRank trigger). |
| `algorithm_descriptors.py` | 86 | The server's declaration of each score algorithm, under the worker's name: params model, built-in presets, whether it honours designations (compromised keys are held at 0 by every algorithm), its two reporter rules (flagged tier, network alerts; `core/score_algorithms.ReporterRule`), the extras its Scorecards carry, which are stored and the TA tag each is published as, and how its params give the verified cutoffs. `graperank`, `graperank_jacobi` (same declaration, synchronous rounds in the worker) and `graperank_v2` (that, with Influence held to the trust that reaches an account) are declared; presets and custom params stay in GrapeRank's tables, which all three use. `tests/test_algorithm_descriptors.py` holds the declaration against the tier classifier and the TA tags. |
| `graperank_preset_service.py` | 141 | Builtin presets (DEFAULT/PERMISSIVE/RESTRICTIVE) get/set + history; bridges camelCase API ↔ snake_case columns. `cached_builtin_preset_params`: a built-in row kept in-process 60 s for the MCP's per-call cutoffs, dropped at once by `update_preset_params` (another replica within the 60 s); never CUSTOM. |
| `house_answers.py` | 80 | The House view's finished `/overview`, `/stats` and `/connections` answers, at most 60 s old and refreshed behind the reader from 30 s (`answer_for`). Only the House's: any other Observer's answer is worked out each time. The key holds the Observer, its Scorecards' `written_at`, the cutoffs, the subject and every parameter; `compromised` is added outside. Ingest drops the author's and reported users' answers (`forget_subjects`), not those of everyone a follow list names: popular accounts would never be held |
| `verified_cutoffs.py` | 117 | Resolves an observer's saved preset into the three per-relationship verified cutoffs (`follower`/`muter`/`reporter`) that `/stats`, `/overview` and `/connections` all compare Influence against. Inbound sections use their own cutoff; outbound sections and the tier `verified_line` use the follower cutoff. Strict `>`, no validity-floor clamp. `cutoffs_for_saved_preset` is the same for a caller that already read the saved preset (the MCP), with built-in rows from the in-process cache. |
| `assistant_profile_service.py` | 172 | Publish a kind-0 profile event for the assistant pubkey, and beside it a best-effort kind-10002 relay list (scores/TA relay first, then the kind-0 relays). `website`, `picture`/`banner` (Brainstorm-UI's static `/assistant-default.jpg` / `/assistant-banner.jpg`) and the NIP-05 domain all come from `settings.frontend_url`; `nip05` is derived per-pubkey by `app/utils/assistant_nip05.py` and omitted when that URL has no hostname. |
| `duty_menu_build.py` | 198 | **Pure, no I/O.** The one list of the assistant's duties: `designation_rows` (what `GET /setup/{pubkey}` serves; its metrics are `ta_signing.TA_METRIC_TAGS`) and `offer_rows` (the same as `[key, relay]`, what the Duty Menu offers). Also the menu's wire shape (`build_menu_tags`), Tapestry's § 6.1 test (`is_duty_menu`), the `created_at` bump and the publish targets, mapping the public TA relay to its internal write URL. `relay_key` spells a relay as nostr-sdk reports it (default port dropped), or connected targets would go unrecognised. |
| `assistant_publish.py` | 237 | Signing and publishing the assistant's own events, shared by the Duty Menu and the Treasure Map (the Dictionary sends through its `connect_targets`, `send_event` and `relay_report`): the assistant's row and key (`assistant`, the Trusted Lists key), the strict read of the newest version at each relay (`read_newest`, signature-checked, 502 when none answers), `sign_checked` (verify, exact tags, the caller's check, else 500), and `send_to` / `reached_some` (connect once, send, report per relay, 502 when none took it). A relay that couldn't be reached is reported as `couldn't connect`; the transport's own error is only logged. |
| `duty_menu_service.py` | 102 | `GET`/`POST /user/assistantDutyMenu`: reads the earlier versions of the menu strictly, signs the new one keeping its `p` (nostr-sdk otherwise drops the `p` naming the signer, which § 4 requires), refuses to publish one that fails § 6.1, and reports per relay, all through `assistant_publish`. Runs only on request; the UI shows an out-of-date menu and the customer republishes. |
| `self_map_build.py` | 803 | **Pure, no I/O.** Your Assistant's Treasure Map, the Assistant's own kind 10040 (a *self-Map*, Tapestry's `treasure-maps.md` § 9.2), ported from Tapestry's `src/lib/self-map`: the key grammar (`parse_key`, `compare_keys`, `matches`, `covers`; kind slots are ASCII digits), the probes and the Assistant's duties under the caller's Map, read once per request (`map_groups`; no more than `MAX_MAP_KEYS`, 64, are checked), liveness (`scores_upkeep`, `asks_for_scores`, `evaluate_live`), what it should list (`build_should_say`) and the UI's duty lines. The Duty Menu's offer is per key, so it is read by Duty Menus § 6.2 covering (`Offer`): a bare `30382` has no row and narrows to the five metric keys. Also the writer's side: a version's tags are its self-entries alone (`self_map_tags`; only this server signs the Assistant's kind 10040, so there is nothing else to keep), and `nothing_to_change` compares self-entries. |
| `self_map_service.py` | 411 | `GET`/`POST /user/assistantTreasureMap`. Liveness is Brainstorm's own record: Scores are live while `last_time_published_graperank` is no older than two of the scheduler's intervals for the caller (`scheduler_enabled`, a default policy, the caller's policy or the default, and the scheduler's own `has_grapevine`; the House Observer's is the periodic trigger's 2 h); Trusted Lists are `not-scheduled`; Concepts `not-published-here`. The follow count is read alongside the caller's Map, within `FOLLOWS_TIMEOUT_SECONDS` (5 s, under that read's 6 s, so it adds nothing to a press), and awaited only when the Map asks the assistant for Scores (`self_map_build.asks_for_scores`) and the scheduler would otherwise run the caller: a 502 then when it failed or timed out, and otherwise it's cancelled. A press reads the caller's Map strictly when turning on (turning off lists nothing, and reads neither it nor the follow count), then the Assistant's newest version strictly at the outbox and the relays its self-entries name, never the caller's hints (502 when none answers; the GET names, as `writerRelays`, the ones the press keeping the current choice reads), publishes the self-entries there and to every relay an earlier version's self-entries named, and, when nothing would change, sends the newest version to any relay that answered the read without it. All through `assistant_publish`. One press at a time per Assistant: a second is a 409 (an in-process set). `brainstorm_nsec.treasure_map_on` remembers the choice, saved only by a press that succeeds and committed before the answer (see **Transactions**). |
| `agent_keys_build.py` | 184 | **Pure, no I/O.** The Assistant's NIP-FA list (kind 12000): the tag-array shape (`parse_tag_array`), the write rules (`check_new_list`: at most 32 tags, NIP-FA's URL rule for `key` tags, ported exactly from Quartz's `AgentKeyTag.isUrlAllowed`: trimmed, no whitespace or control character inside, loopback only `localhost`, `[::1]` and dotted `127.0.0.0/8` with no userinfo), the newest version (`newest`, lowest id on a tie), `is_expected_version` (the POST's `previousId` / `previousCreatedAt` against the newest), `next_created_at` and the majority rule (`has_quorum`). Errors name a tag by position, never a value. |
| `agent_keys_service.py` | 263 | `GET`/`POST /user/assistantAgentKeys`, and `owner_assistant` (the owner's Assistant, 404 + `X-Reason: no-assistant`, never created), shared with the runner. Reads the newest list through `relay_session.RelayGroup` and requires a majority of the outbox; the GET re-encrypts it to the owner on record; the POST decrypts the owner's new list, checks it, takes the Assistant's Redis edit lock (`SET NX EX`, 30 s, compare-and-delete in `finally`; 409 while held, across replicas), 409s unless the newest version is the one `previousId` / `previousCreatedAt` name, encrypts to the Assistant, signs and sends on the same sockets. Stores nothing: the relay event is the storage. |
| `relay_session.py` | 204 | One websocket per relay for a read by quorum and then a send on the same sockets (`RelayGroup`). `read_quorum` returns once more than half have answered plus `QUORUM_GRACE_SECONDS` (0.5 s), or at 5 s; a timeout, error or `CLOSED` isn't an answer. `send` publishes to every relay that connected, the late ones included, and reports per relay. Raw websockets because nostr-sdk's per-relay fetch answers an empty list for a timeout and for a `CLOSED` alike. |
| `dictionary_copy_build.py` | 156 | **Pure, no I/O.** The Assistant's concept copies as data (ADR assistant-dictionary/0001): the coordinate grammar (`parse_concept_coordinate`, `39998:<64 hex>:<d>`, a `d` may hold colons and must be valid UTF-8), a header's `d` (`d_of`: its first `d` tag's value, as nostr-sdk and the UI read it), the copy's tags (`copy_tags`: `d`, the community header's `COPIED_TAGS` verbatim and in order, a `pointer` `b`, the client tag) and the withdrawn form (`withdrawn_tags`: `b-tag-deferred` and its `alt`), what a press does given the Assistant's newest header (`add_outcome`, `withdraw_outcome`: it never overwrites a header that isn't its copy of this concept) and the date bump. `COPIED_TAGS` and the withdrawn form are a cross-repo constant: Brainstorm-UI's `lib/conceptCopy.ts` makes the same tags, and both repos' tests pin them. |
| `dictionary_relay_reader.py` | 124 | Strict reads of kind-39998 headers (`fetch_newest_headers`): the newest verified event per (author, `d`) from one relay, REQ-until-EOSE over one websocket, as `designation_service` reads kind 10040. A transport error, a socket closed before EOSE, `READ_TIMEOUT_SECONDS` (5 s), a `CLOSED` or a message that isn't JSON raises `RelayDidNotAnswer`, so a relay that didn't answer never reads as one holding nothing; any other error is a bug, and propagates as itself. The 5 s covers opening the socket and the answer, and the close has its own 1 s (`CLOSE_TIMEOUT_SECONDS`), so an answer read in time is kept. Each event is checked through `verify_signed_event`, at kind 39998 and the author it's filed under; one it rejects, or that isn't shaped like an event, is skipped. |
| `assistant_dictionary_service.py` | 323 | `POST /user/assistantDictionary` and `/withdraw`: the caller's Assistant adds community concepts to the Dictionary it keeps, as exact copies, or withdraws them. Per press, under one in-process lock per Assistant: read the dictionary relay strictly (502 when it doesn't answer, nothing published; a bug in the read is a 500), decide and sign every concept and check each event (500), then send in order through `assistant_publish` (`connect_targets`, `send_event`, `relay_report`) to the dictionary relay and the Assistant's outbox, while `SEND_DEADLINE_SECONDS` (40 s) lasts. One status per concept; a second concept at the same `d`, or one the Assistant authored, is a `conflict`. Runs only on request; nothing keeps a copy in step with the community header. |
| `nsec_encryption_service.py` | 210 | Background rotation of `BrainstormNsec.encrypted_nsec`: scan rows, decrypt-old/encrypt-new, write back. Idempotent and resumable. |
| `shorturl_service.py` | 103 | URL shortener: generate/dedupe Crockford base32 codes, Postgres storage via `short_url_repo`; per-kind key rules and paths in `app/utils/shorturl_entities.py`. Powers [`/shorturl`](../routers/shorturl/CLAUDE.md). |
| `passkey_vault_service.py` | 247 | Passkey vault: stateless HMAC challenges (spent once in Redis), blob ownership checks, and the assertion-gated open via `app/utils/webauthn.py`. Every failed open is the same 404. Powers [`/passkeyVault`](../routers/passkey_vault/CLAUDE.md); [ADR 0005](../../docs/adr/0005-passkey-vault.md). |
| `graph_service.py` | 122 | `/shortestPath`: resolves pubkeys, short-circuits `from == to`, and folds the repo's shortest paths into the Path network (`layers`/`links`, sorted by pubkey); `get_follow_hops` answers `only=hops` from the single-path query. Repo timeout → 504, never a partial network (ADR 0004). |
| `network_alerts_service.py` | 229 | `/networkAlerts`: maps graph rows and Scorecards → panel payload. No app-database read — the observer pubkey and their preset cutoffs arrive already resolved, from `routers/network_alerts/dependencies.py`. |
| `report_graph_service.py` | 109 | **Pure, no I/O.** The user-only report rules, shared by all three report paths (live kind-1984 ingest, the backfill script, the kind-5 recompute) so they cannot drift. Owns `extract_report_targets` (NIP-56 user-vs-note), the backfill's `build_desired_reported_by`, and kind-5's `deletion_may_target_reports`/`surviving_report_targets`/`diff_author_targets`. |
| `nip05_service.py` | 40 | NIP-05 document for `/.well-known/nostr.json`: the reserved `_` house identity from `settings.periodic_graperank_pubkey`, otherwise one indexed lookup on the stored `nip05_local_part`. Hits also carry the recommended `relays` attribute (keyed by pubkey) from `nostr_upload_ta_events_relay_public_url`. Also the startup backfill of those columns. |
| `billing_service.py`            | 910 | Flash entitlement on the event path: the status decision table (`decide_entitlement`, which reads the subscription's OWN `cancellationPolicy`/`dunningPolicy` rather than assuming ours — an unknown policy always holds, and the lapse sweep passes `UNKNOWN_LIFECYCLE_POLICY` because a stored row records Flash's answer and not the policy behind it), and `apply_entitlement`. It decides; the writes go through `entitlement_service.py`. Also the operator writes — blocking, plan mapping, attributing or dismissing a signup that named nobody, and the two that reach Flash itself (`cancel_subscriber_subscription`, `set_subscriber_subscription_status`). Those write, then re-read through `apply_entitlement` unaltered — naming the id just written, not the reference — so an admin's action leaves the subscriber where the next webhook would: a pause revokes and a resume grants as a consequence of what Flash then reports, never as something the action decides. Entitlement **is** the scheduling assignment; `user_subscription` only records why. A `subscription_id` reaching `apply_entitlement` is a handle and never an authority: whatever it names entitles only the pubkey Flash says it carries, and one carrying **no** reference entitles nobody — which is what lets the checkout return pass an id straight off a redirect. An id naming a subscription other than the one on file (a replayed redirect, a late `expired` for the previous subscription after a re-subscribe) is not decided from alone: the reference read picks the row that still entitles. `allow_unreferenced=True` is the single exception, for the admin attributing a signup that named nobody. |
| `billing_sync_service.py`       | 299 | The periodic half: replaying events we acknowledged then dropped, revoking what lapsed, and re-reading Flash for what cannot be judged locally. Split from the above because they change for different reasons; both still decide via `billing_service` and write via `entitlement_service`, so the rules cannot drift. The lapse sweep judges a row, takes the user's lock (skipping one someone else holds), re-reads and judges again before revoking. |
| `entitlement_service.py`        | 263 | A user's Policy assignment as billing and operators change it: the Policy, its `scheduling_source` and `billing_blocked`; it also clears the grant recorded on the subscription (the grant itself is recorded by `billing_service` with the subscription row, in the same transaction). Holds the resolution truth table (`resolve_entitlement`) and the one statement of "billing never overrules an admin". Operations: `apply_decision`, `revoke_billing_grant`, `set_blocked`, `admin_assign`, `admin_release`, `admin_assign_many`, and `lock_user` (the user's row lock: HELD, BUSY or MISSING). Billing's callers take the lock before they read what they decide from. The operator ones take it themselves and answer 409 while anyone else holds the user; the bulk assign skips those users and names them. Never commits — the caller's transaction does. `tests/test_entitlement_ownership.py` fails if anything else calls the repo writes. |
| `billing_visibility_service.py` | 153 | What nobody has settled: the divergence report an operator reads, built as `DivergenceReportView` with one typed row model per section. Read-only over the billing tables. |
| `subscription_view_service.py`  | 347 | The UI-facing read side: one subscriber's view (`tier` from the scheduling assignment, Flash statuses translated on read), the refresh variant that adds `verification` (what the checkout return's id turned out to be), and the public plans list. The **plans list** joins our mappings to Flash's live plans through `core/flash_plan_cache`, so price, name, period, ordering, copy and both links are Flash's while the policy and the decision to sell are ours. The **subscriber's view** asks Flash nothing: it is priced from the `pricingSnapshot` recorded on their `user_subscription` row, because the catalogue answers what is on sale today rather than what they are charged. The checkout link is Flash's `signupUrl` plus our `redirect_uri`; the manage link is the `portalUrl` recorded on the subscription. Nothing here spells a URL out of a base and an id. Read-only. |
| `flash_catalog_service.py` | 67 | What Flash holds, for the plan editor's pickers: the account's services and one service's plans, read **live** (`read_service_plans(fresh=True)`, which also rewrites the public cache) and joined to our mappings so a plan already claimed says so. |
| `score_tuning.py` | 15 | `may_tune`: the caller's Policy has `score_tuning_included` (choose an algorithm, edit weights). No admin bypass, unlike support: an admin tunes by being on such a Policy. The presets read reports it as `canTune`. |
| `support_entitlement.py` | 22 | `is_entitled_to_support`: admin-whitelisted, or the caller's Policy has `support_included` (ADR 0003). Read live, never touches billing. `require_entitled_to_support` 403s — every write calls it. The single seam for support entitlement. |
| `support_service.py` | 355 | Support lifecycle. `get_support_state`: entitlement + the caller's own tickets, listed whether entitled or not — entitlement gates writing only. `create_ticket`: entitlement, the unclosed-ticket cap counted under a per-pubkey advisory lock (409, **plain-string `detail`** — the UI toasts it verbatim), ticket + first message + `opened` event. `get_thread`: the caller's whole conversation, **not** entitlement-gated (reading an answer you already had is not a write); a ticket that is absent and one that is somebody else's both 404 — a 403 would confirm it exists. `add_user_message` / `resolve_ticket`: the user's own writes, each opening on the ticket row **locked until commit**. Only the reply is entitlement-gated — continuing a conversation is a write, closing one you already own is not, so a lapsed user can still resolve — they read-modify-write, so without it a concurrent admin reply double-records an event or strands last-activity on the older message. A reply always moves the ticket to `open`, which from `closed` *is* the reopen. The support-side writes — `get_admin_support_tickets` (the queue, filterable), `get_admin_thread` (any ticket, no ownership check, attribution included), `add_support_message` (answers, and reopens a closed ticket rather than posting into it), `close_ticket_as_support` (a closing note lands before the close), `reopen_ticket_as_support`, `set_ticket_category` — all take the acting admin's pubkey and take the same row lock. Four moments raise a notification through the private `_notify_about` — filed and user-replied to the team, support-replied and closed-with-a-note to the user — built in one place so no call site can smuggle content in. Resolving, reopening and a silent close raise none. `_append_message` is the only writer of `last_message_*`; `_set_status` the only writer of `status` / `closed_at` and the only emitter of the events that go with them — a no-op move records nothing, which is what makes resolving twice one closure. |
| `support_notifier.py` | 105 | Where outbound notifications will plug in — **nothing is plugged in**. `SupportNotification` is a frozen dataclass carrying an id, a category and who it is for, and **never a subject or a body**: enforced by the type, because a team channel is a wider audience than the people entitled to read tickets and an inbox is not behind the login. `notify_after_commit(db, …)` hangs it on the session's `after_commit`, because `get_db` commits *after* the handler returns and a task scheduled before then can run during that very commit — raising inline risks announcing work that rolled back. `notify()` itself is fire-and-forget — no sinks means it does nothing, a sink that raises is logged and swallowed, and in-flight fan-outs are held in a set against garbage collection. `register_sink` at startup; no discovery, no config for transports that do not exist. |
| `leader_lock.py` | 31 | Redis leader lock, parameterized by key — generalizes the old `scheduler_lock` so the billing cron, the scheduler and the compromised-zeroing retry each hold their own. |
| `scheduler_wake.py` | 12 | `wake_scheduler()`: the result consumers say a run succeeded, and this process's scheduler (`app/cronjobs/scheduler.py`) admits the next one now. |
| `designation_service.py` | 129 | Reads the Observer's latest kind-10040 at enqueue time from our relay (`nostr_transfer_to_relay`; neofry's `designations` router stream in brainstorm-k8s fills it — the transferer does not sync 10040) and returns the provider pubkeys in its public designation rows. They ride on the calc message as `designated_pubkeys`; the GrapeRank worker pins them at Influence 0.95 (rank 95). Transitional: the worker also reads the Observer's `DESIGNATES` edges, written by kind-10040 ingest (ADR 0007); drop this read once the backfill has run everywhere. `parse_designated_pubkeys` is shared with that ingest. Best-effort: any failure yields `[]` and the run proceeds unpinned. Its reader, `fetch_latest(relay, flt)` (`fetch_latest_designation` for a kind 10040), is strict (a transport error, a timeout or a `CLOSED` raises, never reads as "none"), and its 5 s deadline covers the answer, not the close (1 s), so `assistant_publish` reads every earlier version of the Duty Menu and the Treasure Map through it, and `self_map_service` the caller's Map. |
| `compromised_service.py` | 575 | Compromised accounts (`compromised_pubkey`, admin-managed via `/admin/compromised`): every Observer asserts them at rank 0. The proof is stored whole, since the key's new holder can delete it: sent as `proof_event`, or fetched by id (`fetch_proof_event`: the nevent's hints, our relays, then `compromised_proof_relays`), its id and signature checked (`verified_proof`). A `PUT` keeps what it leaves out and asks for a zeroing (`zero_requested_at`); `update_compromised_metadata` (`PATCH`) changes only the successor, its post about the move (`successor_event_id`), `compromised_since` and the note, and asks for none, so adding a successor later costs no relay pass. `check_compromised` is the public read behind `/compromised`; a key that is a marked account's successor carries that account's status as `replaces`. `zero_compromised` is the immediate half, with no GrapeRank run: every Observer whose 30382 `d=<account>` the TA relay holds re-signs it at rank 0 (the relay is asked only about this environment's signers, read from the stored `assistant_pubkey`, 200 per REQ at a limit of twice that; an answer that fills the limit reads as truncated). Only when the relay can't be read does `last_published_pubkeys` decide, a scan of every Observer's blob. Only the selected Observers' nsecs are decrypted. Its stored scores are cleared (`scores_cleared`), and the outcome (counts, or the error) is recorded on the row as `last_zero_report`, which admin `GET` shows. `PUT` starts it (`zero_now`; one zeroing per account per process, a second request joins it) and answers at once, pending: the admin tab polls `GET` until it lands. `fetch_proof_event` asks every relay at once and takes the first valid copy. `retry_due_zeroings` (the leader-locked `cronjobs/retry_compromised_zeroing.py`, every minute) re-runs one that never reported 2 min after it was asked for (its pod died) and one that failed or was incomplete 10 min after it ran. The pipeline keeps it there on every run (`upload_nostr_events.pin_compromised`, the Scorecard writer). What it rates counts for nothing: zeroing also cuts its own outgoing FOLLOWS / MUTES / REPORTS / DESIGNATES edges in Neo4j (`cut_outgoing_ratings`), so the worker's follow walk stops at it; the strfry ingest ignores its kind 3/10000/1984/5/10040 from then on (`compromised_authors`, a 30 s in-process cache; offline backfill scripts don't check it, so re-run the zeroing after one); each calc request carries the marked keys as `compromised_pubkeys` and the worker holds them at Influence 0, overriding a designation pin. A compromised Observer gets no run: the scheduler skips it and `create_brainstorm_request` answers 409 (the worker refuses one queued earlier with `COMPROMISED_OBSERVER`). `add_compromised` / `remove_compromised` commit themselves (see **Transactions**). |
| `compromised_authors.py` | 75 | Two key sets cached in-process for 30 s: `held_authors()` (compromised and blocked) for the strfry ingest and onboarding, `compromised_authors()` for `/user/{pubkey}/overview`'s public `compromised`, which must never be true for an account that is only blocked; a failed read keeps the last set. `compromised_service` forgets it on add/remove. |
| `blocked_service.py` | 100 | Blocked accounts (`blocked_pubkey`, admin-managed via `/admin/blocked`): our services don't show them and every Observer asserts them at rank 0, through `compromised_service.zero_now`. **Private**, unlike the compromised list: the public `/blocked` check says yes or no, never why; the row keeps a case number, never what the account did. |
| `label_service.py` | 300 | Account labels (`account_label`, `label_campaign`): what the labelling service finds is a proposal; an admin, or a campaign an admin confirmed, makes it stand. `LABELS_ENFORCE` holds scam and impersonation at 0 in every run (never the run's own Observer, and their follows stay in the graph, so it can be undone); `LABELS_PUBLIC` tells readers and opens appeals. An admin's decision is never overwritten. |
| `mcp_oauth_service.py` | 1104 | The Brainstorm MCP's OAuth 2.1 authorization server ([ADR public-mcp/0001](../../engineering-team/decisions/public-mcp/0001-brainstorm-mcp-and-oauth.md)): public registration and client metadata documents (`resolve_client`, cached in Redis 1 h), the authorize check (`start_authorization`: `AuthorizeRefused` — a page, never a redirect — until the client and its exact callback stand, loopback on any port; then `AuthorizeRedirect` with `error=` to a loopback or app callback, and still a page for a web one, so the domain is no open redirector; metadata-document fetches limited per IP), registration bounded (`MCP_MAX_UNUSED_CLIENTS` → 503, callbacks ≤ 10 and ≤ 2 KB), the pending request and the one-time code in Redis by hash, spent with GETDEL (`decide`, `exchange_code`), the grant made at the exchange, rotating refresh tokens with reuse detection and a retry grace (`refresh`: the grant found by any of its tokens, then locked by id and read fresh, so refreshes of one grant run one at a time; the previous token within `MCP_REFRESH_REUSE_GRACE_SECONDS`, once per rotation, gets a *sibling* beside the rotation's token, the first of the two used wins and the other is retired; a second retry, or a retired token, ends the grant; ADR D15), `revoke`, the person's Connected apps (`list_connected_apps`, `disconnect_app`, which commits before its 204), and `verify_mcp_grant` (after the router's JWT check and per-person limit: one statement, the grant joined to the person's `brainstorm_nsec` row — session version from PostgreSQL, never the cache, plus the scores' time and saved preset, carried on as `McpCaller.account` so tools don't read them again — then a commit on success, so no connection idles in a transaction through the tool; ADR D5). Commits before it answers (see **Transactions**). Never logs a code, id or token. `STORE_UNAVAILABLE` (PostgreSQL or Redis out of reach, a pool timeout included) is what the token endpoint and `/mcp` answer 503 for; an exchange that passed every check and then hit one puts its code back (ADR D17). Retired refresh tokens older than the refresh lifetime are forgotten at a rotation (`retired_refresh_times`, D15). |
| `mcp_redirect_uris.py` | 227 | **Pure, no I/O.** The MCP's OAuth callbacks (ADR public-mcp/0001 D7, D13): `redirect_kind` (`web` https, `loopback` http on localhost/127.0.0.1/[::1], `app` a private-use scheme, reverse-DNS or in `MCP_APP_SCHEMES`, off the blocklist (exact names, and the families `ms-`, `itms`, `x-apple` and browser launchers, `is_blocked_scheme`); anything that would only match after normalising is refused), `redirect_uri_matches` (exact; loopback on any port), `redirect_host` (what the consent page and Connected apps show; an opaque app callback whole, without its query) and `with_params` (parameters after the callback byte for byte). |
| `mcp_client_metadata.py` | 221 | Fetches a client ID metadata document without an SSRF hole: https:443 and a DNS name only, resolved here and refused unless every address is public, then connected to a checked address with the name as SNI and Host, the next one when it refuses the connection or doesn't take it in 2 s (IPv4-mapped and NAT64 addresses checked as IPv4; IPv4-compatible, 6to4 and Teredo refused); no redirects, no proxy, 5 s, 64 KB counted raw, uncompressed only (`Accept-Encoding: identity`, any other `Content-Encoding` refused unread). One module-level TLS context (`_TLS_CONTEXT`) for every fetch, a new client per fetch (its pool is keyed by address, not SNI). |
| `ai_quota.py` | 311 | The AI gateway's quota ([ADR ai-gateway/0001](../../engineering-team/decisions/ai-gateway/0001-a-metered-soundai-gateway.md)): `admit` (the reader's lock, their Policy, `used` in its rolling window, then `uncapped` / `under_limit` / `grace` — within `AI_QUOTA_GRACE_SECONDS` of the same caller's `under_limit` call, never for a limit of 0 or for caller `reader` (ADR ai-gateway/0002 D9) — or `QuotaRefused` with the reset time; the reservation inserted and committed before SoundAI is called), `settle` (once, never raises: a failure leaves the row in flight at its reservation, logged), `usage_summary` and `admin_usage_view` for the reads. A store that can't be used (`STORE_ERRORS`: asyncpg's `OSError`s, SQLAlchemy errors, timeouts; and `execute_db_statement`'s 500) and a reader with no Policy are `AiUsageUnavailable`, the routes' 503: metering never fails open. The pure rules (`admission_decision`, `reset_at`, `reservation_for`) are separate. Commits itself (see **Transactions**) |
| `ai_metering.py` | 206 | **Pure, no I/O.** What a gateway call cost: OpenAI's `usage` read strictly (`read_usage`: two non-negative ints, never a bool), the estimate at ⌈chars/4⌉ (`estimate_tokens`, `charge_for`), `StreamMeter` (an SSE stream as it passes, each byte looked at once: lines split anywhere, one past `MAX_STREAM_LINE_BYTES` (1 MiB) counted as text and never held, the last `usage` frame, text in `content` / `reasoning_content` / `reasoning` and each tool call's `function.name` / `arguments`, `[DONE]`) and `BodyMeter` (a non-streamed body, parsed up to 8 MiB; past that, or unparseable, all of it counts as text) |
| `report_relay_service.py` | 90 | Reads an author's surviving kind-1984 back from the internal relay (REQ over websocket). Returns `None` for *unknown* vs `[]` for *no reports* — see `../message_queue_tasks/CLAUDE.md`. |

## Conventions

### Naming

Functions look like `<verb>_<noun>_<context>`. No `_on_db` suffix here (that's
a repo-only signal). Routers expose them under whatever HTTP shape they want.

### Errors

Services raise `HTTPException` directly, with a **plain string** in the `detail`.
Routers don't translate. That's why error handling lives close to the domain logic.

`ErrorResponseSchema` is declared as the error model on a few `/user` routes'
`responses={...}`, but **nothing raises it**. Every error path is a plain string
but one: `POST /user/graperank`'s 409, whose `detail` is
`{"code": "FOLLOWS_NOT_READY", "message": ...}` so the UI can tell it apart (the
UI's shared extractor reads `message` out of an object `detail`). Write plain
strings until the envelope lands, and keep them fit to show a user: some are
surfaced verbatim in a toast.

Making the envelope real is worth doing — it is what those `responses={...}`
declarations already promise — but it is one change across every raise site plus the
clients' extractor, not something to start one endpoint at a time. Half-migrated, the
clients face two shapes and cannot tell which they have.

Prefer input validation in the request schema over hand-rolled checks: the
framework then answers 422 with a field-level body, which is more useful than a
400 carrying a sentence. `CreateShortUrlBody` is the reference.

Schema for errors: [`app/schemas/error_codes.py`](../schemas/error_codes.py)
and [`request_response_schemas.py`](../schemas/request_response_schemas.py).

### Transactions

Services open the session and pass it to repo functions:

```python
async with db_session() as db:
    obj = await create_brainstorm_request_on_db(db, ...)
```

If you need cross-repo atomicity, keep both calls inside one `db_session()`.
Repos don't commit; the context manager does.

**Declared exception: the billing subsystem commits explicitly**, in
`billing_service`, `billing_sync_service` and `flash_webhook_service`. Two
reasons, both structural rather than stylistic:

- The webhook receiver must have the event *durably recorded before it answers
  200*. Flash retries a delivery only a few times and then never replays it, so
  an event lost between the acknowledgement and a later commit is lost for good.
  Relying on dependency-teardown ordering for that is too subtle to be safe.
- The periodic jobs commit per item, so a crash forty rows into a batch keeps
  the thirty-nine already done. Every one of those writes is idempotent, so
  partial progress is strictly better than an all-or-nothing batch.

**Also `session_service.revoke_sessions`**, for the same kind of reason: the bump is
written through to the Redis cache, and that write must follow the commit — cached
before it, a rolled-back bump would leave the cache ahead of the database.

**Also the Treasure Map press** (`self_map_service._save_choice`), for the webhook's
reason: its 200 reports the customer's choice as saved, so the choice is written
only once the publish has succeeded and is committed before the answer. Left to
`get_db`, which commits only after the response is sent, a failed commit would follow
a 200.

**Also `compromised_service.add_compromised` / `remove_compromised` and `blocked_service.add_blocked` / `remove_blocked`**: the row is what
every later run reads to hold the account at 0, so it is committed before the admin
route zeroes it and answers, not left to `get_db`.

**Also `auth_service.verify_nostr_auth_challenge`**: the JWT must not be minted before
a new account and its `login_client` / `signup_client` rows are durable. Left to
`get_db`, which commits only after the response, a failed commit would follow a token
for an account that doesn't exist.

**Also the MCP's OAuth server** (`mcp_oauth_service`): a token answer hands the client a refresh token whose hash
must already be stored, and a refusal that ends a grant (a reused code or refresh token) must have ended it before
the client hears no. Left to `get_db`, a failed commit would follow tokens that don't exist. `my_preset`'s set
(`routers/mcp/tools.py`) commits before it says the preset changed, for the Treasure Map's reason.

**Also the AI gateway's quota** (`ai_quota.admit` / `settle`): the reservation must be durable before SoundAI is paid, or a second call could be admitted against the same allowance, and the settlement runs after the response has been sent, when no request session is left. The chat route takes no `get_db` session at all.

Don't extend this to new subsystems without the same kind of reason.

**A best-effort write** goes inside a savepoint too.
`login_client_service.record_login_client` is the one exception to "writes must
succeed" (BIBLE § 3): attribution is not source of truth for a login, so a failed
write is logged and rolled back to the savepoint, and the login goes on. A
`signup_client` lost that way stays null.

**Retrying a write that may violate a unique constraint** goes inside a
savepoint, or the failed statement poisons the surrounding transaction:

```python
async with db.begin_nested():          # savepoint
    row = await insert_thing_on_db(db, ...)
```

`shorturl_service.create_short_url` is the reference: it retries on a code
collision, and on an *entity* collision (same `(kind, entity_key)`) re-reads the winner's row instead of
retrying. Don't invent a second pattern for this.

### Concurrency

Heavy fan-out → `asyncio.gather` with `return_exceptions=True` and explicit
log + count of failures. Don't propagate single-item failures to the whole
batch unless the domain says so.

`nsec_encryption_service.py` is the textbook example: it processes rows in
chunks, gathers, counts ok/fail, logs, and moves to the next chunk.

### State of `nsec_encryption_service`

Uses a module-level `_rotation_in_progress: bool` to enforce "one rotation at a
time" — the router returns 409 if it's already running. Suitable for a single
process; if/when you horizontally scale the server, push this flag into Redis.

## Per-service highlights

### `auth_service.py`

- `generate_nostr_auth_challenge(pubkey)` → a nonce stored in Redis (`nostr:challenge:{nonce}` → pubkey, 5 min).
- `verify_nostr_auth_challenge(db, request, pubkey, signed_event)` → checks the kind-22242 login event, consumes its challenge (GETDEL), rate-limits only verifies that would create an Observer (`request` is for the client IP), records the login's client through `login_client_service` (`client` tag, else `Origin` host, else unknown) in `login_client` and, for a new Observer, `brainstorm_nsec.signup_client`, commits, then mints the JWT via `app/utils/auth/auth_util.py`.

### `user_service.py`

- Owns the throttle: `_should_block_graperank_trigger(...)` checks `last_time_triggered_graperank` against `settings.block_frequent_graperank_requests_minutes`.
- Composes `user_repo` reads (graph + Scorecards) with Postgres (history). `/overview`, `/stats` and `/connections` go through `house_answers.answer_for`: a new parameter must join its `question`. Avoid round-tripping per-section — there's a single `get_all_section_stats` for that.
- `get_user_overview` needs a `verified_line` (the observer's preset cutoff); `get_user_rank_and_counts` is the lean alternative for callers wanting only a rank + the raw counts, which takes no line and so needs no preset read. ORE-02 uses it.
- Manages the **observer key** for graph queries: defaults to `settings.periodic_graperank_pubkey`, else hardcoded fallback `be7bf5de068c1d842ed34a7c270507ec940f5ea51671cfd062a95e9d09420d0a`.
- Publishes the assistant kind-0 via `assistant_profile_service`.

### `brainstorm_request_service.py`

- `create_brainstorm_request(...)` reads the Observer's algorithm (`brainstorm_nsec.score_algorithm`, `graperank` unless moved; `score_tuning.run_algorithm` scores `graperank` with `STANDARD_SCORE_ALGORITHM`), resolves preset + custom params, snapshots all of them onto the row, creates it in WAITING, returns the public-facing dict.
- `update_status_*` wrappers around the matching repo setters with the right error → schema mapping.
- Result attach lives here, not in the consumer, so retries are idempotent.

### `nsec_encryption_service.py`

- `verify_encrypted_nsec(...)` walks all rows, tries to decrypt each, returns `{ok, fail}`. Used by `/admin/nsec-encryption/verify`.
- `rotate_encryption(...)` (background task) does decrypt-with-old → re-encrypt-with-new for every row that's still on the old key. Idempotent: rows already on the new key are skipped.
- Both functions read keys from `settings.nsec_encryption_key` / `settings.nsec_encryption_key_previous`.

### `shorturl_service.py`

- `create_short_url(db, kind, entity_key, relays)` → `CreatedShortUrl`. Input is already validated and normalised by `CreateShortUrlBody`, so this returns the existing code for that entity (stored relays untouched — first mint wins) or mints a new one. Idempotent via a unique constraint on `(kind, entity_key)`; a concurrent double-mint is resolved by re-reading the winner's row, not retried.
- `get_short_url_entity(db, short_code)` → `ShortUrlEntity` (`kind`, `key`, `relays`, `path`), 404 if absent. Normalizes the code first (uppercase + Crockford folding).
- Storage is Postgres via `app/repos/short_url_repo.py`. Redis holds only the rate-limit counter. Layout in [`../routers/shorturl/CLAUDE.md`](../routers/shorturl/CLAUDE.md).

## Adding a new service

1. New `<topic>_service.py` here. Public functions are `async`.
2. Pull repo functions via `await ..._on_db(db, ...)`. Don't write raw SQL/Cypher in a service.
3. Raise `HTTPException(status_code=..., detail="a plain sentence")` for
   client-visible failures — see **Errors**. Validation belongs in the request
   schema, not here.
4. Router file calls `await my_service.do_thing(...)` and returns the wrapped response — see [../routers/CLAUDE.md](../routers/CLAUDE.md).

## Trusted Lists (`tagging_parse.py`, `trusted_list_build.py`, `trusted_list_service.py`)

Four modules, split so the decision logic is testable without any backend.
One run builds all three kinds: 30392 for the people a Tag is applied to, and
30393 (events by id) / 30394 (by coordinate) for tagged content, one list per
Tag and *tagging target* (an event kind, or one DList).

| Module | Contains | I/O? |
|---|---|---|
| `tagging_parse.py` | kind-39999 parsing: tag elements, pubkey taggings, tagging headers and event taggings (told apart by `z`; the last two count for any of `tagging_honored_namespaces`), polarity bucketing, `LEGACY_Z_TAG_PUBKEY` | none |
| `tagging_target_service.py` | what was tagged: D2's target rule (`resolve_target`, pure) and the lookups behind it (`Lookup`, over `trusted_list_target_relays` plus the tagging's hint, dialled only when it is a public `wss://` host; every answer's signature is checked). Lookups by event id are cached forever in `nostr_tagged_event`; coordinates are fetched fresh every run | relay |
| `trusted_list_build.py` | membership predicate, member ordering, the 30392 and 30393/30394 tag/content composition, `d`-tag identity, the kind-name table for titles (`KIND_NAMES`, this server's own) | none |
| `trusted_list_service.py` | the per-Observer pipeline: read → rank-filter → dictionary → lookups → publish → retract. `plan_content_lists` is the pure content dictionary | Postgres, Scorecard database, relay |

**`LEGACY_Z_TAG_PUBKEY` is not a signing key.** It is tapestry's wire-binding
literal used *only* to compose `z` tags. Changing it orphans historical taggings
on every Brainstorm/Tapestry deployment. Never substitute the assistant pubkey.

**Failure policy is asymmetric on purpose.** Postgres/Scorecard failures abort the
run *before* anything publishes — a silently empty dictionary would publish
signed claims that people belong to nothing. Relay failures are per-tag and
never abort; a tag whose publish failed keeps its `d` slot marked current so the
retraction pass cannot wipe the healthy list still on the relay.

**Each kind's view is trusted on its own.** People lists need pubkey taggings
held; content lists need event taggings held *and* every configured lookup
relay to answer (a hint relay failing doesn't count). An untrusted view
publishes and retracts nothing of its kind, while the other kind goes ahead.
A failed read of the live slots retracts nothing of any kind. A content slot
is retracted with the identity tags read off the live event (`source-tag`,
`tagging-target`, title), never parsed from its `d`; one missing them is left
in place.

See `engineering-team/decisions/trusted-lists/0001-trusted-lists-from-taggings.md`
and `0002-trusted-lists-of-tagged-content.md`.
