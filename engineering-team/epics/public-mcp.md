# Epic: public MCPs for Brainstorm

**Status:** Active. Gate A held on 2026-12-03 ("Let's develop it all the way. Let's make sure this is a first class feature"). The cross-repo contract of 2026-12-03 fixed the details below where this plan first differed; each repo writes its own ADR (brainstorm_server: [`decisions/public-mcp/0001`](../decisions/public-mcp/0001-brainstorm-mcp-and-oauth.md), story [`stories/public-mcp/1-brainstorm-mcp.md`](../stories/public-mcp/1-brainstorm-mcp.md)).
**Source:** A design conversation of 2026-12-02 and 2026-12-03, first drafted in NosFabrica/brainstorm-connector and moved here.

Brainstorm's functions become available to anyone's AI agent through two MCPs, split by workload. This replaces the idea of opening NosFabrica/brainstorm-connector to outside users (its ADR 0001 left that "a later decision"). That connector stays the team's and doesn't change. Its guide, which serves the docs, stays team-only: NosFabrica/docs is public on GitHub for outside readers.

## The split: by workload

There are two MCPs, split by the kind of work they do. (The one in vespa-relay was the "Events MCP" until 2026-12-04,
when it was renamed the **Relay MCP**; its tools keep their names, `events_search` and `events_count`.)

| | Relay MCP | Brainstorm MCP |
|---|---|---|
| Runs in | **vespa-relay**, on its own instance | **brainstorm_server**, as one thin router |
| What | Nostr events: search, count and export, up to 20,000 a query | People, trust and your account |
| Data | Vespa | Neo4j and Postgres, through the services that already exist |
| Load | High throughput, streamed | Ordinary request and response, small bounded answers |
| Sign-in | None. An npub in the URL picks whose trust ranks the results. | Required for every tool, with any nostr key |
| Address | `https://search.brainstorm.world/mcp` and `/mcp/npub1…` | `https://brainstorm.world/mcp` (staging: `https://brainstorm-staging.nosfabrica.com/mcp`), the site's own host (ADR public-mcp/0001 D25; planned as `mcp.brainstorm.world`, which never served) |
| Cluster | brainstormk2, beside the relay | brainstormk1, beside the server |

The two MCPs never call each other, and no capability appears in both. The Relay MCP is on the search relay's own host, not under `brainstorm.world/mcp`, because the relay and the server run on different clusters: one host can't route to both without a cross-cluster hop.

## How an agent knows which to use

- **One rule.** Events, posts, notes, lists, labels, or many of them go to the Relay MCP. People, trust, connections, or your Brainstorm account go to Brainstorm.
- **Names.** The servers are the Relay MCP (its server name is vespa-relay's; it was `brainstorm-events`) and "Brainstorm" (`brainstorm`). Event tools start `events_`. Graph tools start `brainstorm_`, and account tools start `my_`.
- **Instructions that point to each other.**
  - Relay MCP: "Reads nostr events from Brainstorm's search relay, ranked through an npub's web of trust (this URL's npub, an `observer:` in the query, or Brainstorm's default view). For trust scores, followers, paths between people, alerts, or your own Brainstorm account, use the Brainstorm MCP at https://brainstorm.world/mcp (sign-in); if it isn't connected, tell the person to add it."
  - Brainstorm: "People, trust and your Brainstorm account, as the signed-in person (<npub>). To search, count or export nostr events ranked through you, use the Brainstorm Relay MCP at https://search.brainstorm.world/mcp/<npub of the signed-in person>; if it isn't connected, tell the person to add that URL." It knows the signed-in npub, so it hands over the exact URL.
- **Answers that redirect a wrong guess.** A call that belongs on the other server says where to go, and doesn't return an empty answer.
- **The same identifiers on both.** npubs, event ids and `kind:pubkey:d` addresses are written the same way, so an agent can carry results from one to the other unchanged.
- **People connect them, agents can't.** An instruction can only tell the person which URL to add.

## Relay MCP (vespa-relay)

**Settings.** Other people run vespa-relay, so nothing in it names Brainstorm, and it reuses the relay's own settings wherever one exists.

| Setting | What it is | On the relay's MCP instance |
|---|---|---|
| `MCP_ENABLED` | Mounts `POST /mcp`, `POST /mcp/{npub}`, `GET /mcp/search`; off by default, like `ORE_ENABLED` | on |
| `MCP_DEFAULT_OBSERVER` | Whose trust ranks a search that names no npub. The relay has no house observer of its own. Unset, an anonymous search must name one. | Brainstorm's House observer |
| `MAX_LIMIT`, `DEFAULT_LIMIT` | The relay's own. A tool's `limit` means what a REQ's `limit` means; above `MAX_LIMIT` it is clamped and the answer says so. | `MAX_LIMIT=20000`, `DEFAULT_LIMIT=500` on the MCP instance only; the serving relay keeps 5,000 |
| `MCP_CONCURRENCY` | Calls and exports in flight; above it, "busy, retry in N s" | 8 |
| `MCP_BRAINSTORM_URL`, `MCP_PUBLIC_URL` | Named in the instructions; base of export links | defaults |
| `RELAY_READ_ONLY` | A new relay mode, independent of the MCP: opens the store read-only, refuses EVENT (`blocked: read-only relay`), starts no ingest, mirror, sweeper, stats, reconcile, profile publish or schema deploy | on (the MCP instance) |

**Routes.**
- The HTTP routes go in `:relay`, beside `OpenRankingRoutes` and `HttpRelayRoutes`.
- The transport is Streamable HTTP with stateless JSON, one message per request, as in NosFabrica/brainstorm-connector's `server/mcp.ts`.
- `/mcp` ranks by an `observer:` in the query, else `MCP_DEFAULT_OBSERVER`. `/mcp/<npub>` ranks through that npub. There's no token anywhere: trust scores are public, so naming an npub proves nothing and needs nothing.
- The JSON-RPC layer is hand-written (no SDK), in both repos: stateless, JSON answers, one message per POST, protocol versions `2025-11-25`, `2025-06-18`, `2025-03-26` (this server adds `2026-07-28` beside them: ADR public-mcp/0001 D21), batches refused, GET 405, tool failures as `isError` results.

**Tools.**
- **`events_search`** takes a query in the search box's language, compiled on the server into NIP-01 filter fields and NIP-50 text. It's read through the same path as a REQ (`NostrRelayServer.query`), behind the same admission control. `limit` runs up to `MAX_LIMIT`. Results that fit in one answer come inline. Otherwise the answer gives:
  - the total;
  - the first rows;
  - a summary by kind, author and time span;
  - a link to the whole result as JSONL, sent as an MCP `resource_link` and also as a plain URL.

  The link is a GET form of the same query (`/mcp/search?…`, renamed from `/mcp/export` on 2026-12-04). It holds no state and needs no key, since making it is no different from making the call. Opening it streams the result from the store as NDJSON lines through a gzip flushed line by line, as NIP-FE does, so the server holds one page at a time.
- **`events_count`** counts and groups with Vespa's own grouping. Examples: the reviews of one place with average stars, the most active authors on `#x` in a month, how many of a list's items fall in each category. Its guards are under Load.

**Compiling the search language.** The language is parsed in JavaScript today: vespa-relay's `web/shared/query.js`, and Brainstorm-UI's grammar, which the team connector's search tool vendors. The server needs a Kotlin compiler. The build generates test cases from the JavaScript (node already runs for `:web:jsTest`) and fails when the Kotlin output differs.

**Its own instance.** It's the same image, run as a separate deployment (`vespa-relay-mcp`) with `MCP_ENABLED` and `RELAY_READ_ONLY`, its own pod, JVM heap and memory limit. It reads the same Vespa and accepts no publishes. A spike or a bug restarts that pod, not the relay brainstorm.world searches through.

### Load and abuse

What the relay already does, from its docs:
- A read is cut into pages of up to `MAX_LIMIT`.
- Events go out one at a time, over NIP-FE as NDJSON lines.
- `HTTP_RELAY_TOTAL` bounds how many HTTP commands run at once. There is no per-address cap.

Memory follows **how many reads run at once × the page size**, never how much a query matches.

| Guard | Why |
|---|---|
| A cap on MCP calls and exports in flight on the instance, under `HTTP_RELAY_TOTAL`; above it, "busy, retry in N s" | The pod slows down and doesn't fall over |
| A daily budget of events per npub, weighted by trust (an npub with no score gets little), and per IP | Hosted apps call from a few shared addresses, so limits per IP alone would throttle all of their users together. The npub is unproven, but borrowing a real person's only spends their budget. |
| Answers ranked by the default observer cached for 1–2 minutes | Many agents asking the same thing cost the store once |
| `events_count` must name a narrow scope: a kind plus a window of at most 90 days, or one author, list, place or address. Groups are capped with `max(N)`; grouping is ordered and has a timeout. No grouping over all authors or all tags. | `group(pubkey)` over everything collects the whole author set, and a per-bucket version of it ran the Vespa engine out of memory twice (`docs/layout.md`). A `kind` filter limits the groups, not the walk. |

The limits are counted in memory, per pod, until traffic shows a shared counter is needed.

## Brainstorm MCP (brainstorm_server)

**One thin router.** `app/routers/mcp/` calls the services the HTTP routes already use. It adds a way into existing features, not new logic. Its JSON-RPC layer is hand-written, so no new dependency (open question 6).

**Sign-in for every tool, with any nostr key.**
- brainstorm_server becomes an OAuth authorization server for its own MCP:
  - `/.well-known/oauth-authorization-server`;
  - registration by client ID metadata document, plus dynamic registration for older clients;
  - `/oauth/authorize`, which redirects the browser to Brainstorm-UI's `<FRONTEND_URL>/connect?request=<id>`;
  - `GET /oauth/requests/{id}`, which the consent page reads, and `/oauth/decide`, which it calls with the session JWT (`verify_token`);
  - `/oauth/token`, with PKCE S256 only, and `/oauth/revoke`.
- Access tokens are HS512 JWTs (`typ: at+jwt`, their own secret `MCP_SIGNING_KEY`, `hs512:` + 64 bytes; ES256 under a P-256 key until ADR public-mcp/0001 D26), last an hour, with `iss` = `aud` = `MCP_PUBLIC_URL`. Refresh tokens rotate, and only their hash is stored; reusing a replaced one ends the grant.
- Two tables, `mcp_client` and `mcp_grant`: one Alembic migration. Bumping `session_version` (`sessions/revoke`) also ends MCP grants.
- The MCP checks tokens in the same process, so no keys travel between services.

**The consent page: `/connect` in Brainstorm-UI.**
- It shows the app's name, what it gets, and Allow or Deny.
- Someone already logged in to brainstorm.world clicks once. Anyone else goes through Brainstorm's usual login, with every signer it supports.
- "Connected apps" in Settings lists the person's grants and disconnects them (`GET`/`DELETE /oauth/grants`; contract
  addendum, built in round 2, ADR public-mcp/0001 D14).
- Native apps (Cursor, VS Code, mobile) connect with their own scheme (`cursor://…`), PKCE mandatory; the page warns
  that it hands access to an app on this device (ADR D13). Contract Addendum 2: the scheme must be reverse-DNS or in
  `MCP_APP_SCHEMES` (default `cursor,vscode,vscode-insiders,windsurf,zed`) and off an extended blocklist; the page
  doesn't follow a Deny to an app; the server shows an opaque app callback whole (ADR D7, round 3).

**Tools, from what brainstorm_server already does.**

| Tool | From | v1 |
|---|---|---|
| `brainstorm_trust` | ORE-03 `/rank/pubkeys`, `/user/trustSignals`, `/compromised` | yes |
| `brainstorm_profile` | `/user/{pubkey}/overview`, `/stats`, ORE `/stats/pubkey`, `/compromised/{pubkey}` | yes |
| `brainstorm_connections` | ORE-06/07 `/followers`, `/muters`, `/user/{pubkey}/connections` | yes |
| `brainstorm_path` | `/shortestPath` | yes |
| `brainstorm_alerts` | `/networkAlerts` | yes |
| `brainstorm_merchants` | ORE-04 `/recommend/pubkeys` | optional |
| `my_graperank` | `/user/graperankResult`, `/user/self` | yes, read |
| `my_preset` | `/graperank/preset`, `/presets` | yes; choosing among presets only, custom values stay admin-only |
| `my_subscription` | `/user/subscription` | yes, read |
| `my_support` | `/user/support` | yes, read |
| `my_assistant` | `GET` assistant duty menu, treasure map | yes, read |
| `my_graperank_run` | `POST /user/graperank` | later; already throttled; the agent confirms first |
| Assistant publishing | `POST` assistant profile, duty menu, treasure map, dictionary | later: these sign with your assistant key |

Graph answers rank through the signed-in person.

**Never an MCP tool:**
- `sessions/revoke`, `/passkeyVault`, `/authChallenge`: security actions and the login itself;
- everything under `/admin` and `/admin/billing`;
- `/webhooks`;
- ORE-05 `/search/pubkeys`: profile search is the Relay MCP's.

**Limits.** The Redis limiter already there: `/mcp` per pubkey (`MCP_RATE_LIMIT_PER_MINUTE`, 60), `/oauth/*` per IP (`OAUTH_RATE_LIMIT_PER_MINUTE`, 300: hosted apps share egress addresses), refreshes per grant. After the security review (ADR D18): registration per IP per hour (`OAUTH_REGISTER_RATE_LIMIT_PER_HOUR`, 10), metadata-document fetches per IP per minute (30), and a cap on unused registrations (`MCP_MAX_UNUSED_CLIENTS`, 50,000).

## Order of work

1. **ADRs.**
   - vespa-relay: an MCP in the relay, behind a flag, on its own instance.
   - brainstorm_server: an OAuth authorization server and an MCP router. This trips the Light profile's triggers for an auth default, a migration and a cross-repo contract.
2. **Relay MCP** (then called the Events MCP).
   - the settings and the endpoint;
   - the Kotlin compiler and its test cases generated from the JavaScript;
   - `events_search` with inline answers and the export link;
   - the guards.
3. **`events_count`,** measured against a mirror-sized corpus before it ships.
4. **brainstorm_server sign-in.** Discovery, register, authorize, decide, token, the migration and tests.
5. **Brainstorm-UI `/connect`.** It can be built against step 4 on staging.
6. **Brainstorm MCP router.** The v1 tools above, over the existing services.
7. **Hosting** through brainstorm-k8s:
   - the relay's MCP instance, with no ingest and its own memory limit;
   - `brainstorm.world` (the site's own host; staging `brainstorm-staging.nosfabrica.com`): `/mcp`,
     `/.well-known/oauth-` and `/oauth/` to brainstorm_server, everything else to Brainstorm-UI (ADR public-mcp/0001
     D25; the plan's own host `mcp.brainstorm.world`, with its `/` → `/mcp` rewrite, was dropped); `/mcp` on
     `search.brainstorm.world` to the relay's MCP instance.

   A merge to brainstorm_server's `main` reaches production only when its pod restarts, so plan that restart.
8. **Try it** with Claude, ChatGPT and a phone, under a load test. Then announce it.

Steps 2–3 and 4–6 don't depend on each other, so they can run in parallel.

## Open questions

1. ~~**Which grammar is the reference.**~~ Settled by the contract: the relay's `web/shared/query.js`, with parity fixtures generated from it.
2. **The relay's owners.** Do they want this in their codebase, and another instance to run?
3. ~~**An instance that accepts no publishes.**~~ A new setting, `RELAY_READ_ONLY`, independent of the MCP.
4. **Vespa at depth.**
   - Does a page come back from Vespa as one response or stream? (Confirm in vespa-eventstore.)
   - Does `maxHits` allow 20,000?
   - Can a search sorted by trust rank go 20,000 deep under `maxOffset`, or does it have to return the top ranks first and the rest by time?
5. **Export links in chat apps.** Can Claude.ai's and ChatGPT's code sandboxes fetch the Relay MCP's export links (`search.brainstorm.world/mcp/search`)? If not, the person downloads the file and the model works from the summary.
6. ~~**The Python MCP layer.**~~ Hand-written (ADR public-mcp/0001 D9).
7. **The team tool.** A6.13 (NosFabrica/brainstorm-connector, `docs/loom/A6.13.md`) retires the team `brainstorm_search` when E5.2 ships. Do these MCPs count as that, or is E5 still separate?
8. **Brainstorm-UI access.** That repo isn't in this session, so the `/connect` design is from its outside. Its owners should check how it reads the session.

## Found along the way

`app/core/search_relay.py` in brainstorm_server holds its NIP-FE reads to 2 at a time, citing a per-client cap of 2 (`HTTP_RELAY_PER_CLIENT`). vespa-relay's `docs/configuration.md` says that cap was removed, and `HTTP_RELAY_TOTAL` is now the only limit. The comment is out of date. Whether 2 is still the right local limit is a separate call.
