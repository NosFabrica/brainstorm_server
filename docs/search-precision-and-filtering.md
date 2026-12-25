# Search precision + NIP-50 sort/filter: where it stands

_Last updated: 2026-12-25. Owner: search. Audience: the team._

This note used to describe two fixes in `app/core/vespa.py` and the internal
Vespa schema (`doc.sd`). Both are gone: the server dropped its internal Vespa on
2026-10-14 and no longer builds search queries or owns a schema. The two
problems are still real, and both are now solved in the search relay. This is
the current picture, plus what the original work taught us.

## Where search lives now

| Piece | Home |
|---|---|
| Search service | The shared search relay (`wss://search.brainstorm.world`, the `vespa-relay` repo). One relay serves staging and prod. |
| Schema + rank profiles | `vespa-eventstore`, `engine/app/schemas/event.sd`. `vespa-relay` pulls it in as a version-pinned library, it ships inside the relay image, and the relay's chart deploys whatever that image contains. |
| Query building, NIP-50 grammar | `vespa-eventstore` (the store compiles the `search` string). |
| This server | ORE-05 `POST /search/pubkeys` only, forwarded to the relay ([`open_ranking/search.py`](../app/routers/open_ranking/search.py), [`app/core/search_relay.py`](../app/core/search_relay.py), `SEARCH_RELAY_URL`). We publish the kind-30382 assertions the relay mirrors; we write to no search index. |

Removed from this repo: `app/core/vespa.py`, the NIP-50 relay router,
`/search/byText`, and every copy of `doc.sd`. There is no hand-maintained schema
copy left anywhere, which is what let the old one drift.

## Problem 1: garbage in results, exact matching suffers

### What went wrong (still worth knowing)

- **Fuzzy matching was too loose.** Two edits with a one-character prefix pulls
  in a cloud of unrelated names.
- **`matchCount()` does not tell exact from fuzzy.** Vespa counts a fuzzy or
  prefix hit like an exact one, so a rank term built on `matchCount` alone pays
  both the same.
- **A trigram OR is a firehose.** Any shared three-character run qualifies a
  document. Trigrams are a recall net, not a ranking signal.
- **A trigram weight could outscore a real token match.** The first fix capped
  the trigram term below one exact token match.

### How it is solved now

The relay's profiles rank in **match tiers**, so the guarantee is structural
instead of a matter of tuned constants:

- A real token match sits in a band above trigram-only noise.
- Inside the token band, exact matches bucket above typo matches.
- A document that really matched a column is **floored** at the text cutoff: it
  ranks last, it is never dropped.
- Trigram-only and prefix-only hits never set `matchCount`, score 0 against the
  cutoff, and the default profile drops them.
- A client can switch typo and prefix matching off per word by quoting it
  (`"name"`).

The functions to read are `real_match()`, `floored_text_score()` and
`text_score()` in `event.sd`. Their comments are the reference.

## Problem 2: NIP-50 `sort:` / `filter:`

### Why it could not be post-processing

The per-observer score is not a stored, queryable field. It is computed at query
time from a tensor cell picked by the observer, so YQL cannot filter on it and
there is nothing to `order by`. Sorting or filtering after the fact means
over-fetching and re-ranking in the application. The fix was to make the metric
the first-phase expression and gate on a per-query floor inside the rank
profile. That design carried over to the relay unchanged.

### What the relay supports

Extensions travel inside the NIP-50 `search` string:

| Token | Effect |
|---|---|
| `observer:<hex>` | Rank through that pubkey's web of trust. A NIP-42 login is an implicit observer. |
| `sort:rank` / `sort:rank:asc` | Trust order within each match tier. |
| `sort:followers` | Verified-follower-count order within each match tier. |
| `sort:text` | Pure-text relevance, ignoring the observer. |
| `sort:recent` | Same match set, newest first, still trust-gated. |
| `filter:rank:gte:N` / `filter:rank:gt:N` | Raise the trust floor from the default 2 to N (0–100). |
| `include:spam` | Lift the default trust floor. |

Two things differ from the first version:

- **Sorting no longer ignores match quality.** `sort:rank` orders by trust
  *inside* a match tier, so a high-trust trigram accident cannot outrank a real
  name match.
- **There is a default trust floor of 2.** The old default dropped only
  non-positive scores.

The gate is the same mechanism as before: a hit below `query(min_rank)` maps to
a sentinel far under `rank-score-drop-limit` and Vespa drops it. It is a
lower-bound gate, so only `gte` and `gt` exist. `lte`, `lt` and `eq` would need
the per-observer scores re-modelled as a range-queryable field and a full
re-feed, and are still not offered.

With no observer resolved, trust ranking is impossible: the search falls back
to pure-text relevance and the trust tokens do nothing.

### ORE-05 on this server

`POST /search/pubkeys` does not translate anything. The body goes to the relay
with our House Observer added as `observer` (and the NWT signer forced as `pov`
when auth is on). Status, body, `X-Reason` and `Retry-After` come back
unchanged; the relay validates, ranks and gates.

## Changing search behaviour

- The change goes in `vespa-eventstore`, not here. A rank-config change needs no
  re-feed; a change to a document field does.
- Do not eyeball weights. `vespa-eventstore/docs/search-evaluation.md` is the
  protocol: pinned regression suites, graded topics, paired deltas against the
  baseline in the same run.
- It reaches the relay when `vespa-relay` bumps its store pin and a new relay
  image is deployed. No server deploy is involved.
- The relay is shared by staging and prod, so a load test or an experiment on it
  hits prod.
