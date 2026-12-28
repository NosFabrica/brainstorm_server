# app/db_models

SQLAlchemy 2.0 ORM model definitions for PostgreSQL. Everything lives in
[`__init__.py`](__init__.py) — there are no per-table files (yet).

Read this once, then trust the imports. Tables are managed by Alembic (see
[../../alembic/CLAUDE.md](../../alembic/CLAUDE.md)) — **do not** call
`Base.metadata.create_all()`.

## Base and conventions

- `Base = DeclarativeBase + AsyncAttrs` — every model subclasses this.
- `TimestampMixin` — adds `created_at` / `updated_at` (server-side `func.now()` + `onupdate=func.now()`) and auto-derives `__tablename__` from the class name lowercased. Most tables use it; `GrapeRankPresetHistory` does not (history rows are immutable).
- Enums of values that show up as VARCHAR(128) columns (e.g. `BrainstormRequestStatus`) — model-side enums, not Postgres ENUMs. Cheap to add new states without a migration.

## Tables

### `BrainstormRequest` — `brainstorm_request`

The GrapeRank job ledger. One row per requested run.

| Column | Type | Notes |
|---|---|---|
| `private_id` | int PK | autoincrement |
| `password` | str(128) | random, `generate_secure_password` default — gates webhook callbacks |
| `status` | str(128) | `waiting \| ongoing \| success \| failure` (overall) |
| `status_ta_publication` | str(128) | same vocabulary, publishing-to-Nostr stage |
| `status_internal_brainstorm_publication` | str(128) | internal publication step, nullable |
| `count_values` | text | lightweight per-bucket counts (per-hop/confidence), used by admin lists. A snapshot of the run: bucketed against the verified line from that run's own `graperank_params`, so it stays comparable with what `/stats` showed at the time even if the observer later changes preset |
| `error` | JSONB | structured error info (algorithm code + message) when status==failure |
| `parameters` | text | JSON-encoded algorithm parameters |
| `algorithm` | str | the score algorithm the run names, snapshotted from the Observer's `score_algorithm` when the request is created (`graperank` so far) |
| `algorithm_revision` | int, nullable | the revision of that algorithm that scored the run, from the worker's summary; it goes up only when scores can change |
| `pubkey` | str | observer pubkey the run was for |
| `graperank_preset_used` | str | `DEFAULT \| PERMISSIVE \| RESTRICTIVE \| CUSTOM` |
| `graperank_params` | JSONB | snapshot of the resolved 11-float params at run time |

Status transitions are owned by `brainstorm_request_repo` setters.

Indexes: `(pubkey, created_at DESC)` for one person's runs, `(created_at DESC)` for the admin lists, and two partial
ones on `updated_at` for the Scheduler's cycle: runs in the pipeline and failed runs. Their conditions repeat
`in_pipeline_condition` and `failed_run_condition` (`repos/brainstorm_request_repo.py`): change them together, or the
Scheduler reads the whole table again.

### `BrainstormNostrRelayTransfer` — `brainstorm_nostr_relay_transfer`

Per-kind cursor for the relay-sync workflow (see
[../nostr_event_transferer/CLAUDE.md](../nostr_event_transferer/CLAUDE.md)).

| Column | Type | Notes |
|---|---|---|
| `kind` | int, **UNIQUE** | the only kind we'd ever resume; uniqueness enforced |
| `completed` | bool | initial backfill done? |
| `oldest` | int (epoch s) | resume cursor for incremental sync |
| `events` | int | cumulative count for telemetry |
| `started_at` | float (epoch s) | when the current backfill kicked off |

### `BrainstormNsec` — `brainstorm_nsec`

Per-user state. Pubkey is the PK (one row per user).

| Column | Type | Notes |
|---|---|---|
| `pubkey` | str PK | the **user** pubkey (Nostr login) |
| `nsec` | str | legacy plaintext nsec for the brainstorm-assistant pubkey — kept for back-compat |
| `encrypted_nsec` | str | preferred storage (Fernet, see `app/utils/encryption.py`). Repo decrypts transparently. |
| `last_time_triggered_graperank` | DateTime | last time the user *asked* for a run |
| `last_time_calculated_graperank` | DateTime | last time a run *finished* (SUCCESS) |
| `graperank_preset` | str | `DEFAULT \| PERMISSIVE \| RESTRICTIVE \| CUSTOM` |
| `graperank_custom_params` | JSONB | the user's CUSTOM params (used only if `graperank_preset == "CUSTOM"`) |
| `last_published_pubkeys` | bytes (LargeBinary) | concatenated 32-byte hex pubkeys, no separator — see [../repos/CLAUDE.md](../repos/CLAUDE.md) for the safe accessors |
| `last_published_graperank_request_id` | int FK → `brainstorm_request.private_id` | back-link to the latest publishing job |
| `treasure_map_on` | bool, default false | the customer's choice for their Assistant's Treasure Map (its own kind 10040): list its live duties, or none. Written only by `POST /user/assistantTreasureMap` |
| `signup_client` | str(255), nullable | the `login_client.client` of the login that created the account; null when created another way. Written once, by `login_client_service` |

**Watch out**: the `nsec` *vs* `encrypted_nsec` duality is a migration artefact. New code should write `encrypted_nsec` and ignore `nsec`. The repo helpers handle the fallback for old rows.

### `LoginClient` — `login_client`

Which clients each user logs in from: one row per `(pubkey, client)`, upserted
by every `/verify` (`login_client_service`, via `repos/login_client_repo.py`). Read by
the admin users list (`last_client`) and `GET /admin/users/{pubkey}/clients`.

| Column | Type | Notes |
|---|---|---|
| `id` | bigint PK | identity; breaks `last_seen` ties |
| `pubkey` | str FK → `brainstorm_nsec.pubkey` | `ON DELETE CASCADE` |
| `client_tag` | str(64), nullable | the login event's `client` tag, cut to 64 |
| `origin_host` | str(255), nullable | the request's `Origin` host |
| `client` | str(255), generated | `coalesce(client_tag, origin_host)`, stored. Null = unknown |
| `login_count` | int, default 1 | bumped on every login from that client |
| `first_seen` / `last_seen` | DateTime | naive UTC |

UNIQUE `(pubkey, client)` **NULLS NOT DISTINCT**, so unknown logins share one row too.

### `CompromisedPubkey` — `compromised_pubkey`

Accounts whose key is compromised. Every Observer asserts them at rank 0, and no
run publishes, stores or whitelists a real score for them
(`services/compromised_service.py`). Admin-managed (`/admin/compromised`).

| Column | Type | Notes |
|---|---|---|
| `pubkey` | str PK | hex |
| `proof_event` | JSONB | the event proving the compromise, **whole**, id and signature checked: whoever holds the key now can delete it from the relays |
| `proof_event_id` | str | its id (hex), for listing |
| `successor_pubkey` | str, nullable | the owner's new key (hex), once known |
| `successor_event_id` | str, nullable | the new account's post about the move (hex id); only an id, since the compromised key can't delete it |
| `compromised_since` | timestamp, nullable | from when the key may have been in someone else's hands (naive UTC), when the admin knows it; the public `since` falls back to `created_at` |
| `zero_requested_at` | DateTime | when a zeroing was last asked for (every `PUT`; a `PATCH` of successor/note doesn't move it). Pending while `last_zeroed_at` is older |
| `last_zeroed_at` / `last_zero_report` (incl. `edges_cut`) | DateTime / JSONB, nullable | the last zeroing's outcome (counts and `complete`, or `error`): it runs after the admin route answers, so this is where it shows |
| `reason` | text, nullable | free-form note |
| `added_by` | str, nullable | the admin pubkey that last set the row |

### `LabelCampaign`, `AccountLabel`, `AccountLabelHistory`

What accounts are labelled (`services/label_service.py`): campaigns (posts many accounts share), one row per
account and label as it stands now, and every change, only ever added to. Only a `confirmed` label has an effect,
and only behind `LABELS_ENFORCE` / `LABELS_PUBLIC`. `decided_by` is an admin's pubkey, or `service` / `campaign`,
the two a later finding may overwrite. A `private` label holds the key and nothing else: never add why.

### `BlockedPubkey` — `blocked_pubkey`

Accounts our services don't show (`services/blocked_service.py`), held at rank 0 like the
compromised ones. **Private**: no reason, event id, link or text is kept, by design. Don't add a
column for one; it belongs in the case file.

| Column | Type | Notes |
|---|---|---|
| `pubkey` | str PK | hex |
| `case_ref` | str, nullable | our own case number |
| `added_by` | str, nullable | the admin pubkey that last set the row |
| `zero_requested_at`, `last_zeroed_at`, `last_zero_report` | | as on `CompromisedPubkey`; an account on both lists has one zeroing, recorded on both |

### `GrapeRankPreset` — `graperank_preset`

11-float parameter row per builtin preset (DEFAULT / PERMISSIVE / RESTRICTIVE).
PK is the string id (e.g. `"DEFAULT"`). Seeded by migration; mutated only via
the admin endpoint.

### `GrapeRankPresetHistory` — `graperank_preset_history`

Append-only audit log. Same 11 params plus `change_type`, `changed_by`,
`changed_at`. No `updated_at` — history rows don't mutate. Repos in
`app/repos/graperank_preset_repo.py` enforce the append.

### `BillingPlan` — `billing_plan`

A **way to buy a policy**. Data rather than config: dev and production are separate
Flash vaults with different UUIDs, so the mapping travels with the database. There
is **no tier column** — the policy a subscriber holds *is* their tier, and several
plans may sell one policy (monthly beside yearly, a replacement beside the row it
retires) with all of them granting identically.

A **mapping and nothing more**. Price, currency, billing period, name, ordering and
copy used to be transcribed here by hand, because Flash had no way to read a plan
back; `GET /services/{id}` returns them now, so those columns are gone. What is left
is what Flash cannot know. Don't add one back.

| Column | Type | Notes |
|---|---|---|
| `flash_service_id` + `flash_plan_id` | str, **UNIQUE together** | Flash's own identifiers; how an inbound subscription is matched to a plan |
| `scheduling_id` | int FK → `scheduling.id` | the policy this plan grants — the *rule*, and the tier |
| `is_active` | bool | whether **we** sell it — not Flash's `status`, which says whether *they* offer it; we may map only a subset. Sellable and nothing else: never filtered in the entitlement lookup — doing so made retiring a plan freeze and un-revoke everyone on it |

### `UserSubscription` — `user_subscription`

Why a user is on the tier they're on, one row per pubkey. **Never consulted to
decide whether someone is paid** — that is the scheduling assignment, and Flash's
API is the authority.

| Column | Type | Notes |
|---|---|---|
| `granted_scheduling_id` | int FK → `scheduling.id`, nullable | what we *actually granted*, distinct from `billing_plan.scheduling_id` (the rule). They diverge the moment a plan is retuned; revocation removes this, and the divergence report compares it against the live assignment |
| `flash_status` | str | Flash's status **verbatim and unvalidated** — their set is documented as open, so an unrecognised value must land here intact rather than be coerced |
| `current_period_end` / `cancel_effective_date` | DateTime | when entitlement lapses |
| `portal_url` | str, nullable | where Flash says to manage this subscription, **stored as read rather than derived** — deriving it would put our spelling of their routing on the page, and re-asking them would put every signed-in view behind their API. Null until a row's next sync |
| `pricing_amount_minor` / `pricing_currency` / `pricing_billing_interval` | nullable | Flash's `pricingSnapshot`: what **this** subscriber is charged, as at the moment they bought. Stored because the only other source is the plan catalogue, which answers what is on sale *today* — so repricing a plan would rewrite what everyone already on it is told they pay while Flash went on charging the old amount. Null is **unpriced, never free**, and the card says nothing rather than a different number. Null until a row's next sync |

### `FlashWebhookEvent` — `flash_webhook_event`

An **inbox, not a ledger**. Never read to decide who is paid; it exists to collapse
Flash's retries, recover events we acknowledged then dropped, and preserve statuses
we don't yet map. Rows commit *before* the webhook is acknowledged — Flash stops
retrying after a few attempts and never replays.

| Column | Type | Notes |
|---|---|---|
| `dedupe_key` | str **UNIQUE** | identity of one delivery; the constraint is what makes a retry a no-op |
| `event_timestamp` | DateTime | when the event *happened*, from Flash's body — the ordering signal |
| `delivery_timestamp` | int | when Flash *attempted delivery*, from the signature header. Orders nothing: a retry of an old event carries a newer value |
| `processing_started_at` / `processed_at` / `attempts` | — | claimed/finished markers. The webhook path sets `processing_started_at` **at insert** — it is the worker — or the sweep would treat every in-flight delivery as abandoned |
| `payload` | JSONB, **nullable** | Flash's delivery, kept whole: *it* carries no personal data (verified against every event held and the documented schema), so nothing in it expires. The database as a whole does — `support_ticket` holds email addresses and user-written text, and there is no erasure path — so this justification covers the payload only. Nullable only for the row shape; nothing nulls it — a payload still waiting to be applied must stay replayable. See [`docs/flash/lifecycle.md`](../../docs/flash/lifecycle.md) |


### `ShortUrl` — `short_url`

Share links: a short code standing in for an entity `(kind, entity_key)`. Why
Postgres, not Redis: [ADR 0002](../../docs/adr/0002-short-links-in-postgres.md).

| Column | Type | Notes |
|---|---|---|
| `id` | int PK | autoincrement |
| `short_code` | str(32) UNIQUE | Crockford base32, 8 chars today. **Variable-length on purpose** — the generated length may change and already-shared codes must keep resolving, so nothing may infer a width from it. The UNIQUE constraint supplies the lookup index; no separate one |
| `kind` | str(16) | `profile` / `event` / `address` / `hashtag` / `tag` |
| `entity_key` | str(512) | normalised key for the kind (see `utils/shorturl_entities.py`) |
| `relays` | JSONB | relay hints, default `[]`; set by the first mint, never rewritten |

UNIQUE `(kind, entity_key)` is what makes minting idempotent: a concurrent
double-mint loses the race in the database rather than creating a second code
for the same entity.

### `PasskeyVault` — `passkey_vault`

A passkey-locked copy of a user's key, so a synced passkey can sign them in on a
new device. One row per passkey. The server cannot open `blob`; why it holds one
at all: [ADR 0005](../../docs/adr/0005-passkey-vault.md).

| Column | Type | Notes |
|---|---|---|
| `credential_id_hash` | str(64) PK | sha256 of the raw credential id, hex: a fixed-width key whatever the id's length |
| `credential_id` | str(1024) | the raw id, base64url. Public; listed back to the owner so a new passkey can exclude it (an authenticator otherwise overwrites one with the same user handle) |
| `pubkey` | str(64), indexed | the owner. Every write and delete is scoped to it |
| `credential_public_key` | text | SPKI DER, base64url, from the browser's `getPublicKey()` |
| `alg` | int | COSE alg: -7 ES256, -8 EdDSA, -257 RS256 |
| `blob` | text | the client's sealed record (≤4KB), checked for owner + credential, never decrypted |
| `label` | str(64), nullable | the passkey's provider as the client named it ("iCloud Keychain") |
| `sign_count` | bigint | the authenticator's counter; synced passkeys stay 0. Reset when the public key changes |
| `last_used_at` | DateTime, nullable | last successful open, stamped with the database's `now()` like `created_at` (one clock) |

### `McpClient` — `mcp_client` / `McpGrant` — `mcp_grant`

The Brainstorm MCP's OAuth state ([ADR public-mcp/0001](../../engineering-team/decisions/public-mcp/0001-brainstorm-mcp-and-oauth.md)).
`mcp_client` holds only clients that registered (RFC 7591, public: no secret column); a client known by a metadata
document is never stored. `client_id` is `bmc_` + 22 url-safe characters; `redirect_uris` JSONB, compared exactly.
`ix_mcp_client_created_at`: the registration cap counts only unused registrations the sweep hasn't reached.

`mcp_grant`: one row per connection (one app, one person, one approval; two devices are two grants).

| Column | Type | Notes |
|---|---|---|
| `id` | str(32) PK | the `grant_id` claim of every access token it issues |
| `pubkey` | str(64), indexed | the person |
| `client_id` | str(2048), indexed | a registration's id or a metadata document's URL |
| `client_uri` | str(2048), nullable | the app's homepage, for Connected apps |
| `redirect_uri` | str(2048) | the callback the person approved; Connected apps shows its kind and host |
| `refresh_hash` / `prev_refresh_hash` | str(64), unique / indexed | sha256 of the live refresh token and the one it replaced; the replaced one presented again ends the grant, unless it is the first retry within `MCP_REFRESH_REUSE_GRACE_SECONDS` of `refresh_rotated_at` |
| `refresh_rotated_at` | DateTime, nullable | when `prev_refresh_hash` was replaced; a retry doesn't move it |
| `sibling_refresh_hash` | str(64), nullable, indexed | the second live token a retry within the grace minted (one per rotation); the first of it and `refresh_hash` used wins |
| `retired_refresh_hashes` | varchar(64)[], not null, default `{}`, GIN | every token a sibling's race left unused; presented, it ends the grant. Forgotten at a rotation once older than `MCP_REFRESH_TOKEN_DAYS` (it could refresh nothing). At most 16 within that lifetime (`MAX_RETIRED_REFRESH_TOKENS`), then a retry ends the grant (`refresh_retry_limit`) |
| `retired_refresh_times` | timestamp[], not null, default `{}` | when each of `retired_refresh_hashes` was retired, same order (migration `d2c4f6a8b1e3` dated earlier ones at `refresh_rotated_at`) |
| `refresh_expires_at` | DateTime | sliding: each refresh moves it `MCP_REFRESH_TOKEN_DAYS` out |
| `session_version` | int | the person's at approval; a later bump ends the grant |
| `last_used_at` | DateTime, nullable | written at most every 5 min |
| `ended_at` / `ended_reason` | nullable | `revoked` (by the app, RFC 7009), `revoked_by_user` (Connected apps), `refresh_reuse`, `refresh_retry_limit`, `code_reuse`, `idle`, `sessions_revoked`. Deleted by the sweep 30 days later |

### `SupportTicket` — `support_ticket`

A user's support ticket. `status` / `category` / `last_message_author` are open sets stored as `String`, no CHECK — `SupportTicketStatus` / `SupportAuthor` name the known values. `last_message_at` is **stored**: it is the `ORDER BY` of both ticket lists (`ix_support_ticket_pubkey_last_message_at`, `ix_support_ticket_last_message_at`, both DESC). Naive `DateTime`, like `scheduling`. **Personal data**: `notify_email` (optional) and the user-written `subject`; `diagnostics` is a flat `{label: value}` snapshot capped at the schema layer.

### `SupportMessage` — `support_message` / `SupportEvent` — `support_event`

A ticket's thread and its lifecycle log; both append-only (no `TimestampMixin`), `ON DELETE CASCADE` from the ticket, ordered by `id` via `(ticket_id, id)` indexes. `author` / `actor` are the coarse `"user"` / `"support"` the wire uses; `actor_pubkey` is which human, internal only. The event column is `actor`, not `by` — reserved in PostgreSQL. `SupportEventType` names the known `type`s; open set, no CHECK. `support_message.body` is user-written.

### `AiUsage` — `ai_usage`

The AI gateway's ledger ([ADR ai-gateway/0001](../../engineering-team/decisions/ai-gateway/0001-a-metered-soundai-gateway.md)): one row per chat call, inserted `in_flight` with its reservation before SoundAI is called and settled once the call ends. `admission` (`AiAdmission`: `uncapped`, `under_limit`, `grace`) and `status` (`AiUsageStatus`: `in_flight`, `answered`, `cut_short`, `dropped`, `left`, `failed`, `refused_upstream`, `unreachable`) are `String`, no CHECK. A row counts toward `used` for `reserved_tokens` while in flight and `charged_tokens` after; `estimated` says the charge is ⌈bytes/4⌉ rather than SoundAI's `usage`. No message text, no key. `ix_ai_usage_pubkey_started_at` serves the window sums and the admin's newest-first page. Naive `DateTime`, like `scheduling`.

Its limits are two `scheduling` columns: `ai_token_limit` (int, nullable: null uncapped, 0 no AI) and `ai_token_window_seconds` (int, not null, server default 2592000: a rolling 30 days).

## Adding a new table

1. New `class Foo(TimestampMixin, Base): __tablename__ = "foo"` in `__init__.py`.
2. `alembic revision --autogenerate -m "add foo"` from the repo root.
3. Inspect the generated file in [../../alembic/versions/](../../alembic/versions/) — autogenerate misses things like CHECK constraints, index names, and enum changes. Hand-edit.
4. New repo file in [`app/repos/`](../repos/) (`foo_repo.py`). Don't put queries in services.

## Adding a new column to an existing table

1. Add `Mapped[type] = mapped_column(...)` to the existing class.
2. Generate the migration. Always set `server_default` on non-nullable columns so existing rows don't break the migration.
3. If the column is large, expose it through a `defer(...)` option in the repo, never select it by default.

## Tagging tables (Trusted Lists input)

- **`NostrTagElement`** — a kind-39999 tag declaration. Natural key is the
  *addressable coordinate* `(author_pubkey, slug)`, not the event id: tags with
  the same slug by different authors are distinct elements.
- **`NostrUserTagging`** — an assertion that a target holds a tag. Keyed
  `(asserter_pubkey, d_tag)`, which is what gives each asserter exactly one live
  stance per (target, tag).

- **`NostrTaggingHeader`** — a per-Tag tagging header (ADR `trusted-lists/0002`
  D6). Keyed by its coordinate `(author_pubkey, d_tag)`; names its Tag element
  by coordinate (`tag_author_pubkey` + `tag_slug`) or by `tag_event_id`.
- **`NostrEventTagging`** — an assertion that an event (by id, `target_slot`
  `e`) or an addressable event (by coordinate, `a`) holds a Tag, reached
  through `header_coordinate`. Keyed `(asserter_pubkey, d_tag)`, as above.
- **`NostrTaggedEvent`** — the by-id lookup cache: kind, author, `d`, `z`
  values and `names` of an event looked up by id. Insert-only, never expired:
  an id names one immutable event. Coordinates are never stored.

All but the cache carry `created_at_unix` — the *event's* clock, not ingest
time — because replaceability is decided on it. No reference between them is
an FK: taggings legitimately arrive before the header or element they
reference, and are dropped at read time until they do.
