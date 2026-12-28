# Intake log

Append-only. Raw requests, classification, and chosen phase path.
Protocol: run per tapestry's `engineering-team/` harness (workflows followed from
`~/repos/nous-clawds4/tapestry/engineering-team/`, artifacts written here —
docs-only, no harness port). Strictness: **Standard**. Gates: **interactive**.

---

## 2026-07-13 — shortest-path (follow-graph) API endpoint

**Raw request (David):** "I would like to build the feature filed here:
https://github.com/NosFabrica/brainstorm_server/issues/43" … "can we build it
using the engineering team protocol that is described in the tapestry
repository (at `repos/nous-clawds4/tapestry`)?"

**Source spec:** GitHub issue #43 "Add generic shortest-path (follow-graph) API
endpoint" (author: nous-clawds4) — full endpoint design, semantics, Cypher
approach, guardrails, and v1 scope checklist are in the issue.

**Classification:** Feature (new behavior).

**Strictness path (Standard):** all phases — Planning → Architecture →
Test Design → Implementation → Review; book close at the end.

**Book:** new, no PRD → acceptance frame captured in
`engineering-team/audits/shortest-path/book.md`.

**Epic:** `shortest-path` (new).

**Environment note:** local full stack is running (see
`brainstorm_one_click_deployment/docker-compose.dev-ports.yml`); Neo4j at
bolt://localhost:7688 with a live-accumulated FOLLOWS graph for integration
testing.

**Kickoff amendment (2026-07-13, David):** v1 scope narrowed to the single
`GET /shortestPath` endpoint — the batch variant from issue #43 is deferred
(recorded as out-of-scope in the book's acceptance frame). Auth posture
resolved: public read. Frame + path confirmed.

---

## 2026-10-27 — Your Assistant's Dictionary (the Assistant signs concept copies)

**Raw request (operator, in the Brainstorm-UI session that built the front end):**
"Let's build brainstorm_server#112 ourselves, since this is the session where the
corresponding front end was built."

**Source spec:** GitHub issue #112, "FEATURE REQUEST: Your Assistant's Dictionary — the
BA signs concept copies (kind 39998)", from Brainstorm-UI's
`docs/dictionary/ASSISTANT-COPY-ASK.md` (NosFabrica/Brainstorm-UI#299). Product decision:
Brainstorm-UI ADR 0009, accepted 2026-10-27 for Loom's K2.6.

**Classification:** Feature (new behavior). Light profile; Gate A found irreversibility
triggers (an event shape, a cross-repo contract, request routing), so an ADR is owed and
the story runs the **Standard** phases.

**Story:** `stories/assistant-dictionary/1-assistant-copies-concepts.md`.

**Epic:** `assistant-dictionary` (new).

**Base:** branched from #110 (`feat/settings-updates`, `e2ca872`) for the Assistant's relay
I/O; rebased onto `main` once #110 merges.

**Gate A (2026-10-27, operator):** scope, approach and ADR classification approved as
drafted. Gate-command deviation approved: `poe check_all` with integration tests deselected
(no local Neo4j/Postgres/Redis/strfry on the building machine), with parity evidence for the
143 integration tests.

---

## 2026-12-03 — The Brainstorm MCP and its OAuth 2.1 sign-in

**Raw request (operator, in the session that planned the public MCPs):** "Let's develop it all the way. Let's make
sure this is a first class feature."

**Source spec:** [`epics/public-mcp.md`](../epics/public-mcp.md) and the cross-repo contract of 2026-12-03 (the
Brainstorm MCP + OAuth section), agreed with the operator in that session; Brainstorm-UI's `/connect` and
brainstorm-k8s' `mcp` host were built against it in parallel.

**Classification:** Feature (new behavior). Light profile; Gate A found irreversibility triggers (an auth default, a
schema and migration, a cross-repo contract, response headers, request routing, a wire format), so an ADR is owed
and the story runs the **Standard** phases.

**Story:** `stories/public-mcp/1-brainstorm-mcp.md`. **ADR:** `decisions/public-mcp/0001-brainstorm-mcp-and-oauth.md`.

**Epic:** `public-mcp` (existing; this story is its steps 4 and 6).

**Gate A (2026-12-03, operator):** scope (the contract's Brainstorm MCP + OAuth section), approach (an in-process
OAuth 2.1 authorization server, consent at Brainstorm-UI, a hand-written JSON-RPC router over the existing services)
and the ADR classification approved together. Gate-command deviation, as for the dictionary story: `poe check_all`
with integration tests deselected; this story's own integration tests were run against a local PostgreSQL 16 and
Redis.

---

## 2026-12-08 — A switched-off trial route to SoundAI's model, for staging

**Raw request (operator, in the session that benchmarked the Observer's writer):** "should we add an easy to remove
module to the brainstorm-server so that we can deploy to staging for testing and remove if SouindAI is not a good
plan?"

**Classification:** Feature (new behavior). Light profile; no irreversibility trigger found (the closest,
content-type, judged not to apply to a new admin-only route off by default), so a **Design note**.

**Story:** `stories/soundai-trial/1-soundai-trial-route.md`.

**Epic:** none (a trial, to be reverted or replaced).

**Gate A (2026-12-08, operator):** scope, approach (an admin-only pass-through behind a flag, checking SoundAI's
rules first, one call at a time) and the Design-note classification approved ("yes, go ahead"). Gate-command
deviation as for the dictionary and MCP stories: `poe check_all` with integration tests deselected.

---

## 2026-12-15 — A metered gateway to SoundAI, with token limits per plan

**Raw request (operator):** "How can we keep track of the amount of tokens spent by each user on SoundAI and create
limits linked to our plans?", then "Let's implement this as a first-class feature."

**Classification:** Feature (new behavior). Light profile; Gate A found irreversibility triggers (a schema and
migration, an auth default, a cross-repo contract, response headers, request routing), so an ADR is owed and the story
runs the **Standard** phases.

**Story:** `stories/ai-gateway/1-metered-soundai-gateway.md`. **ADR:** `decisions/ai-gateway/0001-a-metered-soundai-gateway.md`.

**Epic:** none. Supersedes `stories/soundai-trial/1` (its route is removed).

**Gate A (2026-12-15, operator):** scope, approach (this server as the metered gateway the Observer's fallback writer
points at; per-Policy limit; a Postgres ledger) and the ADR classification approved as proposed; caller keys for
authentication, a rolling window per Policy, and the trial replaced. Gate-command deviation as for the dictionary, MCP
and trial stories: `poe check_all` with integration tests deselected.

---

## 2026-12-15 — Signed-in readers call the AI gateway with their session

**Raw request (operator):** "now that we have token limits, we need to allow users to use Sound AI in the Brainstorm
Assistant and Observer. By default, Sound AI should be the model they use. They can always add their claude/codex, but
it should not be necessary or they shouldn't even have to know this is a setting." Then: "Yes, go ahead with the
server side first".

**Classification:** Feature (new behavior). Light profile; Gate A found irreversibility triggers (an auth default, a
cross-repo contract, response headers), so an ADR is owed and the story runs the **Standard** phases.

**Story:** `stories/ai-gateway/2-signed-in-readers-call-the-gateway.md`. **ADR:** `decisions/ai-gateway/0002-signed-in-readers-call-the-gateway.md`.

**Epic:** none. Builds on `stories/ai-gateway/1`. The UI half is a Brainstorm-UI story.

**Gate A (2026-12-15, operator):** the approach put to them (a route taking the reader's session that charges the
reader signed in; the tool fields; CORS) approved with "Yes, go ahead with the server side first". Gate-command
deviation as for story 1: `poe check_all` with integration tests deselected.

## 2026-12-23 — Chats on GetSoundAI's chat models

**Raw request (operator):** "Do a review on how the assistant is using SoundAI", with GetSoundAI's table of keys and
models; then, to a chat key on the server and a model per job in the chat: "Build the split".

**Story:** `stories/ai-gateway/3-chat-models-on-their-own-key.md`. **ADR:** `decisions/ai-gateway/0003-chat-models-have-their-own-key.md`.
