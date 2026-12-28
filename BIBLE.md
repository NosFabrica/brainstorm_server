# Brainstorm Server Bible

> **Audience:** developers and AI agents joining this codebase. Read this to understand what the server *does* and *why it's shaped this way* — the narrative layer the reference docs don't carry.
>
> This document is deliberately thin, because everything else has a home: **concepts** (the trust model, points of view, what a score means) live in [CONCEPTS.md](https://github.com/NosFabrica/protocols/blob/main/CONCEPTS.md); **wire formats** in the [Trusted Assertions](https://github.com/NosFabrica/protocols/blob/main/specs/trusted-assertions.md) and [GrapeRank](https://github.com/NosFabrica/protocols/blob/main/specs/graperank.md) specs; **vocabulary** in [CONTEXT.md](./CONTEXT.md) (use its terms, avoid its avoid-lists); **code navigation** in [CLAUDE.md](./CLAUDE.md) and the per-directory CLAUDE.md files; **operations** (run, migrate, rotate keys, tune presets) in [README.md](./README.md). If a fact belongs in one of those, it goes there, not here.

**Last updated:** 2026-12-24 (large TA publishes in a child process). *Maintenance rule: touch this file when you change the request lifecycle, a store's role or source-of-truth ranking, or the key model — and update the dated sections (§7) when their snapshot drifts.*

1. [What this server is](#1-what-this-server-is)
2. [The life of a Brainstorm request](#2-the-life-of-a-brainstorm-request)
3. [Stores, and who holds the truth](#3-stores-and-who-holds-the-truth)
4. [Keys and identity](#4-keys-and-identity)
5. [Ingestion and search](#5-ingestion-and-search)
6. [API surface](#6-api-surface)
7. [What's built, what's in progress](#7-whats-built-whats-in-progress)
8. [Design decisions worth knowing](#8-design-decisions-worth-knowing)
9. [Working on this codebase](#9-working-on-this-codebase)

## 1. What this server is

The production Brainstorm backend: a FastAPI service that ingests nostr events into a social graph, runs GrapeRank trust-score computations per **Observer**, publishes the results back to nostr as signed **Trusted Assertions**, and serves the HTTP API. It is the producer behind `api.brainstorm.world` and the score source for `search.brainstorm.world`; the [Brainstorm-UI](https://github.com/NosFabrica/Brainstorm-UI) is its main consumer, and any third-party client reading TAs per the spec is an equally legitimate one.

Its four responsibilities, in pipeline order: **ingest** (follows, mutes, reports, taggings, deletions — from the estate's relays), **compute** (schedule and dispatch GrapeRank runs to the Java worker), **publish** (sign and emit TAs, and keep the published set consistent as scores change), **serve** (the HTTP API, incl. ORE-05 search proxied to the search relay).

## 2. The life of a Brainstorm request

The unit of work is a **Brainstorm request**: one full GrapeRank lifecycle for one Observer — calculate, then publish. Everything below is the path of one request; the state names are CONTEXT.md's.

**Trigger.** A request enters with a trigger source: *manual* (the Observer asks via `POST /user/graperank`, throttled), *admin* (forced via the admin routers), *scheduled* (the Observer's per-user schedule came due), or *periodic* (the house default-observer refresh; bypasses the Scheduler's admission gate).

**Admission and lanes.** The **Scheduler** — a leader-locked loop — admits overdue Observers as scheduled requests up to an in-flight target, counting in-flight scheduled requests as backpressure and yielding to interactive (manual/admin) runs, unless one hasn't moved for 30 minutes. It looks every minute, and a few seconds after any run ends. Admitted requests are `rpush`ed onto Redis **lanes** ([`app/services/scheduler_lanes.py`](app/services/scheduler_lanes.py)): with the scheduler off, everything shares `message_queue`; with it on, requests split by source — `sched:admin`, `sched:house` (periodic), `sched:{priority}` (scheduled; "priority is the lane") — while manual keeps `message_queue`.

**Calculation.** The Java worker ([`brainstorm_graperank_algorithm`](https://github.com/NosFabrica/brainstorm_graperank_algorithm)) pops a lane, fetches the Observer's neighborhood (hop-limited follow graph, previous influences) and the assertion edges (from Neo4j, through its graph snapshot), and runs the GrapeRank iteration exactly as [the spec](https://github.com/NosFabrica/protocols/blob/main/specs/graperank.md) describes. It sends each of the three result queues only its part: the tier counts, the scorecards to publish (plus the `changedScorePubkeys` incremental hint), and the scores to store. The request is *Waiting* until a worker pops it, *Ongoing* while calculating and publishing.

**The publish run** ([`app/message_queue_tasks/upload_nostr_events.py`](app/message_queue_tasks/upload_nostr_events.py)) turns the result into relay state:

1. Resolve (or create) the Observer's **assistant nsec** (§4) and connect a relay client.
2. **Sign** one kind-30382 TA per above-cutoff scorecard — only changed scores in steady state; every above-cutoff score under full-sync. They are signed a chunk at a time as the relay confirms the ones before, never all held in memory. A run of `TA_PUBLISH_PROCESS_THRESHOLD` (2000) or more does steps 2 and 4 in a child process, and one of 20,000 or more in up to `TA_PUBLISH_MAX_PROCESSES` (2), the server then sending the deletions itself ([`publish_process.py`](app/message_queue_tasks/publish_process.py)), because signing holds the GIL and would slow every request; smaller ones stay in the server's own.
3. **Plan deletions locally** (`plan_publish`): `fell_off = previously_published − currently_above_cutoff`, computed from the persisted baseline with no relay read. Dropped Observees get batched kind-5 `a`-tag deletions (≤ 200 coordinates per event).
4. **Publish to the relay(s).** The search relay mirrors the published TAs on its own; the server writes no search index.
5. **Persist the new published-state baseline.** On a clean run, exactly the above-cutoff set; if any relay write failed, the union of previous ∪ current, so an unconfirmed delete is re-issued idempotently next run instead of orphaning a score forever.

**Terminal states.** *Success* or *Failure*, with a parallel TA-publication status so a calculation that succeeded but never finished publishing is visible as exactly that. A non-terminal request whose worker died (deploy, crash — its lane payload popped and lost) is **Abandoned**; an admin **reaps** it terminal so it stops counting against admission. Reaping marks the row; it cannot resurrect, and a late worker write-back cannot un-reap it.

**Drift repair.** Steady state is incremental. Divergence between what the relay holds and what the baseline believes is repaired by scheduled full-syncs (`FULL_SYNC_EVERY_N_RUNS`), per-run `force_full_relay` / `force_full_neo4j` overrides on the request row, or the admin resync — full-sync **re-asserts, it never decides deletions** on the relay. Neo4j clears the observer's scores on nodes it no longer reaches on forced runs and, by time, every `NEO4J_CLEANUP_INTERVAL_DAYS`.

## 3. Stores, and who holds the truth

| Store | Holds | Truth ranking |
|---|---|---|
| **nostr relays** (strfry/neofry) | The published record: signed TAs, and the incoming assertion events | **Source of truth for published scores.** The publish is the act; everything else mirrors it |
| **PostgreSQL** | Domain state: requests and their lifecycle, encrypted assistant nsecs, presets and their history, the published-pubkeys baseline | Source of truth for the *process* (what ran, what was published, with which keys and parameters) |
| **Neo4j** | The social graph (`FOLLOWS`/`MUTES`/`REPORTS` per pubkey); scores live in the Scorecard database | Source of truth for the *input graph* |
| **Redis** | The lanes and result queues | Transport — no copy of the graph |

One invariant follows, and code review should enforce it: **graph/Postgres writes must succeed** — they are source of truth for their domain.

## 4. Keys and identity

Every Observer gets a dedicated **assistant key** (the "brainstorm nsec"): created on first need, stored AES-encrypted in Postgres (rotation, verification, and emergency runbooks: [README](./README.md) § Nsec encryption). All of that Observer's TAs — and their deletions, which relays only honor from the coordinate's author — are signed with it. One key per Observer is what makes the TA coordinate scheme work; treat it as an invariant, not a convention ([spec §Terminology](https://github.com/NosFabrica/protocols/blob/main/specs/trusted-assertions.md)).

The assistant is also given a public face: a kind-0 profile published on request (`POST /user/assistantProfile`) or, for an Assistant that has none, when its Observer's run is queued and at the latest before its first TA, NIP-05 resolution for assistant pubkeys under this server's domain (`/.well-known/nostr.json`), and the setup endpoint (`GET /setup/{pubkey}`) that returns the assistant's kind-10040 designation rows — `["30382:<tag>", <assistant pubkey>, <relay>]`, then `30392`, `30393` and `30394` (Trusted Lists of people, of events by id and of events by coordinate) and, when `dictionary_relay` is set, `39998`/`39999` (the Dictionary). The UI's activation doesn't copy them whole: it writes `30382:rank` and `30382:followers` at its own configured relay, plus `30392`–`30394` from the `30392` row. The same rows, as `[key, relay]`, are the assistant's **Duty Menu**: a kind-39999 event (`d` = `duty-menu`) the assistant signs on request (`GET`/`POST /user/assistantDutyMenu`) to tell other clients which duties it takes on and where each is published (Tapestry's `protocols/drafts/duty-menus.md`). The UI compares the published menu with the GET's rows, so the two must stay one list (`services/duty_menu_build.py`). Where the menu says what the assistant offers, **Your Assistant's Treasure Map** says what is active: the assistant's own kind 10040, naming itself only for the duties it publishes now and keeps up to date (a *self-Map*, Tapestry's `treasure-maps.md` § 9.2). The customer turns it on or off (`GET`/`POST /user/assistantTreasureMap`); the server decides what it lists, from their own Map, the menu's offer and its own records (Scores are live while the last publish is no older than two scheduling intervals and the scheduler would run them; Trusted Lists and Concepts aren't kept up to date yet, so they are never listed), and signs it on request (`services/self_map_build.py`, `services/self_map_service.py`). The assistant also keeps the customer's **Dictionary**: on request (`POST /user/assistantDictionary`, `/withdraw`) it signs an exact copy of a community concept, a kind-39998 header at the community header's `d` with its definition verbatim and a `pointer` `b` back, or republishes its copy withdrawn (`["b", "b-tag-deferred"]`). It never overwrites a header that isn't its copy of that concept, and nothing keeps a copy in step with the community header (`services/dictionary_copy_build.py`, `services/assistant_dictionary_service.py`; ADR assistant-dictionary/0001).

## 5. Ingestion and search

**Ingestion** is the strfry-plugin path: events land on the `strfry:events` queue and dispatch by kind — 3/10000/1984 → Neo4j relationship upserts (user-level reports only, per NIP-56), 10040 → `DESIGNATES` edges every Observer's run reads (ADR 0007), 5 → reconcile the deleting author's report edges. Details: [`app/message_queue_tasks/CLAUDE.md`](app/message_queue_tasks/CLAUDE.md).

**Taggings** (kind 39999: tag elements, pubkey taggings, and, from ADR trusted-lists/0002, event taggings and their tagging headers) reach this server through neofry, not through the transferer. In production (brainstorm-k8s `charts/brainstorm/prod-values.yaml`, `neofry` section): clients publish taggings to the tag hub `wss://dcosl.brainstorm.world`; neofry's router `dcosl` stream pulls kind 39999 down from it live; and because 39999 is in neofry's `redisKinds`, each stored event is forwarded onto `strfry:events` and dispatched to `process_event_kind_39999`. neofry forwards an event only when it first stores it, so taggings it already held before a parser existed are never re-delivered: replay them once by piping `strfry scan '{"kinds":[39999]}'` from the neofry pod into `scripts/backfill_event_taggings.py --scan -` (ADR trusted-lists/0002 D10). The transferer's own 39999 backfill (`tagging_ev_kinds`) is one-time and stops once marked complete.

**Search** is served by the shared search relay (vespa-relay at `wss://search.brainstorm.world`), which mirrors the kind-30382 assertions we publish. ORE-05 is served by the search relay (its public `POST /search/pubkeys`); ours forwards there and passes the answer through unchanged, so `rank` is the relay's Search relevance and the relay alone decides 202/422 for a pov. Where search precision and trust-vs-text ranking stand now: [`docs/search-precision-and-filtering.md`](docs/search-precision-and-filtering.md) and [`docs/search-trust-vs-exact-match.md`](docs/search-trust-vs-exact-match.md). [`docs/search-vs-tapestry.md`](docs/search-vs-tapestry.md) is historical (the old internal Vespa).

## 6. API surface

Route families, one line each — the OpenAPI page (`/docs`) is the contract, [`app/routers/CLAUDE.md`](app/routers/CLAUDE.md) the map: `authChallenge` (nostr login → JWT; NIP-98 also accepted), `user` (own results, trigger runs, assistant profile; public `/{pubkey}` overview/stats/connections with optional auth), `user/graperank` (presets), `search` (ORE-05 `/search/pubkeys`, proxied to the search relay), ORE-04 `/recommend/pubkeys` (trusted merchants, from listings the search relay holds), `setup` (10040 designation rows), `graph` (`/shortestPath`), `networkAlerts`, `nip05` (`/.well-known/nostr.json`), and the `admin/*` families (users, activity, stats, presets, nsec-encryption, requests). Every wrapped response uses the `{code, data, message}` envelope; `.well-known` documents and other third-party-spec shapes are exempt by rule.

## 7. What's built, what's in progress

*Snapshot dated 2026-10-06 — re-date when you revise.*

**Built and load-bearing:** the full request lifecycle of §2 including scheduler lanes and reaping; incremental TA publishing with local-diff deletions and the self-correcting baseline; full-sync drift repair with per-run `force_full_relay` / `force_full_neo4j` overrides; changed-only Scorecard writes; the preset system (DEFAULT/PERMISSIVE/RESTRICTIVE/CUSTOM, DB-authoritative, with history); nsec encryption with rotation and verification; assistant kind-0 + NIP-05 + setup designation rows; `/shortestPath`; `/networkAlerts`.

**In progress / known gaps:** token-less serving of house-POV profile data for anonymous UI visitors (coordinated with Brainstorm-UI — its anonymous profile pages 401 until this lands); the production `timestamptz` drift (CLAUDE.md § gotchas — normalize aware→naive at the listed boundaries); `ErrorResponseSchema` documented as the error convention but not used by live responses — three error shapes exist (tracked in [`engineering-team/OPEN.md`](engineering-team/OPEN.md)).

## 8. Design decisions worth knowing

- **Verified counts are preset-relative with no validity floor** ([`docs/adr/0001`](docs/adr/0001-verified-counts-preset-relative.md)) — a verified rater need not itself be publish-worthy. The one rule behind all three counts lives in the Java worker; the spec carries the semantics.
- **Deletions are computed from a local diff, never a relay read.** The persisted baseline (plus its dirty-run union rule) exists so the server never has to ask a relay what it previously published — and so a failed delete self-heals instead of orphaning.
- **Full-sync and deletion are deliberately orthogonal.** Re-assertion repairs drift; the delete set comes from the diff regardless. Coupling them was rejected because a full-sync that also deleted would turn a drift-repair tool into a data-loss tool.
- **A large publish runs in a child process, not a pool.** The signing pool removed in #104 sent every signed event back to the server, which held them all (~1.5 GB at 300k) and blocked for seconds turning them into `Event`s. The child signs and sends by itself and returns only the counts, so it stays near 60 MB and the server never sees an event. Everything around it (the plan, the baseline, the run's status) stays in the server, so a child that dies can't leave a run recorded as published.
- **The engineering process is tapestry's harness, run by reference** — book-of-work artifacts land in [`engineering-team/`](engineering-team/), workflows followed from [tapestry's `engineering-team/`](https://github.com/TapestryProtocol/tapestry/tree/main/engineering-team). One book (`shortest-path`) has run through it end-to-end.

## 9. Working on this codebase

Run it: [README](./README.md) (compose stack + `start.sh`). Checks: `poe check_all`; tests per README. Conventions (async-only, settings via Pydantic, lifespan-spawned consumers, the logger): [CLAUDE.md](./CLAUDE.md). Before naming anything, read [CONTEXT.md](./CONTEXT.md) and honor its avoid-lists. New working docs go in [`docs/`](docs/); decisions that constrain future work deserve an ADR (`docs/adr/` or the harness's `engineering-team/decisions/`); loose ends get a row in [`engineering-team/OPEN.md`](engineering-team/OPEN.md).
