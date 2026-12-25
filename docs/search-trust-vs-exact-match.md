# Search ranking: trust vs exact matches

_Last updated: 2026-12-25. Owner: search. Audience: the team._

Follow-on to [`search-precision-and-filtering.md`](search-precision-and-filtering.md).
That note is about text against text. This one is about text against trust: the
per-observer score used to be so much larger than any text signal that a genuine
name match from a low-trust account fell off the end of the results.

The problem was found on the server's internal Vespa (profile
`name_and_quality_score_only` in `doc.sd`). That Vespa was dropped on
2026-10-14. Ranking now lives in the search relay: `vespa-eventstore`,
`engine/app/schemas/event.sd`, default profile `search`. The problem, the
product rule and the fix that shipped are below.

## The problem (staging, 2026-06-28)

An account whose `name` and `display_name` were exactly the query word did not
appear in the results for that word. It was indexed, it matched, and it had a
low but positive trust score (11) for the default observer.

It was not filtered and it was not a recall miss. It was buried:

| Result | Match | Relevance | Trust score |
|---|---|---|---|
| #1 | trigram only | 1053 | 94 |
| #2 | trigram only | 1043 | 97 |
| #3 | trigram only | 1030 | 98 |
| #400 (last hit returned) | trigram only | 895 | high |
| The exact match | exact token, both name fields | 166 | 11 |

None of the top results was the query word. They shared a three-character run
with it and rode a near-maximal trust term.

### Root cause

The blend was additive and the terms were on different scales:

```
relevance = text (0 … ~200) + trust boost (0 … 1000)
```

An exact single-word name match scored about 110 and a trigram-only match up to
80, a 30-point spread, against a trust term of up to 1000. Ranking was in effect
"sort by trust; text barely matters". The trigram OR recalled every high-trust
account sharing any three characters, and additive trust floated them all above
the real match.

## What we want

- **Trust leads at the top.** Among genuine matches, the most trusted account
  ranks first.
- **A genuine name match outranks a trigram-only accident.**
- **Low-trust exact matches still appear**, below high-trust exact matches and
  above the noise.

## Options considered

| Option | Idea | Outcome |
|---|---|---|
| Two-phase (text first, blend second) | Re-rank only good text matches | Rejected. It changes which documents get re-ranked, not the formula that orders them. |
| A: tiered additive | Add a constant for a real token match, large enough to clear the trust ceiling | The tier idea shipped, as a ladder of match tiers. |
| B: multiplicative | Text × trust, so weak text cannot float on trust | Shipped, combined with the tiers. |
| C: shrink trust to a tie-breaker | Cap the trust term below the text spread | Rejected. It gives up trust-led ranking at the top. |

## What shipped

The default profile multiplies a tiered text score by a trust curve:

```
score = floored_text_score() * wot_mult()
```

- **Text is a ladder of match tiers.** Name match, perfect match, near match,
  weak match, affiliation and bio each have their own rung, with bm25 ordering
  inside a rung. Trigram-only noise stays low and is dropped.
- **Trust multiplies; it is never added.** Low text cannot be lifted over a
  better match by trust alone.
- **The trust curve is gated and convex.** Below `query(min_rank)` the
  multiplier is 0 and the hit is dropped. Above it, the multiplier is
  `1 + w_wot · (score − min_rank) ^ w_wot_pow`, with the delta clamped to the
  0–100 scale.
- **`w_wot = 0` is pure text**, and so is any search with no observer resolved.

### One deliberate change to the rule

The original rule said trust must never let a lower tier jump a higher one. The
shipped curve relaxes that on purpose. With the first, concave (log) curve the
whole trust span was smaller than every rung ratio, so trust could not cross a
tier at all, and a highly trusted account that mentioned the query in its bio
was buried under barely trusted accounts merely named it (reported 2026-08-02).
The convex curve makes crossing possible but expensive: only an overwhelming
trust advantage crosses a tier. The calibration is derived in the schema
comments at `query(w_name_tier)`.

So the rule today is: **match quality is the primary partition, trust orders
within it, and only a very large trust advantage crosses a partition.**

### Sorted searches

`sort:rank`, `sort:rank:asc` and `sort:followers` use their own profiles. They
keep the match tiers on top and order by trust or follower count inside a tier,
so the original bug cannot come back through a sort token.

## Tuning

- The knobs are query inputs (`w_wot`, `w_wot_pow`, `min_rank`, the tier
  weights). They are rank-config: changing them needs no re-feed.
- `min_rank` is also the curve's anchor, not only the gate. A caller that wants
  no gate sends `min_rank = 0`; it does not leave the input out.
- Evaluate against the baseline in the same run, on graded topics, per
  `vespa-eventstore/docs/search-evaluation.md`. Do not judge a ranking change
  from one query.
- None of this is tuned from this repo. The server forwards ORE-05 to the relay
  and returns its answer as is.
