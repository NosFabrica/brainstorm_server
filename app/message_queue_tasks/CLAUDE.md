# app/message_queue_tasks

Redis-driven async consumers that run as long-lived background tasks (spawned
in `app/api.py` lifespan with `background.start`). One module per queue / topic. The
consumer functions loop until shutdown and are cancelled in the lifespan teardown; the
result consumers stop first (see below).

## Queues + their consumers

| Redis queue | Consumer (in `message_queue_consumer.py`) | Per-message handler | Side effects |
|---|---|---|---|
| `strfry:events` | `consume_strfry_plugin_messages()` | `process_strfry_event()` in `process_strfry_event.py` | Kind 3/10000/1984 → Neo4j relationship updates + Redis reverse-set caches. Kind 10040 → `DESIGNATES` edges + the forward `designates:` set. Kind 5 → recompute the author's report edges from the relay. Kind 39999 → persist tag elements / taggings to Postgres (Trusted Lists input). Other kinds (incl. 0) are ignored. |
| `nostr_results_message_queue` | `consume_nostr_upload_messages()` | `process_nostr_upload_message()` in `upload_nostr_events.py` | Sign + publish TA events to Nostr relays. |
| (other queues, see `message_queue_consumer.py`) | `consume_messages`, `consume_neo4j_write_messages`, `consume_job_started_messages` | … | … |

## Result queues (`result_queue.py`)

`results_message_queue`, `nostr_results_message_queue` and `write_neo4j_message_queue` carry an
envelope `{private_id, result_key}`; the worker stores the result once at `result_key` and names
the queues still needing it in `<result_key>:pending`. Each consumer `BLMOVE`s into
`<queue>:processing`, acks after the handler, then removes its name — the last one deletes the
payload (7d TTL only catches leaks). On start, `:processing` is requeued at the head, so a
consumer killed mid-handler retries; after `MAX_ATTEMPTS` the stage is marked `FAILURE`, as is a
missing payload. Handler exceptions are not retried. Inline `result` messages (failure results)
still work. **Assumes one consumer per queue** — recovery would steal a live replica's message.

**Stopping.** On SIGTERM (`stop_taking`) the result consumers take nothing more; a message
taken as the signal lands goes back to the head of its queue. The lifespan then waits up to
`RESULT_DRAIN_SECONDS` (`app/api.py`) for a message already in hand, because the replacing
server has already run its start-up recovery and would not find it. That wait must stay below
the deployment's `terminationGracePeriodSeconds`.

## process_strfry_event.py

Dispatches incoming Nostr events by kind:

- **Kind 3** (contacts/follows) → upsert `FOLLOWS` relationships in Neo4j + maintain `followed_by:<pubkey>` Redis reverse-sets.
- **Kind 10000** (mute list) → same shape as kind 3 but with `MUTES` relationships and `muted_by:` sets.
- **Kind 1984** (reports) → `REPORTS` relationships + `reported_by:` sets. **Only user-level reports count**: per NIP-56 a note/media report carries an `e` tag, a user report is `p`-only.
- **Kind 10040** (designations) → `process_event_kind_10040`. Replaces the author's `DESIGNATES` edges (one write: drop the ones no longer listed, merge the rest) and their **forward** set `designates:<author>` (DEL + SADD in one MULTI). Forward, unlike the three above: a provider key is designated by many and designates nobody, so a reverse set would be a hub GrapeRank reads whole every run; the worker reads `designates:` for each user it reaches instead. Only public rows (`parse_designated_pubkeys`). Backfill: `scripts/backfill_designations.py`. See [ADR 0007](../../docs/adr/0007-designations-are-graph-edges.md).
- **A compromised key's** kind 3/10000/1984/5/10040 are ignored before dispatch (`services/compromised_authors.py`, cached 30 s): what it publishes about others isn't recorded.
- **Kind 5** (NIP-09 deletion) → `process_event_kind_5`. Reconciles the deleting author's `REPORTS` edges + `reported_by:` membership.
- **Kind 39999** (Decentralized-Lists item) → `process_event_kind_39999`. Tag elements, pubkey taggings, tagging headers and event taggings share this kind and are told apart by their `z` tags (`app/services/tagging_parse.py`); anything matching none is foreign traffic and is dropped. Persists to `nostr_tag_element` / `nostr_user_tagging` / `nostr_tagging_header` / `nostr_event_tagging` — the input set for Trusted Lists. Events held before a shape's parser shipped are replayed by `scripts/backfill_event_taggings.py`.

**User ids (`USER_IDS_ENABLED`, default off).** Every handler above that `MERGE`s a `NostrUser` first asks
`ids_for` for the author's and targets' ids, which commits them in the Scorecard database, and only then writes
through `_write_with_ids`: each node gets its `user_id` where it has none, never overwritten. A node already
holding a different id raises `UserIdMismatch` inside the transaction, so the event is not applied. A new place
that creates user nodes must do the same; `tests/test_user_ids_at_ingest.py` fails until it is listed there.
The uniqueness constraint on `user_id` is part of the graph's schema ([`../neo4j_db/schema.py`](../neo4j_db/schema.py)), ensured when this consumer starts, as is a temporary index on `nip05_status` the GrapeRank worker reads penalised statuses through until the score properties are off the nodes.

**`ingest:hold` (operator tool, permanent).** While the key exists every `strfry:events` consumer stops taking
events, whatever naming is claimed; events wait in the queue. Nothing in the server sets or clears it: not a
start, not `claim_naming`. Used for cutover read comparisons, Neo4j maintenance and any window that needs the
graph and Scorecards still. `redis-cli SET ingest:hold 1` to hold, `redis-cli DEL ingest:hold` to resume
(consumers recheck each second). A Redis restart in the window loses it unless persisted.

The reverse-set helper is `_update_reverse_sets`. Use it for any new "X → relationships → reverse-cache" pattern.

**With `SCORES_IN_POSTGRES` the worker's result names users by User id** (`scorecardsById`, `…Ids` lists, the Observer's pubkey once). `result_names.name_by_pubkey` rewrites it into the pubkey form in `result_queue.handle_one`, with one batched lookup, so every consumer still sees `scorecards` keyed by pubkey. An id without a pubkey fails the stage. A pubkey-named result (failure results, a worker with the switch off) passes through untouched.

**With `SCORES_IN_POSTGRES` the sets name users by User id**: same prefixes, id keys and id members (`followed_by:<id>` holding ids). Every reader and writer gets the name from `app/services/relationship_sets.py` (`set_names`, `set_name`), never by concatenating a pubkey. The first start with the switch on renames the pubkey sets into id sets before ingest starts (same content; Neo4j is read only when Redis has no finished sets); the pubkey sets stay, stale, and the first start with the switch off again replaces them with the id sets renamed back. A user without an id has no id set. A rolling deploy runs the old server beside the new one, so before renaming the new one claims its naming (`ingest_gate.py`, `migration:redis_sets:naming`): a consumer of the other naming stops taking events (until its own naming is claimed again), which wait in `strfry:events`, and the claim waits for any event already under way (`ingest:busy:*`).

**A wiped Redis is rebuilt from Neo4j** by `backfill_redis_relationships.py`, once, at startup (when the done marker is absent, the graph is populated and no relationship keys exist): the reverse sets from `FOLLOWS` / `MUTES` / `REPORTS` keyed by target, and the forward sets `designates:` / `zaps_via:` from `DESIGNATES` / `ZAPS_VIA` keyed by source. Any new Redis copy of a Neo4j relationship the worker reads belongs in it — otherwise a wipe loses it for good (the profile resolver, for one, skips users it already settled).

## upload_nostr_events.py

The longest module here. The main entry point is `process_nostr_upload_message(message)`. Big picture:

1. Read the inbound `GrapeRankResult` (a plain dict, see `app/models/CLAUDE.md`). Bail if no scorecards.
2. Resolve the observer's nsec via `get_or_create_brainstorm_observer_nsec_by_pubkey_on_db`.
3. Plan the run: TA inputs (above-cutoff scorecards) + the relay delete set for dropped pubkeys.
4. Sign and publish as one stream (`sign_publish_events` → `relay_publisher.publish_events`): TAs, then kind-5 deletions, signed locally as JSON and sent over raw websockets to `nostr_upload_ta_events_relay`. Every event must get a `true` OK — rejections and dropped connections are retried — or the run fails without advancing `last_published_pubkeys`.
5. Mark the brainstorm request as `SUCCESS` and persist the published-pubkey list — reached only when every event was OK'd. A full relay run resets the every-Nth backstop counter.

### Publish mode and deletes

- `relay_full_sync` (default `False` = delta) or the request row's `force_full_relay`: `False` publishes only _changed_ scores (`changedScorePubkeys`), `True` re-asserts every above-cutoff scorecard. Drift is repaired by the `full_sync_every_n_runs` backstop + admin `resync`, not by leaving it `True`. **Re-assertion only — never deletes.**
- The delete set is computed by `plan_publish` from a local diff (no relay read): `fell_off = previously_published − currently_above_cutoff`.
- **Compromised accounts** (`compromised_pubkey`, read once per run) are asserted at rank 0 by `pin_compromised`, after the plan, whenever the run would otherwise assert or delete them: a computed TA goes out at rank 0, and so does a delete (clients keep the zero, not an absence). The baseline is the plan's own, so an account the worker holds at 0 is zeroed the run it falls below cutoff and then left alone; nothing is re-signed every run. Marking it zeroed every Observer's existing TA. A run that was publishing when an account was marked re-reads the set once its publish is acked (`zero_newly_compromised`) and sends rank 0 for any account it just asserted at a real rank, dated a second later; the run fails if the relay doesn't take them. After an admin unmarks one, the zero stays until the Observer re-asserts it (a changed score or a full sync). See `services/compromised_service.py`.
- The **sweep** (`relay_sweep_below_cutoff`, default off) adds every below-cutoff Observee to the delete set, reaping orphans the diff can't see. Backwards-compat drain: on to clear the legacy backlog, then off — it's mostly no-op deletes that each cost a tombstone. Not implied by full-sync, the backstop, or `resync`.

### Relay publishing (`relay_publisher.py`)

Raw websockets, not nostr-sdk. nostr-sdk's `send_event` does wait for the OK,
but one event per await, which was too slow; the publish had moved to
`relay.send_msg`, which only enqueues (no OK, drops on a full channel). Here
many events are in flight per connection and each OK is still tracked, and
there is no turning signed JSON back into `Event`s (costs more than signing). `PublishConfig` holds the knobs (4 connections, ≤2k
in flight per connection, ≤10k unresolved events in memory, 30s ack timeout,
retry/backoff caps). The per-run `TA publish timing` log carries `t_acked`,
`t_sign_cpu`, `n_acked`/`n_failed`/`n_retried`/`n_reconnects`/`n_rejected_*`,
`loop_lag_max_ms`/`loop_lag_p99_ms` and `rss_peak_mb` (`loop_probe.py`).

## write_neo4j_results.py

Persists the per-observer scorecard properties listed in `PERSISTED_FIELDS`, as
`<field>_<observer_pubkey>`. The property names are built into a map in Python
and applied with `SET n += row.props` — never interpolated into the query text,
which would give every observer its own Neo4j plan-cache entry. Same rule the
read side follows via `n[$key]`; see [`../repos/CLAUDE.md`](../repos/CLAUDE.md).

Delta by default when `neo4j_full_write=False`: only the worker's
`neo4jWritePubkeys` are written. The worker diffs against what Neo4j holds, so a
lost write reappears as changed next run. The worker's influence dead zone
(`INFLUENCE_DEAD_ZONE`, 0.0005) holds a value that moved less than that, so the
stored `influence` lags the computed one by under 0.0005; every larger move is
written. A full write (setting, the
row's `force_full_neo4j`, or a worker sending no write set) writes every
scorecard. Clearing the observer's properties on nodes it no longer reaches
costs one label scan, so it runs on forced runs (`force_full_neo4j`: resync
`target=neo4j|both`) and otherwise by time: the first run after
`neo4j_cleanup_interval_days` since `brainstorm_nsec.last_neo4j_cleanup_at`.
By time, not run count, because cadences range from hours to months. The
Cypher lives in `repos/user_repo.py`.

Compromised accounts (`compromised_pubkey`) are never written, and one the run scored
is added to its clear set (marking one already cleared every observer's score). The
results consumer leaves them out of the `observerwhitelist` snapshot and the run's
tier counts the same way.

Persist floor: the worker sends `neo4jPersistFloor` (default 0.0001, its
`INFLUENCE_PERSIST_FLOOR`) and leaves scorecards at or below it out of
`neo4jWritePubkeys`; full writes skip them too. `neo4jClearPubkeys` lists the ones
Neo4j still holds scores for, and the writer clears them every run (by pubkey, no
scan). No stored score = Influence at or below the floor, or out of reach. An older
worker sends neither field: everything is written as before.

**Scorecard database (`SCORES_IN_POSTGRES`, default off).** With it on, the same message is
written to the `scorecard` table instead (`repos/scorecard_repo.py`), never to both: the listed
scorecards upserted, the clear set deleted and, when the unreached clear is due, every row for a
user the run did not reach deleted, all in one transaction. Which scorecards are written, the
floor, the clear set and when the unreached clear runs are decided exactly as above.
`trusted_followers` is stored as `verified_followers`. A scored pubkey, or an Observer, with no
user id raises `MissingUserIds`: the stage is marked `FAILURE` and nothing is written.

## Adding a new consumer

1. Add an `async def consume_<topic>()` loop to `message_queue_consumer.py`. A result queue goes through `consume_result_queue`, which handles stop and recovery.
2. Start it with `background.start(name, consume_<topic>())` in the `app/api.py` lifespan; `cancel_all` in the `finally:` block cancels it.
4. Per-message handler goes in a new module under this directory if it's nontrivial.
