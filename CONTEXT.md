# Server

Backend API that ingests Nostr events, maintains the trust graph, drives GrapeRank computations, and
publishes the resulting trust scores back to Nostr as signed events.

## Language

**Trusted Assertion (TA)**:
A signed Nostr kind-30382 event in which an Observer asserts a trust score for a single Observee. The
event's `d` tag is the Observee, and the `rank` tag is the score. One TA per Observer→Observee pair.
_Avoid_: assertion event, trust event, score event

**Observer**:
The user from whose perspective trust is computed and asserted. TAs are signed by the Observer's
dedicated assistant key, one per Observer.
_Avoid_: source, truster, viewer

**Observee**:
The user a Trusted Assertion is about — the subject being scored.
_Avoid_: target, subject, scoree

**User**:
Any pubkey known to Brainstorm: seen in the trust graph, or signed in. It need not belong to a person: a
key seen only in someone's follow list is a User, and so is a service's signing key. Every Observer is a
User, from the moment they sign in, even before they follow anyone and so before they are in the trust
graph.
_Avoid_: account (in code it means a signed-in login), member, customer

**User id**:
Brainstorm's own short identifier for a User, standing in for the pubkey inside our stores. Given once,
never changed and never reused. It never appears outside Brainstorm: the API and published events name
Users by pubkey.
_Avoid_: uid (as a domain word), internal key, account id

**House Observer**:
The Observer whose scores are Brainstorm's default, global view. Used when nobody's own Perspective
applies; always available.
_Avoid_: default observer, house key, global observer

**Publish run**:
The end-to-end processing of one Observer's GrapeRank result into Trusted Assertions: signing the
above-cutoff scores as TAs, deleting the ones that fell away, and persisting that the run published.
This is only the publish stage of a Brainstorm request, not the whole lifecycle.
_Avoid_: upload, batch, job

**Brainstorm request**:
One invocation of the full GrapeRank lifecycle for a single Observer — calculate scores, then the
Publish run. It is the unit the Scheduler admits and a worker processes. Moves through the request
states below. A request has a trigger source (periodic / scheduled / manual / admin).
_Avoid_: job, task

**Request states**:
The lifecycle a Brainstorm request moves through. Calculation is tracked by the request's status;
publishing by a parallel TA-publication status.
- **Waiting** — created and enqueued, not yet picked up (queued behind the admission limit, or awaiting a worker).
- **Ongoing** — a worker has picked it up and is calculating / publishing.
- **Success** / **Failure** — terminal. A Failure is terminal even if TA-publication never left Waiting.

**In-flight** (a.k.a. in-pipeline):
A request still progressing — Waiting or Ongoing, or Success with TA-publication still Waiting/Ongoing.
The Scheduler counts in-flight *scheduled* requests as backpressure and pauses admission while any exist.
_Avoid_: pending, active

**Abandoned request**:
A non-terminal (In-flight) request whose worker has died, so it will never progress on its own — e.g. a
worker that popped the job off its Redis lane, then was killed mid-run (a deploy or crash). Distinct from
a merely **queued** request, which is legitimately Waiting with its payload still in the Redis lane. The
tell: a queued request's payload is still in the lane; an abandoned one's has been popped and lost.
_Avoid_: stuck (ambiguous — a queued request also looks "stuck"), hung, orphaned ("orphan" already
means dead relay TAs in this context — a data-sink concept, not a request)

**Reap**:
To force an Abandoned request terminal (Failure, with an admin reason) so it stops counting as In-flight
and unblocks Scheduler admission. Reaping does **not** stop a live worker — it only marks the row; a
terminal (reaped) row cannot be resurrected by a late worker write-back.
_Avoid_: cancel (over-promises that in-progress work stops), abort, kill

**Scheduler**:
The leader-locked loop that admits overdue Observers as scheduled Brainstorm requests, up to an in-flight
target (backpressure). Yields to interactive (manual/admin) runs that are still moving. Periodic runs bypass its admission gate.

**Influence**:
The continuous trust score in [0,1] the GrapeRank calculation assigns each user from a given Observer's
perspective. Internal to the algorithm, and the scale on which preset cutoffs are expressed.
_Avoid_: score (reserve for Rank), weight, trust

**Rank**:
The published integer 0–100, `round(Influence × 100)` — the quantum that appears in a Trusted Assertion's
`rank` tag. The network's resolution is 1 rank point = 0.01 Influence.
_Avoid_: score, influence (Rank is the rounded, published form of Influence)

**Search relevance**:
How well a profile matches a search query, weighted by the Observer's trust in it. Query-relative and
not comparable across queries. It's returned in Open Ranking search's `rank` field but isn't a Rank.
_Avoid_: rank, score, relevance (the algorithm's name)

**Valid user**:
A user whose Influence clears the `0.02` publish cutoff (`CUTOFF_OF_VALID_GRAPERANK_SCORES`). Below it a
user is not published as a Trusted Assertion. Distinct from Verified (below).
_Avoid_: verified (a separate, preset-relative concept), trusted, published-worthy

**Verified follower / muter / reporter**:
For a given Observer and subject, the count of accounts following / muting / reporting the subject whose
own Influence, in that Observer's web of trust, clears the Observer's preset cutoff for that relationship
(raw Influence, strict `>`). "Verified" is relative to the Observer's chosen preset strictness and is
**orthogonal to Valid** — a verified rater need not itself be a Valid user. See ADR 0001.
_Avoid_: trusted follower (ambiguous with the tier bands), confirmed, real

**Hops**:
The follow-path distance from one account to another: the number of follows on the shortest chain
between them (0 = the same account). A Trusted Assertion carries a snapshot from its Observer's last run.
_Avoid_: distance (unqualified), degree (UI copy only), depth, separation

**Scorecard**:
One Observer's stored record for one Observee: the Influence, Hops and Verified-follower count from that
Observer's last run. One Scorecard per Observer→Observee pair; a Trusted Assertion publishes the Rank
taken from it. No Scorecard means the Observer's last run did not reach that Observee, or gave it a
negligible Influence. An Observer has a Scorecard for themselves.
_Avoid_: score (reserve for Rank), card, metrics card, score row

**Score algorithm**:
One way of scoring an Observer's network, under a unique name (`graperank`, `graperank_jacobi`, `graperank_v2`). The worker runs
it; the server declares it under the same name. An Observer is on one algorithm at a time, and each run names the
one that scored it. `graperank` as an Observer's algorithm means the standard scoring: the deployment decides which
algorithm that is (`STANDARD_SCORE_ALGORITHM`).
_Avoid_: engine, scorer, model

**Revision**:
An algorithm's counter, raised only when its scores can change. A run's result records the revision that scored
it; shown with the name as `graperank@1`.
_Avoid_: version

**Declaration**:
What an algorithm says it reads and gives back: its inputs, whether it honours compromised keys and designations,
its extras and its reporter rules. The pipeline acts on the declaration, and tests hold the algorithm to it.

**Extra**:
A count on a Scorecard beyond Influence and hops, declared by name (`trusted_followers`). Some are stored, some
are published as Trusted Assertion tags.

**Compromised account**:
An account whose key is in someone else's hands. Held at Rank 0; public, with the proof, so readers are warned.

**Blocked account**:
An account our services don't show at all. Held at Rank 0; private: we say it isn't available, never why.
_Avoid_: banned (a ban is a relay's: it refuses the account's events), muted, compromised (that one is public)

**Label**:
What an account is found to do: scam, spam or impersonation, or that it is a bot, which is no accusation. A label
is proposed by the labelling service and has an effect only once confirmed, by an admin or by its Campaign.
_Avoid_: flag, ban, reputation (a Label says what an account does, a score how far it is trusted)

**Campaign**:
Posts many accounts share, found harmful. An admin confirms it once and every account in it gets its Label.
_Avoid_: ring, botnet

**Path network**:
Everything that links one account to another at the shortest Hops: every Path between them, together,
with its Connectors grouped by hop. Directed — the Path network from A to B is not the one from B to A.
_Avoid_: connection (UI page copy only; the server's "connections" are follower/following lists), layered network

**Path**:
One shortest chain of follows from one account to another, ends included. A Path network holds one or many.
_Avoid_: route, chain

**Connector**:
An account on a Path other than its two ends.
_Avoid_: intermediary, hop (a hop is a step, not an account), middleman

**Tagging target**:
The kind of thing a Tag was applied to: people, one event kind (notes, articles, listings), or the items
of one DList (books, GitHub Accounts), where an item's DList is the header its own `z` names. One Trusted
List is built per Observer, Tag and tagging target used. See ADR trusted-lists/0002. Not the Observee: a
tagging target is a kind of thing, never one user being scored.
_Avoid_: category, content category (the Loom roadmap and Tapestry's spawning draft use these), target (unqualified)

### Entitlement and support

**Policy**:
A `scheduling` row — the recalculation cadence, quotas and included capabilities a user holds. What a
`billing_plan` grants rather than the plan itself: several plans (monthly beside yearly) may grant one
Policy, and all of them grant identically. See ADR 0003.
_Avoid_: tier (a Tier is a GrapeRank score band — see Verified), plan (a `billing_plan` row is the
Flash-plan-to-Policy mapping, not the Policy)

**Ticket**:
One support conversation opened by a Requester: a subject, a category, and the thread of messages and
lifecycle events beneath it.
_Avoid_: request (a Brainstorm request is a GrapeRank run), case, issue

**Requester**:
The user who opened a Ticket — the same person an Observer is, named for the role they hold in support
rather than in the trust graph.
_Avoid_: observer (nothing about a Ticket has a perspective), reporter (already means a rater in the
trust graph), customer, client
