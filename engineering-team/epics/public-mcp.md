# Epic: public MCPs for Brainstorm

**Status:** Proposed. This is a draft plan, not an accepted decision. Each repo writes its own ADR before building (see Order of work).
**Source:** A design conversation of 2026-12-02 and 2026-12-03, first drafted in NosFabrica/brainstorm-connector and moved here.

Brainstorm's functions become available to anyone's AI agent through two MCPs, split by workload. This replaces the idea of opening NosFabrica/brainstorm-connector to outside users (its ADR 0001 left that "a later decision"). That connector stays the team's and doesn't change. Its guide, which serves the docs, stays team-only: NosFabrica/docs is public on GitHub for outside readers.

## The split: by workload

There are two MCPs, split by the kind of work they do:

| | Events MCP | Brainstorm MCP |
|---|---|---|
| Runs in | **vespa-relay**, on its own instance | **brainstorm_server**, as one thin router |
| What | Nostr events: search, count and export, up to 20,000 a query | People, trust and your account |
| Data | Vespa | Neo4j and Postgres, through the services that already exist |
| Load | High throughput, streamed | Ordinary request and response, small bounded answers |
| Sign-in | None. An npub in the URL picks whose trust ranks the results. | Required for every tool, with any nostr key |
| Address | `mcp.brainstorm.world/events` and `/events/npub1…` | `mcp.brainstorm.world` |

The two MCPs never call each other, and no capability appears in both.

## How an agent knows which to use

- **One rule.** Events, posts, notes, lists, labels, or many of them go to Events. People, trust, connections, or your Brainstorm account go to Brainstorm.
- **Names.** The servers are "Brainstorm events" and "Brainstorm". Event tools start `events_`. Graph tools start `brainstorm_`, and account tools start `my_`.
- **Instructions that point to each other.**
  - Events: "Reads nostr events, ranked through an npub's web of trust. For trust scores, connections, paths between people, or your Brainstorm account, use Brainstorm at `mcp.brainstorm.world`. If it isn't connected, tell the person to add it."
  - Brainstorm: "People, trust and your account, as the signed-in person. To search, count or export events ranked through you, use Brainstorm events at `mcp.brainstorm.world/events/<your npub>`." It knows the signed-in npub, so it hands over the exact URL.
- **Answers that redirect a wrong guess.** A call that belongs on the other server says where to go, and doesn't return an empty answer.
- **The same identifiers on both.** npubs, event ids and `kind:pubkey:d` addresses are written the same way, so an agent can carry results from one to the other unchanged.
- **People connect them, agents can't.** An instruction can only tell the person which URL to add.

## Events MCP (vespa-relay)

**Settings.** Other people run vespa-relay, so nothing in it names Brainstorm, and it reuses the relay's own settings wherever one exists.

| Setting | What it is | On mcp.brainstorm.world |
|---|---|---|
| `MCP_ENABLED` | Mounts the MCP; off by default, like `ORE_ENABLED` | on |
| `MCP_DEFAULT_OBSERVER` | Whose trust ranks a search that names no npub. The relay has no house observer of its own. Unset, an anonymous search must name one. | Brainstorm's House observer |
| `MAX_LIMIT`, `DEFAULT_LIMIT` | The relay's own. A tool's `limit` means what a REQ's `limit` means. | `MAX_LIMIT=20000` on the MCP instance only; the serving relay keeps 5,000 |

**Routes.**
- The HTTP routes go in `:relay`, beside `OpenRankingRoutes` and `HttpRelayRoutes`.
- The transport is Streamable HTTP with stateless JSON, one message per request, as in NosFabrica/brainstorm-connector's `server/mcp.ts`.
- `/events` ranks by an `observer:` in the query, else `MCP_DEFAULT_OBSERVER`. `/events/<npub>` ranks through that npub. There's no token anywhere: trust scores are public, so naming an npub proves nothing and needs nothing.

**Tools.**
- **`events_search`** takes a query in the search box's language, compiled on the server into NIP-01 filter fields and NIP-50 text. It's read through the same path as a REQ (`NostrRelayServer.query`), behind the same admission control. `limit` runs up to `MAX_LIMIT`. Results that fit in one answer come inline. Otherwise the answer gives:
  - the total;
  - the first rows;
  - a summary by kind, author and time span;
  - a link to the whole result as JSONL, sent as an MCP `resource_link` and also as a plain URL.

  The link is a GET form of the same query (`/events/export?…`). It holds no state and needs no key, since making it is no different from making the call. Opening it streams the result from the store as NDJSON lines through a gzip flushed line by line, as NIP-FE does, so the server holds one page at a time.
- **`events_count`** counts and groups with Vespa's own grouping. Examples: the reviews of one place with average stars, the most active authors on `#x` in a month, how many of a list's items fall in each category. Its guards are under Load.

**Compiling the search language.** The language is parsed in JavaScript today: vespa-relay's `web/shared/query.js`, and Brainstorm-UI's grammar, which the team connector's search tool vendors. The server needs a Kotlin compiler. The build generates test cases from the JavaScript (node already runs for `:web:jsTest`) and fails when the Kotlin output differs.

**Its own instance.** It's the same image, run as a separate deployment with `MCP_ENABLED` and its own pod, JVM heap and memory limit. It reads the same Vespa and accepts no publishes. A spike or a bug restarts that pod, not the relay brainstorm.world searches through.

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

**One thin router.** `app/routers/mcp/` calls the services the HTTP routes already use. It adds a way into existing features, not new logic.

**Sign-in for every tool, with any nostr key.**
- brainstorm_server becomes an OAuth authorization server for its own MCP:
  - `/.well-known/oauth-authorization-server`;
  - registration by client ID metadata document, plus dynamic registration for older clients;
  - `/oauth/authorize`, which redirects the browser to Brainstorm-UI's `brainstorm.world/connect`;
  - `/oauth/decide`, which Brainstorm-UI calls with the session JWT (`verify_token`);
  - `/oauth/token`, with PKCE.
- Access tokens last an hour, with `aud` = `https://mcp.brainstorm.world` and a `typ` that session tokens don't carry. Refresh tokens rotate, and only their hash is stored.
- One table of grants: an Alembic migration. Bumping `session_version` (`sessions/revoke`) also ends MCP grants.
- The MCP checks tokens in the same process, so no keys travel between services.

**The consent page: `/connect` in Brainstorm-UI.**
- It shows the app's name, what it gets, and Allow or Deny.
- Someone already logged in to brainstorm.world clicks once. Anyone else goes through Brainstorm's usual login, with every signer it supports.
- Later, "Connected apps" in settings lists grants and revokes them.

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
- ORE-05 `/search/pubkeys`: profile search is the Events MCP's.

**Limits.** The Redis limiter already there, per pubkey.

## Order of work

1. **ADRs.**
   - vespa-relay: an MCP in the relay, behind a flag, on its own instance.
   - brainstorm_server: an OAuth authorization server and an MCP router. This trips the Light profile's triggers for an auth default, a migration and a cross-repo contract.
2. **Events MCP.**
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
   - ingress paths on `mcp.brainstorm.world`: `/events*` to the relay instance, everything else to brainstorm_server.

   A merge to brainstorm_server's `main` reaches production only when its pod restarts, so plan that restart.
8. **Try it** with Claude, ChatGPT and a phone, under a load test. Then announce it.

Steps 2–3 and 4–6 don't depend on each other, so they can run in parallel.

## Open questions

1. **Which grammar is the reference.** The relay's `web/shared/query.js` or Brainstorm-UI's. Agree on one before writing the Kotlin compiler.
2. **The relay's owners.** Do they want this in their codebase, and another instance to run?
3. **An instance that accepts no publishes.** Can the relay run read-only today, or is that a new setting?
4. **Vespa at depth.**
   - Does a page come back from Vespa as one response or stream? (Confirm in vespa-eventstore.)
   - Does `maxHits` allow 20,000?
   - Can a search sorted by trust rank go 20,000 deep under `maxOffset`, or does it have to return the top ranks first and the rest by time?
5. **Export links in chat apps.** Can Claude.ai's and ChatGPT's code sandboxes fetch from `mcp.brainstorm.world`? If not, the person downloads the file and the model works from the summary.
6. **The Python MCP layer.** The official `mcp` SDK, which is a new dependency, or a small hand-written JSON-RPC handler like NosFabrica/brainstorm-connector's `server/mcp.ts`?
7. **The team tool.** A6.13 (NosFabrica/brainstorm-connector, `docs/loom/A6.13.md`) retires the team `brainstorm_search` when E5.2 ships. Do these MCPs count as that, or is E5 still separate?
8. **Brainstorm-UI access.** That repo isn't in this session, so the `/connect` design is from its outside. Its owners should check how it reads the session.

## Found along the way

`app/core/search_relay.py` in brainstorm_server holds its NIP-FE reads to 2 at a time, citing a per-client cap of 2 (`HTTP_RELAY_PER_CLIENT`). vespa-relay's `docs/configuration.md` says that cap was removed, and `HTTP_RELAY_TOTAL` is now the only limit. The comment is out of date. Whether 2 is still the right local limit is a separate call.
