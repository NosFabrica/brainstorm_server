# app/message_queue_tasks

Redis-driven async consumers that run as long-lived background tasks (spawned
in `app/api.py` lifespan with `background.start`). One module per queue / topic. The
consumer functions loop until shutdown and are cancelled in the lifespan teardown; the
result consumers stop first (see below).

## Queues + their consumers

| Redis queue | Consumer (in `message_queue_consumer.py`) | Per-message handler | Side effects |
|---|---|---|---|
| `strfry:events` | `consume_strfry_plugin_messages()` | `process_strfry_event()` in `process_strfry_event.py` | Kind 3/10000/1984 → Neo4j relationship updates. Kind 10040 → `DESIGNATES` edges. Kind 5 → recompute the author's report edges from the relay. Kind 39999 → persist tag elements / taggings to Postgres (Trusted Lists input). Other kinds (incl. 0) are ignored. |
| `run:assertions` | `consume_nostr_upload_messages()` | `process_nostr_upload_message()` in `upload_nostr_events.py` | Sign + publish TA events to Nostr relays. |
| (other queues, see `message_queue_consumer.py`) | `consume_messages`, `consume_scorecards_messages`, `consume_job_started_messages` | … | … |

## Result queues (`result_queue.py`)

`run:summary`, `run:assertions` and `run:scorecards` carry an
envelope `{private_id, result_key}`; the worker stores each queue's part of the run under its own
`result_key`. Each consumer `BLMOVE`s into `<queue>:processing`, acks after the handler, then
deletes its payload (7d TTL only catches leaks). After `MAX_ATTEMPTS` interrupted attempts the stage is
marked `FAILURE`, as is a missing payload. Handler exceptions are not retried. Inline `result` messages
(failure results) still work.

**Leases.** While it handles a message the consumer holds `<queue>:lease:<result_key>` (60 s, renewed every 15 s).
Between messages every consumer requeues, at the head, what lies in `:processing` without a lease: a killed server's
message is taken up again at most a minute later, a cancelled one's at once. What another server holds is left alone,
and the consumer takes nothing until it is done, so runs stay in order. A rolling deploy needs this: the new server is
up while the old one is still publishing. A server from before leases holds none, so the deploy that brings them in can
still handle a message twice.

**Stopping.** On SIGTERM (`stop_taking`) the result consumers take nothing more; a message
taken as the signal lands goes back to the head of its queue. The lifespan then waits up to
`RESULT_DRAIN_SECONDS` (`app/api.py`) for a message already in hand; the replacing server waits
for it too, and would have to start a cut-off one over. That wait must stay below the deployment's
`terminationGracePeriodSeconds`.

## process_strfry_event.py

Dispatches incoming Nostr events by kind:

- **Kind 3** (contacts/follows) → upsert `FOLLOWS` relationships in Neo4j; the ones no longer listed are deleted.
- **Kind 10000** (mute list) → same shape as kind 3 but with `MUTES` relationships.
- **Kind 1984** (reports) → `REPORTS` relationships. **Only user-level reports count**: per NIP-56 a note/media report carries an `e` tag, a user report is `p`-only.
- **Kind 10040** (designations) → `process_event_kind_10040`. Replaces the author's `DESIGNATES` edges. Only public rows (`parse_designated_pubkeys`). Backfill: `scripts/backfill_designations.py`. See [ADR 0007](../../docs/adr/0007-designations-are-graph-edges.md).
- **Lists (3, 10000, 10040) replace only if newer** (`replace_list`): NIP-01, the newer `created_at` wins, on the same second the lower id; the same event again is skipped. The event a list came from is kept on the author as `follows_event`/`follows_at`, `mutes_*`, `designations_*`, the names and rule graph-streamer uses, so either can take over the edges. One transaction per list: re-check under the author's write lock (a writer that checks second waits for the first's commit; an author created in the transaction is re-checked after its merge), merge, drop the unlisted, record. The onboarding follow list (`POST /user/followList`) goes through the same rule: it is signed at that moment, so it is the newest, and the same event arriving later through ingest is skipped.
- **Held reads**: a handler that writes FOLLOWS/MUTES/REPORTS tells `repos/graph_members.py` (`forget_author`, `report_edges`) and `services/house_answers.py` (`forget_subjects`), after the write.
- **A compromised key's** kind 3/10000/1984/5/10040 are ignored before dispatch (`services/compromised_authors.py`, cached 30 s): what it publishes about others isn't recorded.
- **Kind 5** (NIP-09 deletion) → `process_event_kind_5`. Reconciles the deleting author's `REPORTS` edges.
- **Kind 39999** (Decentralized-Lists item) → `process_event_kind_39999`. Tag elements, pubkey taggings, tagging headers and event taggings share this kind and are told apart by their `z` tags (`app/services/tagging_parse.py`); anything matching none is foreign traffic and is dropped. Persists to `nostr_tag_element` / `nostr_user_tagging` / `nostr_tagging_header` / `nostr_event_tagging` — the input set for Trusted Lists. Events held before a shape's parser shipped are replayed by `scripts/backfill_event_taggings.py`.

**User ids.** Every handler above that `MERGE`s a `NostrUser` first asks
`ids_for` for the author's and targets' ids, which commits them in the Scorecard database, and only then writes
through `_write_with_ids`: each node gets its `user_id` where it has none, never overwritten. A node already
holding a different id raises `UserIdMismatch` inside the transaction, so the event is not applied. A new place
that creates user nodes must do the same; `tests/test_user_ids_at_ingest.py` fails until it is listed there.
The uniqueness constraint on `user_id` is part of the graph's schema ([`../neo4j_db/schema.py`](../neo4j_db/schema.py)), ensured when this consumer starts, as is an index on `nip05_status` the GrapeRank worker's Neo4j path reads penalised statuses through.

**`ingest:hold` (operator tool, permanent).** While the key exists every `strfry:events` consumer stops taking
events; events wait in the queue. Nothing in the server sets or clears it. Used for cutover read comparisons, Neo4j maintenance and any window that needs the
graph and Scorecards still. `redis-cli SET ingest:hold 1` to hold, `redis-cli DEL ingest:hold` to resume
(consumers recheck each second). A Redis restart in the window loses it unless persisted.

**Each queue is sent only what its consumer acts on** (the worker's `ResultMessages`; shapes in `app/models/runMessages.py`): `run:summary` gets the tier counts, `run:assertions` the cards at or near the cutoff and up, `run:scorecards` the cards to store. A card missing from a message says nothing about the user's score. Server and worker must be deployed together when a shape changes: there is no version on the message.

**A card message is held to its algorithm's declaration** (`result_extras.check_declared_extras`, in `result_queue.handle_one`, before the names are looked up). `run:assertions` and `run:scorecards` name the algorithm, its revision and the extras each card carries; a card is hops, Influence and those extras. A message that lacks an extra the server's declaration of that algorithm lists (`services/algorithm_descriptors.py`), or names an algorithm the server has none for, fails its stage. A card message naming no extras is refused too, and the consumers read each count without a default: server and worker are deployed together.

**A result from an algorithm the Observer has left is dropped** (`unless_superseded` in `message_queue_consumer.py`, around every result queue's handler). After a switch, or when the account loses the right to its choice, a run still in flight under the old algorithm is neither stored nor published: each stage ends failed, the run with `SUPERSEDED_ALGORITHM`. Compared with the algorithm the Observer's runs use now (`score_tuning.run_algorithm`), not the revision; changing `STANDARD_SCORE_ALGORITHM` drops them the same way. A result naming no algorithm or Observer is handled as before.

**The messages name users by User id** (`scorecardsById`, `…Ids` lists, the Observer's pubkey once). `result_names.name_by_pubkey` rewrites a message into the pubkey form in `result_queue.handle_one`, with one batched lookup, so the publish consumer sees `scorecards` keyed by pubkey; `run:scorecards` carries no cards and is left as ids. An id without a pubkey fails the stage. A message naming no users (tier counts, failure results) passes through untouched.

**Redis holds no copy of the graph.** The worker reads follows, mutes, reports, designations and zap signers from Neo4j (its graph snapshot), and every count the API serves comes from Neo4j too.

## upload_nostr_events.py

The longest module here. The main entry point is `process_nostr_upload_message(message)`. Big picture:

1. Read the inbound `RunAssertions` (a plain dict, see `app/models/CLAUDE.md`). Bail if it carries no scorecards (the Observer's own card is always sent, so acting on none would delete every TA). Refuse a worker `publishCutoff` above our own: the cards in between are missing and would read as dropped.
2. Resolve the observer's nsec via `get_or_create_brainstorm_observer_nsec_by_pubkey_on_db`.
   An Assistant that never published its kind 0 has it started when the run is queued (`start_assistant_kind0`, a few at a time, and only once the search relay has the owner's name) and waited for here (`ensure_assistant_kind0_published`), before the first TA: scores are never authored by a profile-less key.
3. Plan the run: TA inputs (above-cutoff scorecards) + the relay delete set for dropped pubkeys.
4. Sign and publish as one stream (`sign_publish_events` → `services/ta_relay_access.publish_ta_events`, the one way to publish to the TA relay, over `relay_publisher.publish_events`): TAs, then kind-5 deletions, signed locally as JSON and sent over raw websockets to `nostr_upload_ta_events_relay`. With `TA_RELAY_PUBLISH_KEY` set, each connection signs in (NIP-42) with that key before its first event (`services/ta_relay_access.get_ta_publish_sign_in`): a vespa-relay writes what a socket signed in as its own key sends on its mirror lane; a sign-in the relay refuses or never asks for publishes nothing, and a refusal ends the publish at once, named as that in the log and the run's error. Every event must get a `true` OK — rejections and dropped connections are retried — or the run fails without advancing `last_published_pubkeys`.
5. Mark the brainstorm request as `SUCCESS` and persist the published-pubkey list — reached only when every event was OK'd. A full relay run resets the every-Nth backstop counter.

Naming a result's users, planning the publish and building the score rows are pure Python over 150-360k entries,
so each runs in a thread (`asyncio.to_thread`): the event loop gets its turn between bytecodes instead of
waiting 0.2-0.6 s. The functions stay plain and synchronous. Parsing the payload (orjson, ~0.2 s) can't be
broken up this way: it holds the GIL throughout.

### Publish mode and deletes

- `relay_full_sync` (default `False` = delta) or the request row's `force_full_relay`: `False` publishes only _changed_ scores (`changedScorePubkeys`), `True` re-asserts every above-cutoff scorecard. Drift is repaired by the `full_sync_every_n_runs` backstop + admin `resync`, not by leaving it `True`. **Re-assertion only — never deletes.**
- The delete set is computed by `plan_publish` from a local diff (no relay read): `fell_off = previously_published − currently_above_cutoff`.
- **Compromised accounts** (`compromised_pubkey`, read once per run) are asserted at rank 0 by `pin_compromised`, after the plan, whenever the run would otherwise assert or delete them: a computed TA goes out at rank 0, and so does a delete (clients keep the zero, not an absence). The baseline is the plan's own, so an account the worker holds at 0 is zeroed the run it falls below cutoff and then left alone; nothing is re-signed every run. Marking it zeroed every Observer's existing TA. A run that was publishing when an account was marked re-reads the set once its publish is acked (`zero_newly_compromised`) and sends rank 0 for any account it just asserted at a real rank, dated a second later; the run fails if the relay doesn't take them. After an admin unmarks one, the zero stays until the Observer re-asserts it (a changed score or a full sync). See `services/compromised_service.py`.

### The publish process (`publish_process.py`)

A run of at least `ta_publish_process_threshold` TAs (default 2000, 0 = never) signs and sends them in a child
process, `python -m app.message_queue_tasks.publish_process`. Signing holds the GIL, so in the server's own process
a 150k publish blocked its loop for 32 s of 39, up to 57 ms at a time; with the child, 1.5-3 s in total, up to 14 ms.
Below ~1000 TAs starting the child (0.25 s of CPU) costs more than it saves.

- **The child gets everything on stdin**: relay URL, nsec, the relay sign-in when there is one, `TaInput` batches, deletions. The nsec is never in its
  arguments, environment or logs. It must not import `app.core.config` or anything that does
  (`tests/test_publish_process.py`): it needs no secret file and opens no database.
- **Little is held.** It signs a batch as it reads it and reads at most 2 MB (~20k TAs) ahead, so a slow relay holds
  the server's writes back. It peaks at about 50 MB; the server grows by nothing.
- **It returns `PublishStats` and nothing else.** The plan, the baseline and the run's status stay in the server.
- **It dies without a result** (killed, out of memory) or can't start: logged as an error, `child_died=1` in the
  timing line, and the publish is done over in the server's process. Sending a TA twice is safe. An error it reports,
  or events the relay didn't take, fail the run as they do in process.
- **It never outlives the publish.** Cancelled (the drain ran out), the server kills it; the result is still in
  `:processing`, its lease given up, and the next server handles it. If the server itself is killed, the kernel kills the child with it (`PR_SET_PDEATHSIG`; elsewhere
  than on Linux it exits when it reaches the end of its stdin).
- SIGTERM reaches only the server (it has its own session), so a publish in hand finishes within `RESULT_DRAIN_SECONDS`.

### Relay publishing (`relay_publisher.py`)

Raw websockets, not nostr-sdk. nostr-sdk's `send_event` does wait for the OK,
but one event per await, which was too slow; the publish had moved to
`relay.send_msg`, which only enqueues (no OK, drops on a full channel). Here
many events are in flight per connection and each OK is still tracked, and
there is no turning signed JSON back into `Event`s (costs more than signing). `PublishConfig` holds the knobs (4 connections, ≤2k
in flight per connection, ≤10k unresolved events in memory, 30s ack timeout,
retry/backoff caps). The per-run `TA publish timing` log carries `t_acked`,
`t_sign_cpu`, `n_acked`/`n_failed`/`n_retried`/`n_reconnects`/`n_rejected_*`,
`loop_lag_max_ms`/`loop_lag_p99_ms` and `rss_peak_mb` (`loop_probe.py`, of the server's process), and
`child_rss_peak_mb` when a child published.

**Several children** (`TA_PUBLISH_MAX_PROCESSES`, default 2). A run of 20,000 TAs or more is dealt out over up to that
many, one per 10,000 TAs and never more than the CPUs less one (a container's CPU limit isn't seen). They open 2
connections each instead of 4: more made it no faster. 150k TAs to a local relay, on 4 shared CPUs: 17-25 s with
one, 10-13 s with two, 8-12 s with three, ~50 MB each. The deletions go out from the server once every TA is
acknowledged, and not at all if one isn't. A child that dies has only its own share done over in the server; one that
reports an error ends the others and fails the run, and so does one that sent fewer events than it was given. A
cancellation kills them all.

## write_scorecards.py

Writes a run's scores to the Scorecard database (`repos/scorecard_repo.py`), and
nowhere else; the settings and columns named `neo4j_*` are from when
they were Neo4j properties.

Delta by default when `neo4j_full_write=False`: the worker sends only the scores
that changed, and the clear set. It diffs against what is stored, so a
lost write reappears as changed next run. The worker's influence dead zone
(`INFLUENCE_DEAD_ZONE`, 0.0005) holds a value that moved less than that, so the
stored `influence` lags the computed one by under 0.0005; every larger move is
written. It sends every score above its persist floor (`fullScores`) when the job
asked for it (`full_scores`). That is decided when the run is queued
(`full_scores_wanted`): the setting, a forced run (`force_full_neo4j`: resync
`target=neo4j|both`), or a clear that is due by time, the first run after
`neo4j_cleanup_interval_days` since `brainstorm_nsec.last_neo4j_cleanup_at`.
By time, not run count, because cadences range from hours to months.

On a forced or due run the Observer's rows not in the message are deleted, and only
if the message is a full one: a changes-only message would delete the rest.

Compromised accounts (`compromised_pubkey`) are never written and are in every run's
clear set. The worker leaves them out of the run's tier counts.

Persist floor: the worker never sends a score at or below its `INFLUENCE_PERSIST_FLOOR`
(default 0.0001). `clearPubkeys` lists the ones still stored, and the writer
deletes them every run. No stored score = Influence at or below the floor, or out of reach.

**Columns, by User id.** `run:scorecards` holds `columns` (`ids`, `influence`, `hops`, one array per extra) and `clearIds`, not a card per user. They are written by id (`set_observer_scores_on_db` and the two clears): no pubkey is looked up for them, and a compromised account's id is found once. `result_extras` refuses a message whose columns differ in length or lack `ids`, `influence`, `hops` or a declared extra.

**Scores the run no longer reaches** are cleared every run, not only at the cleanup interval. The worker reads all of an Observer's stored scores, so it names the ones for users it did not score at all (`unreachedIds`) and how fresh its graph was (`graphAsOf`: now for the live graph, the build time for a snapshot). The writer clears them only when that is no older than `scorecard_observer.written_at`: a run on an older snapshot, or one that overlapped a newer run, would otherwise delete what the newer write stored. A run that reached nobody names none. Held ones are cleared by a later run on a fresher graph; the interval clear below stays as a backstop.

**One transaction per run:** the listed
scorecards upserted, the clear set deleted and, when the unreached clear is due, every row not in
the message deleted.
`trusted_followers` is stored as `verified_followers`. A scored id that no user holds, or an Observer with no
user id, raises `MissingUserIds`: the stage is marked `FAILURE` and nothing is written.

## Adding a new consumer

1. Add an `async def consume_<topic>()` loop to `message_queue_consumer.py`. A result queue goes through `consume_result_queue`, which handles stop and recovery.
2. Start it with `background.start(name, consume_<topic>())` in the `app/api.py` lifespan; `cancel_all` in the `finally:` block cancels it.
4. Per-message handler goes in a new module under this directory if it's nontrivial.
