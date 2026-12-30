# scripts

Standalone admin / test scripts. Run them with `python -m scripts.<name>` from the repo root (so `app.*` imports resolve).

## Scripts

### `get_admin_token.py`

Mints a JWT for an admin pubkey **without** going through the Nostr auth
challenge. Useful for curling `/admin/*` endpoints during development.

- Reads `settings.jwt_secret_key` and an admin pubkey from `settings.admin_whitelisted_pubkeys` (or CLI arg — check the file).
- Prints the bearer token. Pipe it into a curl `Authorization: Bearer ...`.
- **Don't ship this to prod** — anyone with shell access could mint admin tokens. (Fine in dev because shell access already implies game over.)

### `test_admin_brainstorm_pubkey.py`

End-to-end smoke test for `/admin/brainstormPubkey/{pubkey}`:
- Mints an admin token.
- POSTs to the create/trigger endpoint.
- Asserts the response shape and prints the resulting brainstorm pubkey.

Run after schema changes to `BrainstormNsec` or the create-or-get flow.

### `test_admin_nsec_encryption.py`

Smoke test for `/admin/nsec-encryption/rotate` + `/verify`:
- Mints an admin token.
- Calls `POST /verify` and prints `{ok, fail}`.
- Triggers `/rotate` and polls.

Run after touching `app/services/nsec_encryption_service.py` or `app/utils/encryption.py`.

### `emit_flash_webhook.py`

Signs a Flash webhook and posts it at a running server. There is no Flash
sandbox, so this is how the receiving path gets exercised without paying for a
subscription. Stdlib-only and app-free, so it runs against a deployed host with
no `.env`; `tests/test_flash_webhook.py` asserts its HMAC matches the server's.

Pin `--at` to repeat a delivery byte-for-byte and see the retry path
(`"duplicate": true`); `--skew` a long way to see the replay window reject it;
`--tamper` to see a signature mismatch.

### `check_flash_credentials.py`

Confirms both Flash credentials work, independently, so a failure says which
one. Used at step 4 of a rotation — see
[`../docs/flash/credential-rotation.md`](../docs/flash/credential-rotation.md).
Exit code is 0 only if everything checked passed. Also stdlib-only.

### ORE-05 search helpers (`search_open_ranking.*`)

Ad-hoc tools for poking ORE-05 search against a **deployed** host
(default: staging). They need **no `.env`**; override the target via
`BRAINSTORM_HTTP`. Output is `{pubkey, rank}` only (no names).

- **`search_open_ranking.sh "<query>" [limit] [--pov <hex>] [--algo <id>]`** —
  ORE-05 `POST /search/pubkeys`, **unsigned** (ORE-05 auth is optional and
  currently off). Stdlib-only. `--pov` only matters with a *personalized*
  algorithm, so it auto-selects `relevance-pov` (the default `relevance` is
  global and ignores pov per ORE-01).
- **`search_open_ranking.py --query <q> [--pov <hex>] [--algo <id>] [--sign|--nsec ...]`**
  — same endpoint, but can **sign** an NWT; with server auth on, the signer is forced as `pov` (auto `relevance-pov`). Observer
  priority: signer (when signed) → `--pov` (auto `relevance-pov`) → server
  default. Needs `requests` + `nostr-sdk` (poetry env), like
  `smoke_open_ranking.py`; no `.env` required.

### `trigger_graperank_all.py`

Bulk-re-runs GrapeRank for **every** observer in `brainstorm_nsec` — the backfill
lever for re-asserting every observer's published TAs (e.g. after a new tag).
GrapeRank is expensive per observer, so:

- `--rate N` enqueues/min, `--limit N` cap per run — tune to the worker's throughput.
- Resumable + observable via the `brainstorm_request` table (no fragile state):
  a campaign starts at time T (stored in `--state-file`); an observer is
  *triggered* if it has a `graperank` request since T and *completed* when that
  request hits `success`. Re-running skips already-triggered observers.
- `--status` (counts, no writes), `--dry-run` (preview). Run **inside a
  brainstorm-server pod** (needs `.env` + DB + the graperank worker consuming).

Note: the default observer alone covers anonymous/default search; this is for
refreshing ALL personalized perspectives at once.

A sample instead of everyone: `--observers FILE` (one pubkey a line; the read
comparison's `observers.txt` fits) runs only those, `--assigned` adds every
Observer on an enabled plan of its own (the paid ones), `--source admin` records
the runs as an operator's and uses the admin lane, and `--wait` stays until every
run has ended and exits 1 unless all succeeded. At `--rate 1` the worker keeps
up, so nothing queues. Held by `tests/test_trigger_graperank_all.py`.

### `backfill_designations.py`

Replays every kind-10040 neofry holds through the live ingest handler
(`process_event_kind_10040`), building `DESIGNATES` edges for
designations published before that handler shipped. Reads a `strfry scan` NDJSON
(`--scan -` for stdin; the docstring has the docker/kubectl lines), keeps each
author's newest. Dry-run by default (author + designation counts); `--apply`
writes, serially. Idempotent — each author's edges are replaced whole.

### `backfill_event_taggings.py`

Replays every kind-39999 neofry holds through the live handler
(`process_event_kind_39999`), for the event taggings and tagging headers that
were dropped at parse before their parsers shipped (ADR `trusted-lists/0002`
D10). Reads a `strfry scan` NDJSON (`--scan -`; the docstring has the
docker/kubectl lines). Dry-run by default (counts per shape, unreadable lines);
`--apply` writes. Idempotent — every upsert is latest-wins. Run it after the
release with the parsers is serving. Production runs are confirmed with the
cluster operators first.

### `test_admin_trusted_lists.py`

Smoke test for `POST /admin/trustedLists/{observer}`. `--seed` pushes a tag
element, a pubkey tagging and an event tagging (an article by coordinate, so no
lookup relay is needed) through the real redis ingest; `--verify-relay` reads
the Observer's 30392/30393/30394 lists back. The asserters' Influence is seeded where the
server reads it: the Scorecard database.

### `zero_compromised_ta.py`

Zeroes the scores of the accounts in `compromised_pubkey` now, with no GrapeRank
run, through `compromised_service.zero_compromised` — what `PUT
/admin/compromised/{pubkey}` already does in the background, here with
per-observer output and an exit code. Every Observer holding a 30382 about the
account (per the TA relay, or `last_published_pubkeys` when the relay can't be read)
re-signs it at rank 0;
its stored scores are cleared. Dry-run by default;
`--apply` publishes; `--pubkey` for one account, `--observer <hex>` for one
Observer (TA only); `--db-only` skips the relay read. Exit 1 when a relay read
or publish didn't complete. Run in each environment's brainstorm-server pod.
Idempotent — the pipeline keeps the account at 0 on every later run anyway.

### `backfill_user_ids.py`

Gives every existing `NostrUser` its `user_id` (the id rule: ids committed in the Scorecard
database first, then written to Neo4j). Needs `SCORECARD_DB_URL`. Dry-run by default (counts);
`--apply` reads nodes without an id in pubkey order (`--page`), and writes ids back in
transactions of `--batch` (default `neo4j_write_batch_size`), creating the `pubkey` and `user_id`
uniqueness constraints first. Resumable and idempotent: only nodes without an id are touched.
On heavy nodes each write walks the property list: keep `--batch` small, watch the rows per
second it prints, and never run it alongside a large score write. Nodes whose pubkey is not
64-char lowercase hex are skipped and reported; they can never have an id.

- `--status`: nodes total / with / without an id, malformed, rows in `nostr_user`, ids no node carries.
- `--verify`: exit 1 if a well-formed node lacks an id, or a node's id disagrees with `nostr_user`.
- `--reconcile [--apply]`: after a restore of the Scorecard database. Puts back every
  `(user_id, pubkey)` the graph has and the table lost and moves the sequence past the graph's
  highest id. An id that differs between the two, or that the table has since given to another
  pubkey, stops it with exit 2 and nothing written.

Held by `tests/integration/test_backfill_user_ids_integration.py`, which only runs on an empty graph.

### `compare_reads.py`

A before/after read comparison for any change that must not move an answer (a store migration,
Neo4j maintenance): the same Scorecards must answer the same reads before and after. A new read
endpoint is added to it. Take both records with ingest held (`ingest:hold`, see
`app/message_queue_tasks/CLAUDE.md`).

Reads in-process, no HTTP and no tokens: it calls the services the routers call
(`user_service`, `network_alerts_service`, `graph_service`, `resolve_verified_cutoffs`) with the
Observer passed explicitly, and serialises each answer through the route's response model, so it
compares what the API would return. Runs in a
server pod (same env); an `HTTPException` is recorded as its status and detail.

- `record (--sample N | --observers FILE) --out DIR [--raw]`: per Observer its overview and stats,
  whitelist, network alerts, connections (every kind both orders, `verified_only`, each tier; up to
  3 pages by cursor), and for the first few followed users their overview and the shortest path
  from the Observer. Writes `observers.txt` (pass it as `--observers` to the next record) and
  `calls.jsonl`: per call the status, a hash of the normalised body (timestamp and request-id keys
  dropped, equal-Influence runs and `pubkeys` lists in a stable order) and the item count. `--raw`
  also keeps the bodies.
- `--sample N` (~20) reads the Scorecard and domain databases: House, the 3
  largest, the newest scored, 2 Free and 2 paid (scheduling assigned) near the median size, the
  rest spread over sizes.
- `diff A B [--reread]`: exit 1 on any differing or missing call; saves into `B/mismatches/` the
  raw bodies both records kept, and with `--reread` a fresh read of each plus the three hashes, so
  a transient difference shows as `now == a`.

Held by `tests/test_compare_reads.py`.

### `mcp_sdk_check/` (Node, not Python)

Signs in to the Brainstorm MCP with the **official MCP TypeScript SDK** (`@modelcontextprotocol/sdk`, pinned in its
`package.json` and `package-lock.json`) the way an MCP client does — the 401, RFC 9728 and RFC 8414 discovery, dynamic registration, PKCE,
the code exchange, the SDK's own refresh — and then lists and calls tools. The one browser step (Brainstorm-UI's
`/connect`) is done as that page does it: a throwaway nostr key signs in through `/authChallenge` (kind 22242), then
`GET /oauth/requests/{id}` and `POST /oauth/decide` with the session. It also checks both discovery documents field
by field, a refresh retry within the grace, and Connected apps (list, disconnect, the next call refused). Story
`public-mcp/1`'s Checks record its runs.

It runs twice over, each with its own sign-in and grant: as a 2025 client (`@modelcontextprotocol/sdk` 1.x,
`initialize`, 2025-11-25) and as a 2026-07-28 one (`@modelcontextprotocol/client` 2.x, `versionNegotiation` pinned to
2026-07-28: no `initialize`, `server/discover`, per-request `_meta`, `Mcp-Method`/`Mcp-Name`; then `'auto'`, which
must find the modern era by itself). The 2026-07-28 half also checks `serverInfo`'s description, website and
icons (from `server.json`) and fetches the server card (`GET /mcp/server-card`, no token, then a 304 on its ETag). Both SDKs validate every `structuredContent` against the tool's `outputSchema`
and fail the call when it doesn't conform. The 2026-07-28 half also sends a few malformed requests by hand (no
`Mcp-Method`, a wrong `Mcp-Name`, an unknown version, `initialize`) and checks the 400/404 and error codes.

```bash
cd scripts/mcp_sdk_check && npm ci            # from package-lock.json; node_modules is git-ignored
# a server with MCP_ENABLED=true MCP_PUBLIC_URL=http://localhost:8765 on port 8765, then:
SEED_LOCAL=1 MCP_URL=http://localhost:8765/mcp node check.mjs
```

`SEED_LOCAL=1` marks the account's scores computed and seeds a three-node graph in the local test containers
(`POSTGRES_CONTAINER` and `NEO4J_CONTAINER`, default `bsmcp-postgres` and `bsmcp-neo4j`), checks the numbers the graph tools return, and removes the graph after; without
it the graph tools answer with a tool error (no scores yet), which still exercises the protocol. Each run signs in
with a new key, so it creates a Brainstorm account: point `MCP_URL`/`API_URL` at staging only knowingly, never at
production. Exit 0 only if every check passed. Dev tooling: never part of the server's image or the Python gate.

### `republish_assistant_relay_lists.py`

Sends every Assistant's kind-10002 relay list again, as `assistant_relay_list()`
gives it now, to the relays its kind 0 is on. Optional: an Assistant's list is
otherwise resent only with its profile, so one published before
`ASSISTANT_OUTBOX_ON_TA_RELAY` went off still names the TA relay. That costs
nothing until the Observer service, which reads an Assistant's AI keys from the
relays its list names and needs most of them to answer, misses that majority too
often; run this then. Dry by default; `--apply` sends, five at a time;
`--observer` limits it to one. Exits 1 if any failed, listing them.

## When to add a new script

Add one if:
- The task is admin-only and tedious to repeat (e.g. minting tokens).
- You need a deterministic smoke test you'll re-run after a schema or service change.

Don't add one if it should be a proper test — put it in a `tests/` directory and make it `pytest`-runnable.

## Conventions

- Most scripts import `from app.core.config import settings` to pick up env, and **need `.env` populated**. The exceptions are deliberate: `emit_flash_webhook.py`, `check_flash_credentials.py` and the `search_*.sh` set are stdlib-only and app-free so they can run against a **deployed** host with no `.env` — they take everything from flags and environment variables instead. A stdlib-only script that re-derives app logic (the Flash HMAC) must be held to the real one by a test.
- A script on the Scorecard database calls `unbounded_statements()` (`app/core/scorecard_database.py`) before first use: no `statement_timeout`, no client timeout.
- Output is plain `print()` — these are CLI tools, not library code.
- Exit codes: 0 = ok, non-zero = something failed. The smoke tests assert and let `AssertionError` propagate.
