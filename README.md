# Brainstorm API

This is the HTTP API for Brainstorm

## How to run the project.

- docker run --name my-postgres-db -e POSTGRES_PASSWORD=postgrespw -e POSTGRES_USER=postgres -e POSTGRES_DB=brainstorm-database -p 5432:5432 -d postgres:alpine3.20

- poetry install

- poetry shell

- cp env.example .env

- poetry run alembic upgrade head

- poetry run uvicorn app.api:app --host 0.0.0.0

## How to create a DB migration.

First, modify the DB files

- poetry run alembic revision --autogenerate -m "Your new modification"

## Authenticating (for client apps)

Start at [docs/integrating.md](docs/integrating.md): signing a user in, identifying your app with the `client` tag, and getting the user scored. [docs/authentication.md](docs/authentication.md) has the full auth reference.

## How to check the API project's documentation

Access the URL `http://0.0.0.0:8000/docs`

## How to interact with the DB with an Admin Panel

Access the URL `http://0.0.0.0:8000/admin`

## How to check if the project is fine

- poetry shell

- poe check_all (this is a custom command that runs many checkers)

## How to run the tests

The suite splits into **fast** tests (service-mocked, no external services — the
app's lifespan never runs) and **integration** tests (marked `integration`).
The integration tests need the local stack's Postgres, Neo4j and Redis, a `.env`
pointing at them, and the schema migrated to head. Three of them also need the
stack's strfry relay.

Fast tests — the default, run anywhere:

```bash
poetry run pytest -m "not integration"
```

> Note: `tests/conftest.py` reads `.env` itself, and a value already in `.env`
> or the environment wins over its dummies. Four things in `env.example` matter:
>
> - The fast suite expects `PUBLIC_BASE_URL`'s host to be `localhost`: the Open
>   Ranking tests that sign an NWT use that audience, and any other host fails
>   them. Keep `env.example`'s `http://localhost:8000`.
> - Keep `env.example`'s `FRONTEND_URL`, `http://localhost:3000`, and leave
>   `PASSKEY_ORIGINS` empty, or include that origin in it. One passkey-vault
>   test signs in from that origin, and the vault accepts only the origins in
>   `PASSKEY_ORIGINS`, or `FRONTEND_URL`'s when that's empty.
> - Leave `FLASH_ENABLED`, `FLASH_API_KEY` and `FLASH_WEBHOOK_SECRET` out of
>   `.env`. `env.example`'s values (billing off, both keys empty) fail the
>   billing and Flash tests. Left out, the tests get conftest's dummies, and a
>   server started from the same `.env` keeps billing off, its default.
>
> - Leave `MCP_ENABLED` out of `.env` too (`env.example` has it commented). The
>   fast suite turns the MCP on with a throwaway signing key; `MCP_ENABLED=false`
>   in `.env` would win and unmount `/mcp` and `/oauth/*` under its tests.
>
> And don't source a deployment's `.env` into the shell that runs the tests.

Integration tests run against the one-click deployment's stack (this repo's own
`docker-compose.yml` has only the server and Postgres — see CLAUDE.md § Run
locally). They need a `.env` (or the same values in the environment), because
conftest's dummies don't match the stack's credentials: copy `env.example`,
leave out the three Flash keys as above, and change two values.

- `NEO4J_DB_URL=bolt://localhost:7688`. The one-click stack remaps Neo4j's bolt
  port to host 7688, not 7687, so anything run on the host (pytest, uvicorn)
  needs this. The dockerized server is unaffected: it reaches Neo4j over the
  compose network at `neo4j:7687`.
- `NOSTR_TRANSFER_FROM_RELAY=ws://localhost:7778`, the stack's strfry.
  `env.example` names the public `wss://wot.grapevine.network`, and
  `test_trusted_list_content_publish_integration.py` publishes its test events
  to this relay.

Then start the stores and strfry, migrate, and run only that marker:

```bash
# in ../brainstorm_one_click_deployment
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d postgres redis_strfry neo4j strfry
# back here
poetry run alembic upgrade head    # nothing in tests/ creates the schema
poetry run pytest -m integration
```

The three tests that need strfry are `test_relay_deletions_integration.py` and
`test_trusted_list_publish_integration.py`, which use the TA relay
(`NOSTR_UPLOAD_TA_EVENTS_RELAY`, `ws://localhost:7778` in `env.example`), and
`test_trusted_list_content_publish_integration.py`, which also looks its test
events up on `NOSTR_TRANSFER_FROM_RELAY`. Without strfry, those three fail.

Leave `TRUSTED_LIST_RELAY` unset, as `env.example` does. When it's set, the
two trusted-list tests publish their lists there instead of to the TA relay,
and `env.example`'s comment suggests the public nip85.* relays. The publish
test then fails as well, since it reads its lists back from the TA relay.

The tests empty the tagging tables of the database that `DB_URL` names.
`env.example`'s `DB_URL` names none, so that's the database named after its
user, `postgres`, not the stack server's `brainstorm-database`. A server run on
the host from the same `.env` uses it too.

Every test that reads or writes a score needs `SCORECARD_DB_URL` to name a
second, migrated database (the ones that say so skip without it; the rest
fail); the five in `test_backfill_user_ids_integration.py` skip unless the
graph is empty. Counted on 2026-12-08 with it set, empty stores and no strfry:
267 passed, 3 failed (the strfry ones below). `pytest -m integration -rs` lists every skip and
its reason. To set it without putting it in `.env`:

```bash
docker exec <postgres container> psql -U postgres -c 'CREATE DATABASE scorecard'
export SCORECARD_DB_URL=postgresql+asyncpg://postgres:postgrespw@localhost:5432/scorecard
poetry run alembic -n scorecard upgrade head
poetry run pytest -m integration
```

Without the one-click checkout, plain containers do: `postgres:16` (user
`postgres`, password `postgrespw`) on 5432, `redis:7` on 6379, `neo4j:5`
(`NEO4J_AUTH=neo4j/password`) with bolt published on 7688, and
`ghcr.io/hoytech/strfry` on 7778 with the one-click repo's `strfry.conf`. Where
the container may not raise its open-files limit, strfry exits ("Unable to set
NOFILES limit"): add `nofiles = 0` to that file's `relay` block.

Everything together (the same `.env`, the stack up and the migration run):

```bash
poetry run pytest
```

## How to run everything with docker

The local stack runs from
[brainstorm_one_click_deployment](https://github.com/NosFabrica/brainstorm_one_click_deployment),
checked out next to this repo; its local override builds this server from
`../brainstorm_server`. It can lag this server and leaves out some services
that staging and production run, so expect some tinkering (CLAUDE.md § Run
locally):

```bash
# in ../brainstorm_one_click_deployment
docker compose -f docker-compose.yml -f docker-compose.local.yml up --build
```

## How to deploy to staging

Staging runs images built by CI from branches of this repo, pinned and rolled
out via the [brainstorm-k8s](https://github.com/NosFabrica/brainstorm-k8s)
charts. The full branch/PR/pin workflow — including how to decide whether to
join the current staging branch or start a new cycle — is documented in
[brainstorm-k8s `docs/staging-workflow.md`](https://github.com/NosFabrica/brainstorm-k8s/blob/master/docs/staging-workflow.md).

## Admin routes (`/admin/*`)

All admin routes are gated by JWT auth + pubkey whitelist. Controlled by env vars:

```env
ADMIN_ENABLED=true                        # enable/disable all admin routes (default: false)
ADMIN_WHITELISTED_PUBKEYS=abc123,def456   # comma-separated pubkeys allowed access (empty = blocks all)
```

Requests must include a valid auth token (JWT) and the token's pubkey must be in the whitelist. When the whitelist is empty, all requests are blocked.

### Available admin routes

- `GET /admin/brainstormPubkey/{nostr_pubkey}` — trigger a GrapeRank calculation for any pubkey

## The Assistant runner reads this database

The Brainstorm Assistants' scheduled tasks (NIP-FB) run outside this server:
[`NosFabrica/assistant-runner`](https://github.com/NosFabrica/assistant-runner) wakes a
task's service (the Observer's is in `NosFabrica/the-nostr-observer`), and both decrypt
and sign as the owner's Assistant themselves. This server is never called during a run.
What they share with it:

- **`brainstorm_nsec`**, read the way `app/repos/brainstorm_nsec.py` reads it: `pubkey`,
  `assistant_pubkey`, `encrypted_nsec` (decrypted with the key file; a value already
  starting `nsec1` is used as it is) and, only when that is null or empty, `nsec`
  (`_plaintext_nsec`). Each has its own database role, granted those four columns and nothing
  else of the table; the Observer service's role also owns its own `observer` schema:
  ```sql
  CREATE ROLE assistant_runner LOGIN PASSWORD '…';
  GRANT SELECT (pubkey, assistant_pubkey, encrypted_nsec, nsec) ON brainstorm_nsec TO assistant_runner;

  CREATE ROLE observer_service LOGIN PASSWORD '…';
  GRANT SELECT (pubkey, assistant_pubkey, encrypted_nsec, nsec) ON brainstorm_nsec TO observer_service;
  CREATE SCHEMA IF NOT EXISTS observer AUTHORIZATION observer_service;
  ```
  The roles and the grants are ops', not a migration's. The `observer` schema is the
  Observer service's; this server never reads or writes it. The runner writes nothing.
- **The Fernet key file** (`/run/secrets/nsec_encryption_keys`): this server writes and
  rotates it; they mount it read-only and re-read it when it changes. It must be on a
  volume all three can read.

**Those four columns are a contract.** A migration that renames or drops one, or changes
what they hold (for example moving keys elsewhere, or dropping `nsec` once every row is
encrypted), breaks the runner and the Observer service: change them together.

## GrapeRank request rate limiting

Per-user throttling for `POST /graperank`. When enabled, a user cannot trigger a new calculation if their latest one is more recent than the configured window.

```env
BLOCK_FREQUENT_GRAPERANK_REQUESTS=false        # enable/disable the per-user cooldown (default: false)
BLOCK_FREQUENT_GRAPERANK_REQUESTS_MINUTES=30   # cooldown window in minutes (default: 30)
```

### Updating env vars

No image rebuild needed. Values are read at process startup, so a restart is enough:

1. Update values in `.env` or `docker-compose.yml`
2. Restart the server container:

```bash
# Local dev (brainstorm_server/docker-compose.yml) — service is "web"
docker-compose restart web

# Deployment (brainstorm_one_click_deployment/docker-compose.yml) — service is "brainstorm-server"
docker-compose restart brainstorm-server
```

**Only rebuild if you change code or dependencies:**

```bash
docker-compose build web && docker-compose up -d web
```

## Nsec encryption

Server-generated nsec keys are encrypted at rest using Fernet (AES-128-CBC + HMAC). The `brainstorm_nsec` table has two columns during the transition:

- `nsec` — plaintext (legacy, kept for safe rollback)
- `encrypted_nsec` — Fernet-encrypted version

Read path prefers `encrypted_nsec`, falls back to `nsec`. New rows dual-write.

### Key storage

The encryption key lives in a file, not env vars: `/run/secrets/nsec_encryption_keys` inside the container, bind-mounted **rw** from `./secrets/nsec_encryption_keys` on the host (see `brainstorm_one_click_deployment/docker-compose.yml`). File format: comma-separated Fernet keys, newest first.

The app loads the file into a mutable in-process `MultiFernet` at startup. Rotation rewrites the file and reloads in-place — no signals, no container restart.

### Bootstrap

On first startup, if the key file is missing or empty, the app auto-generates a fresh Fernet key, writes it to the file, and encrypts any pre-existing plaintext rows from the legacy `nsec` column. No manual bootstrap step required.

**Important:** after first bootstrap on a given host, copy `./secrets/nsec_encryption_keys` to your secrets vault. The key file is the only thing standing between `encrypted_nsec` ciphertexts and plaintext recovery — losing it (once the plaintext column is dropped) loses all server-held nsecs.

### Key rotation

Rotation is triggered via a whitelisted admin endpoint. Your pubkey must be in `admin_whitelisted_pubkeys` and `admin_enabled` must be true on the target server.

```
POST /admin/nsec-encryption/rotate    → 202 {"status": "started"}
POST /admin/nsec-encryption/verify    → 200 {"ok": N, "fail": 0}
```

`rotate` is fire-and-forget: it spawns an in-process background task and returns immediately. 409 is returned if a rotation is already running. Progress and errors land in the server logs — see _Later work_ below for the audit table follow-up.

Flow (in `app/services/nsec_encryption_service.py`):

1. Pre-flight: verify every `encrypted_nsec` row decrypts with the current key. Abort if any row fails — refuse to rotate over drifted state.
2. Generate new Fernet key. Atomic-write `<new>,<old>` to the key file, reload in-process. App now decrypts with either key.
3. Re-encrypt every row using the new key.
4. Verify every row decrypts with `<new>` alone.
5. Atomic-write `<new>` to the key file, reload. Rotation complete.

On any failure after step 2, the key file remains `<new>,<old>` so the app keeps working while you investigate.

**After rotation, manually copy the new key file to your secrets vault.**

### Rollback

Since the plaintext `nsec` column is preserved, rolling back is safe:

1. Revert code deploy.
2. Old code reads directly from `nsec` column, ignoring `encrypted_nsec`.

### Emergency: key lost

Back up the key file to a secrets vault after every rotation. As long as the key exists somewhere, nsecs are recoverable.

If truly lost while the `nsec` column still exists: clear `encrypted_nsec`, restart the server (the lifespan bootstrap will generate a fresh key and re-encrypt from the plaintext column). After the `nsec` column is dropped, nsecs become unrecoverable without the key.

### Later work

- **Audit / rotation history table** (`nsec_key_rotation`) — record started_at, finished_at, actor pubkey, status, rows_updated, error. Enables a status-polling endpoint for the rotation task.
- **Chunked re-encryption** — current implementation loads all rows at once; revisit if the table grows large.
- **Drop the plaintext `nsec` column** — separate migration once prod soak confirms `encrypted_nsec` is authoritative.

## GrapeRank preset params

Preset values live in the `graperank_preset` table — one row per preset (`DEFAULT`, `PERMISSIVE`, `RESTRICTIVE`). Seeded by migration with factory defaults. After deploy, the DB is the source of truth; admins edit values via the admin endpoint. Each write also appends to `graperank_preset_history` (append-only audit log).

Reads always hit the DB — no in-process cache. One small indexed PK lookup per brainstorm request creation; trivial cost vs. the rest of request creation. Multi-worker coherent by construction: every worker sees admin writes immediately after commit.

Two enums separate concerns: [`BuiltinPresetTemplate`](app/services/graperank_presets.py) (DEFAULT/PERMISSIVE/RESTRICTIVE) is used as the input type at admin endpoints and the user PUT body, so FastAPI rejects `CUSTOM` at validation. [`GrapeRankPresetTemplate`](app/services/graperank_presets.py) (the same three plus `CUSTOM`) is used for stored state and response schemas where `CUSTOM` is a real possibility.

Pydantic validates the wire shape (`GrapeRankPresetParams`, camelCase, `extra="forbid"` — typos fail fast).

The shape is the contract with the Java worker (`brainstorm_graperank_algorithm`). Java enforces it via Jackson — missing required fields throw and the request is marked `FAILED`.

### Tuning an existing preset (per-deployment)

```
PUT /admin/graperank/preset/{DEFAULT|PERMISSIVE|RESTRICTIVE}
Body: full GrapeRankPresetParams
```

Validates via pydantic, writes the row, appends a history entry with `change_type=UPDATE` and `changed_by=<admin pubkey>`. Subsequent brainstorm requests on any worker read fresh values from the DB.

History: `GET /admin/graperank/preset/{id}/history` (newest first, capped at 100).

### Adding a new param (schema change)

1. [`GrapeRankPresetParams`](app/services/graperank_presets.py) — add `newFieldName: float` (camelCase, matches Java).
2. [`db_models/__init__.py`](app/db_models/__init__.py) — add `new_field_name` column to both `GrapeRankPreset` and `GrapeRankPresetHistory`.
3. [`graperank_preset_repo.COLUMN_MAP`](app/repos/graperank_preset_repo.py) — add the camel↔snake mapping.
4. New alembic migration: `ALTER TABLE` both tables to add the column. Set initial value for existing rows.
5. `GET /user/graperank/presets` auto-includes the new field. No schema edits.

**Java (`brainstorm_graperank_algorithm`):**

6. `GrapeRankParams.java` — add `@JsonProperty(required = true) double newFieldName`.
7. `Constants.java` — add to `DEFAULT_PARAMS` (dev-only, not on prod path).
8. Wire into `GrapeRankAlgorithm.java`.

**Deploy order:** Java first, then Python. Old Java reading a payload with an unknown field is fine (`FAIL_ON_UNKNOWN_PROPERTIES=false`). New Java reading an old payload without the required field throws.

### Removing a param

1. Delete from `GrapeRankPresetParams`, both DB models, and `COLUMN_MAP`.
2. Migration: `ALTER TABLE ... DROP COLUMN` on both tables.
3. Java: delete from `GrapeRankParams` record + `Constants.DEFAULT_PARAMS` + algorithm.
4. Deploy Python first; Java ignores unknown fields.

### Adding a new preset (e.g. `EXPERIMENTAL`)

Static enum on purpose — adding a preset name is a code change, not a config change.

1. Add enum member to both `BuiltinPresetTemplate` and `GrapeRankPresetTemplate` (same string value).
2. New migration: insert row into `graperank_preset` with factory values + a `CREATE` history row.

### Historical request rows

`BrainstormRequest.graperank_params` JSON snapshots are frozen in the shape they were written with. They're never replayed — audit-only. Adding or removing fields does not require backfilling these.

## Scripts

Scripts live in `scripts/` and ship in the server image (`.dockerignore` drops only `test_*.py` files, so the `test_admin_*` smoke scripts stay out). Most run from your local machine; the data backfills can also run inside a server pod.

### Setup

```bash
pip3 install httpx nostr-sdk
```

### `scripts/test_admin_brainstorm_pubkey.py`

Triggers a GrapeRank calculation for a pubkey via the admin endpoint. Authenticates with your nsec, then calls `GET /admin/brainstormPubkey/{pubkey}`.

```bash
# Your own pubkey (local)
python3 scripts/test_admin_brainstorm_pubkey.py

# Another user's pubkey (local) — accepts hex or npub1
python3 scripts/test_admin_brainstorm_pubkey.py --target-pubkey npub1...

# Against staging
python3 scripts/test_admin_brainstorm_pubkey.py --base-url https://brainstormserver-staging.nosfabrica.com --target-pubkey npub1...

# Against production
python3 scripts/test_admin_brainstorm_pubkey.py --base-url https://brainstormserver.nosfabrica.com --target-pubkey npub1...
```

Your nsec will be prompted securely (hidden input). Your pubkey must be in `admin_whitelisted_pubkeys` on the target server.
