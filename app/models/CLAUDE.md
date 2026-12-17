# app/models

Internal-only data types (Pydantic classes or `TypedDict`s). **Not** API request / response shapes — those live in [../schemas/](../schemas/) and have their own [CLAUDE.md](../schemas/CLAUDE.md).

If a class is exchanged over HTTP, it goes in `app/schemas/`. If it's purely an in-process value object (queue message, intermediate result), it goes here.

## Current contents

### `runMessages.py`

The GrapeRank worker's output, as the three result consumers read it: one type per queue.

**`TypedDict`s, not Pydantic models**: the payload is parsed with `orjson` straight into dicts (about 5× faster than `json.loads` + `model_validate` on a 120 MB result) — we only consume what our own worker produces. So no defaults and no coercion: read optional fields with `.get`, and keep the `int()` on `hops` / `trusted_*` at use sites while a pre-cutover worker may still send them as floats.

- **`ScoreCard`** — per-(observer, observee) result. Keys: `observer`, `observee`, `context`, `averageScore`, `input`, `confidence`, `influence`, `verified`, `hops`, `trusted_followers`, `trusted_reporters`, `trusted_muters` (absent from older workers). Consumers read only `observer`, `observee`, `influence`, `hops` and the `trusted_*` counts. The three `trusted_*` counts and `hops` ride this object into the Trusted Assertion's tags; of the counts, only `trusted_followers` is persisted to Neo4j (with `influence` and `hops`).
- **`RunSummary`** (`run:summary`) — `countValues` (tier counts by hops, made by the worker), `rounds`, `duration_seconds`, `error` (validated into `GrapeRankError`, [`app/schemas/schemas.py`](../schemas/schemas.py), only when written to the run row). A run that failed without a result sends only this one, without an observer or counts. An Observer connected to no one fails with a result: all three are sent with `success` false, and the other two consumers still act on theirs.
- **`RunAssertions`** (`run:assertions`) — `scorecards` at or near the cutoff and up, `publishCutoff`, and `changedScorePubkeys` (only these need new TA events; deletes are computed from the `fell_off` diff).
- **`RunScorecards`** (`run:scorecards`) — `scorecards` to store, `fullScores` (every score above the worker's persist floor, not only the changed ones) and `clearPubkeys`.

The last two are the shapes after `result_names.name_by_pubkey`; the worker's records of the same names carry User ids.

When changing fields, also touch:

1. The GrapeRank worker that produces this object (out of repo — talk to the algorithm side).
2. The queue's consumer: `message_queue_consumer.process_message`, `upload_nostr_events.py` or `write_scorecards.py`.

## Should I add a file here?

Yes, if the type is an internal-only value object passed between modules (queues, service boundaries, helpers).

No, if it's part of an HTTP contract — put it in [`app/schemas/`](../schemas/) and follow the wrapper convention.

Naming: `camelCase.py` for filenames stays consistent with `runMessages.py`. Class names: `PascalCase`.
