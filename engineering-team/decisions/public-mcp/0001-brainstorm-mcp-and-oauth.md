# ADR 0001: The Brainstorm MCP — an OAuth 2.1 authorization server and a hand-written MCP router in brainstorm_server

**Status:** Proposed. Gate A held on 2026-12-03 (operator: "Let's develop it all the way. Let's make sure this is a
first class feature"). For David to accept, and for the Gate B reviewer to ratify with this ADR's classification.
**Date:** 2026-12-03
**Story:** [`stories/public-mcp/1-brainstorm-mcp.md`](../../stories/public-mcp/1-brainstorm-mcp.md)
**Epic:** [`epics/public-mcp.md`](../../epics/public-mcp.md)
**Contract:** the cross-repo contract of 2026-12-03 (Brainstorm MCP + OAuth section), restated in the epic, and its
addendum of the same day (round 2: native-app callbacks, Connected apps, token robustness), which wins where they
differ. Brainstorm-UI's `/connect` page and Settings, and brainstorm-k8s' `mcp` host, were built in parallel against it.
**Round 2** (D7 revised, D13–D15 new) changed no earlier decision's direction; it closed the gaps the first round listed
under Debt.
**Round 3** (the security review and the gate judges, same day; the contract's Addendum 2): D4's rejection reason and the
repo fact under it corrected; D7 (app-scheme policy, opaque callbacks shown whole, no redirect to a web callback on an
authorize fault), D8 (no compression, IPv6 forms of IPv4), D10 and D15 (refreshes serialised per grant, a retry mints a
sibling) revised; D16–D18 new; the blast radius names the admin route that now also ends grants.
**Round 4** (a correctness/performance audit, same day; eight findings S1–S8, five plausible P1–P5, two minor): D5,
D8, D9, D10, D15, D17 and D18 revised, D20 new, one migration (`d2c4f6a8b1e3`). No wire shape changes except that
every datetime in a tool's answer is now ISO-8601 UTC with `Z` (D9) and an over-the-limit notification gets a bare 429
(D10).
**Round 5** (2026-12-04, the orchestrator's task): D21 new. `POST /mcp` also speaks MCP 2026-07-28 (stateless: no
`initialize`, `server/discover`, per-request `_meta`, `Mcp-Method`/`Mcp-Name`) beside the 2025 versions, and every tool
declares an `outputSchema` and answers `structuredContent` from 2025-06-18. 2025 clients are *not* all served as
before: what each version receives now is D21's "What a 2025 client now receives". Triggers (all already listed): a
wire format (new methods, error codes and result fields; an unknown version header's error code; `outputSchema` and
`structuredContent` for 2025-06-18 and later) and a dev-only dependency (`jsonschema` in `pyproject.toml`'s dev group
and `poetry.lock`; the SDK check's `@modelcontextprotocol/client`). No rename: the server's name and title, the tools,
the settings and the words "Events MCP" are as they were (the rename came after, in round 6: D22).
**Round 6** (2026-12-04): D22 (the Events MCP renamed the Relay MCP; `MCP_RELAY_URL`) and D23 (`server.json`, a
richer `serverInfo`, the server card at `GET /mcp/server-card`) new. Triggers (all already listed): request routing
(a new public, unauthenticated route, `GET`/`OPTIONS /mcp/server-card`), response headers (the card's
`application/mcp-server-card+json`, `Cache-Control`, `ETag` and CORS; `ETag` added to the app-wide CORS exposed
headers), a cross-repo contract (`MCP_RELAY_URL`, which brainstorm-k8s sets; the ingress's `/server-card` →
`/mcp/server-card`, gone with D25's move, since when the card is `<endpoint>/server-card` with no rewrite; `server.json` read by the MCP Registry) and a wire format (`serverInfo` from 2025-11-25).
**Round 7** (2026-12-04, the user's ask): D24 new, closing round 5's two debts: the 401 names its `scope`, and the MCP
endpoint validates `Origin` (a new setting, `MCP_ALLOWED_ORIGINS`, shared with brainstorm-k8s). Triggers (all already
listed): an auth default (a browser origin not allowed is refused, token or not), response headers (the challenge's
`scope`; the 403's `X-Reason`) and request routing (a check ordered before the token, the body and the limit). After
the book commit the orchestrator added `55a78d2`: the own origin is `MCP_PUBLIC_URL`'s scheme and host whatever its
path (D24).
**Round 8** (2026-12-04, the user's decision, after #188 merged to `staging`): D25 new. The MCP has no host of its own:
it is `https://brainstorm.world/mcp` (staging `https://brainstorm-staging.nosfabrica.com/mcp`), the site's host,
whose ingress routes `/mcp`, `/oauth/` and `/.well-known/oauth-` here. `MCP_PUBLIC_URL` (issuer, audience) becomes
the site's origin; the endpoint is always `<MCP_PUBLIC_URL>/mcp`. D1's, D12's and D23's host text below is the
record of the plan before; D25 says what replaced it. Triggers (all already listed): request routing (the site's
ingress, brainstorm-k8s'), a cross-repo contract (the issuer, the resource and the endpoint URL Brainstorm-UI and
vespa-relay name) and an auth default (the issuer changes, so every token minted for the old host would be refused:
none was, the old host never served).

**Round 9** (2026-12-04, the user's decision): D26 new. Access tokens are HS512 under a dedicated secret instead of
ES256 under a P-256 key (D4, D15 revised; their earlier text stays as the record, pointing here). Triggers (all
already listed): an auth default (the token algorithm and key), a cross-repo contract (the `MCP_SIGNING_KEY` format
brainstorm-k8s' seal script generates) and a wire format (the token's header).
## Context

Brainstorm's people-and-trust functions become an MCP that anyone's AI agent can use, signed in as any nostr key
(the epic's "Brainstorm MCP"). Its sibling, the Relay MCP (called the Events MCP until D22), lives in vespa-relay and needs no sign-in. This server has
to become an OAuth 2.1 authorization server for its own MCP, because MCP clients (Claude, ChatGPT, Cursor, VS Code)
sign in only by the MCP authorization spec: protected-resource metadata (RFC 9728), authorization-server metadata
(RFC 8414), the authorization code grant with PKCE, and either a client ID metadata document (CIMD) or dynamic
registration (RFC 7591).

Under the Light profile (`../../workflows/light-profile.md` § Gate A) this trips seven irreversibility triggers, so it
owes this ADR and runs the Standard phases:
- an **auth/trust default**: a new kind of bearer token, a second signing key, and who may act as whom;
- a **schema and migration**: tables `mcp_client` and `mcp_grant` (revision `e4b7c2a9d1f6`);
- a **cross-repo contract**: endpoint paths, payloads, settings and token claims shared with Brainstorm-UI and
  brainstorm-k8s;
- **response headers**: CORS now exposes `WWW-Authenticate` and `Mcp-Protocol-Version` (round 6: and `ETag`); the
  MCP answers `Mcp-Protocol-Version`; round 6: the server card's content type, `Cache-Control`, `ETag` and CORS
  headers; round 7: the 401 challenge's `scope`, the Origin refusal's `X-Reason`;
- **request routing**: root-mounted `/mcp`, `/oauth/*`, `/.well-known/oauth-*`; round 6: the public
  `GET`/`OPTIONS /mcp/server-card`; round 7: the Origin check, before the token, the body and the limit;
- a **wire format**: the access token's claims and the MCP tools' names and inputs; round 5: the 2026-07-28 methods,
  codes and result fields, and `outputSchema`/`structuredContent` from 2025-06-18; round 6: `serverInfo`'s
  description, website and icons from 2025-11-25, `server.json`, the card;
- a **new dependency**, dev-only: `scripts/mcp_sdk_check/` installs `@modelcontextprotocol/sdk` and `nostr-tools`
  (round 5: and `@modelcontextprotocol/client`) from npm (pinned in its `package.json` and `package-lock.json`) to
  sign in with the official MCP SDKs; round 5: `jsonschema` in `pyproject.toml`'s dev group and `poetry.lock`, for
  the output-schema test. Neither is in the server's image (`.dockerignore`; the Dockerfile installs
  `--without dev`); the server itself takes no new runtime dependency (D9).
- rounds 5–7 add to the **cross-repo contract**: `MCP_RELAY_URL` and `MCP_ALLOWED_ORIGINS` (brainstorm-k8s'
  `server.env`), the ingress routes on the primary ui host (`/mcp`, `/oauth/`, `/.well-known/oauth-*`; D25, which
  puts the card at `<endpoint>/server-card`, `/mcp/server-card`, with no route of its own), `server.json` for the
  MCP Registry, and the values Brainstorm-UI repeats from this server (its `/developers/mcp`, `pages/DeveloperMcpPage.tsx`, pinned by
  `DeveloperMcpPage.test.tsx`; its `/llms.txt` and `/.well-known/ai-catalog.json`, written by `docker-entrypoint.sh`,
  pinned by `client/src/test/dockerEntrypoint.test.ts`): the 11 tool names with a one-line summary each and their
  limits (`brainstorm_trust` up to 200 pubkeys; `my_preset` the one tool that writes); the supported protocol versions
  (`PROTOCOL_VERSIONS`) and "stateless"; the registry name `world.brainstorm/brainstorm`; the server card's URL
  (`<MCP URL>/server-card`) and media type (`application/mcp-server-card+json`); the sign-in (OAuth 2.1, client ID
  metadata documents, PKCE, the consent page, Connected apps); and that a signed-in agent is told its own Relay MCP
  address and the House's (D19). The other way, `server.json`'s `websiteUrl` (`https://brainstorm.world/developers/mcp`)
  and `icons` (`favicon-192.png`, `favicon.svg`) are Brainstorm-UI's route (`client/src/App.tsx`) and assets
  (`client/public/`), served in `serverInfo` from 2025-11-25 and on the card.
  Each is a value in more than one repo (Gate A's trigger, covered by this ADR).

### Repo facts this builds on

- Session tokens are HS256 JWTs signed with `AUTH_SECRET_KEY` (`utils/auth/auth_util.py`). `decrypt_jwt_token` pins
  the algorithm and passes no `audience`, so PyJWT (2.15.1) refuses any token that *carries* an `aud` claim
  (`InvalidAudienceError`, its default `verify_aud`); a token without `aud` is checked for neither audience nor
  issuer. Sessions carry neither. `verify_token` adds a `session_version` check (Redis-cached 60 s;
  `POST /user/sessions/revoke` bumps it).
- Every graph read takes an observer and that observer's preset cutoffs (`resolve_verified_cutoffs`); ORE's
  `ensure_pov_available` is the "scores exist for this pov" gate.
- `get_db` commits after the handler returns; a few subsystems commit explicitly where a 200 must mean "saved"
  (`services/CLAUDE.md` § Transactions).
- Rate limits are Redis fixed windows (`utils/rate_limiting`), per IP for anonymous paths and per pubkey for
  authenticated ones.

## Decisions

### D1 — This server is the authorization server, in-process, issuer = `MCP_PUBLIC_URL`

**Options considered:**
- **A (chosen): an authorization server inside brainstorm_server.** Issuer and resource are both `MCP_PUBLIC_URL`
  (`https://mcp.brainstorm.world` as planned; since D25 the site's origin, `https://brainstorm.world`). Tokens are minted and checked in one process, so no key travels between services.
- **B: a separate auth service** (the team connector's shape). Rejected: another deployment and a key or an
  introspection call between it and this server, to protect one resource.
- **C: a third-party identity provider.** Rejected: identity here is a nostr key, which Brainstorm's own login already
  verifies with every signer it supports; no IdP speaks it.

### D2 — Clients: metadata documents and public registration, any app

**Options considered:**
- **A (chosen): CIMD plus RFC 7591 registration, public clients only, open to any app.** An https `client_id` is
  fetched as a metadata document (D8); its `client_id` must equal the URL. Any other `client_id` must be a registration
  (`bmc_…`) in `mcp_client`. Registration never issues a secret: a client asking for `client_secret_basic` gets
  `none` (RFC 7591 § 3.2.1 lets the server choose), so PKCE carries the whole proof. A registration no grant uses is
  forgotten after a day.
- **B: an allowlist of known apps and callbacks** (the team connector's). Rejected for a public product: every new
  agent would wait on a deploy. The consent page shows the callback's host from the server's record (never the app's
  own claim alone), which is what a person checks.

### D3 — Consent at Brainstorm-UI's `/connect`, with the session JWT

`/oauth/authorize` keeps the checked request in Redis and sends the browser to `<FRONTEND_URL>/connect?request=<id>`.
The page reads `GET /oauth/requests/{id}` and posts `POST /oauth/decide` with the person's session token
(`verify_token`).

**Options considered:**
- **A (chosen): the UI's page, the UI's login.** Every signer Brainstorm-UI supports (extension, bunker, Amber,
  passkey vault) works without being rebuilt here, and someone already signed in clicks once.
- **B: a server-rendered page signing a NIP-98 decision** (the team connector's). Rejected: it supports only signers a
  bare page can reach, duplicating the UI's login badly.

### D4 — Tokens: ES256 `at+jwt` access tokens, opaque rotating refresh tokens

*Round 9: the access token is HS512 under a dedicated secret (D26); what follows is the record of round 1's ES256
design. The separation argument below holds the same way: a key of its own, an algorithm of its own, the `typ`.*

- **Access token:** a JWT per RFC 9068: header `typ: at+jwt`, `kid` (RFC 7638 thumbprint); claims `iss` = `aud` =
  `MCP_PUBLIC_URL`, `sub` = hex pubkey, `client_id`, `grant_id`, `session_version`, `scope: brainstorm`, `iat`, `exp`
  (`MCP_ACCESS_TOKEN_MINUTES`, 60), `jti`. Signed with ES256 by `MCP_SIGNING_KEY`, a P-256 key of its own.
- **Refresh token:** `bsr_` + 32 random bytes; only its sha256 is stored (`mcp_grant.refresh_hash`). Each refresh
  rotates it; the replaced hash is kept (`prev_refresh_hash`) and presenting it again ends the grant
  (`refresh_reuse`), RFC 9700 § 4.14, unless it comes within the reuse grace (D15). It lapses after
  `MCP_REFRESH_TOKEN_DAYS` (30) unused, sliding.
- **The two kinds can't be confused:** `decrypt_jwt_token` refuses any `at+jwt` before looking at its signature, and
  pins HS256 anyway; `decode_access_token` pins ES256, demands the `typ`, `iss` and `aud`.

**Options considered:**
- **A (chosen): as above.**
- **B: HS256 access tokens under `AUTH_SECRET_KEY`.** Rejected. Today an `aud`-bearing access token would be refused
  by the session verifier, but only by PyJWT's default of refusing `aud` when no audience is passed, plus our `typ`
  check: drop either (a refactor that passes an audience, a library change, a token minted without `aud`) and a token
  with the same key and algorithm verifies as a session; the other way round, the MCP verifier would have to refuse
  sessions by their claims alone. And every holder of `AUTH_SECRET_KEY` could mint MCP tokens. A separate ES256 key
  makes the separation hold by construction, whatever either verifier checks, and lets the MCP key rotate on its own
  (D15). `test_an_hs256_at_jwt_without_aud_is_never_a_session` pins the `typ` refusal for the one case the audience
  default doesn't cover (it fails with the refusal removed).
- **C: opaque access tokens stored hashed** (the team connector's). Rejected: a token row written per hour per grant
  and a lookup by hash per call, where the JWT needs only the grant's primary key (D5).

### D5 — Grants are checked on every call; signing out everywhere ends them

`POST /mcp` decodes the JWT (signature, audience, expiry, `kid`: no store asked), applies the per-person limit to its
subject (D10), and only then reads the grant: one statement, the grant by primary key joined to the person's
`brainstorm_nsec` row (`select_mcp_grant_with_account_on_db`: the session version, `last_time_calculated_graperank`
and `graperank_preset`, none of the key columns). The grant must be live, the same person's and the same client's, and
no older than the session version, which is read from PostgreSQL in that statement, never from the 60 s Redis cache
`verify_token` uses, so a sign-out-everywhere counts at the next call even when a racing write left the cache behind. A
grant made before a bump is ended on the spot (`sessions_revoked`). `revoke_sessions` also ends every grant of the
person in its own transaction, before it commits, with or without an account row. So revocation (`/oauth/revoke`, a
reused code or refresh token, sign-out-everywhere) takes effect on the next call, not at the token's expiry.
`last_used_at` is written at most every 5 minutes.

Round 4 (the audit, S1 and S5). `verify_mcp_grant` commits on its success path, written or not, so the connection is
back in the pool before the tool runs: before, a call that didn't touch `last_used_at` held a connection *idle in
transaction* through the rate limit and a tool of up to 40 s, and with `pool_timeout` 240 s and the check outside the
tool's deadline a saturated pool could hang a call for four minutes. The account fields ride on `McpCaller.account`,
so a graph tool reads neither the scores' availability nor the preset again; the three built-in preset rows are
cached in-process 60 s (`cached_builtin_preset_params`; an admin's change drops the cache at once on its replica, the
others within the minute); a graph tool ends its transaction once the cutoffs are read (`_cutoffs`), before any Neo4j
call. Measured over HTTP on a real pool: `brainstorm_profile` went from 6 PostgreSQL statements (grant; scores;
preset; preset row; the compromised-key check's two), a Redis GET of the session version and one connection held
while Neo4j ran, to 3 statements (the grant read, and the compromised-key check's two on its own session), no Redis
for the check, and none held; `brainstorm_path` from 1 statement + 1 Redis GET to 1 statement, none held.

**Options considered (round 4):**
- **A (chosen): one joined read, after the limit, committed before the tool.**
- **B: keep the session version's Redis cache and cache the grant too.** Rejected: revocation must stay immediate
  (the grant row is read every call), and the cache was the 60 s window this backstop exists to close; one indexed
  join costs the same round trip as the GET it replaces.

### D6 — Codes and pending requests live in Redis, spent with GETDEL; the grant is made at the exchange

- A pending request is `oauth:req:<sha256(id)>` (10 min); the code `oauth:code:<sha256(code)>` (5 min). Ids and codes
  are 32 random bytes; Redis holds only their hashes. `decide` spends the request and the token endpoint spends the
  code, both with GETDEL, so each works once even under a race.
- The code is bound to the person, client, callback, PKCE challenge, resource and the person's session version at
  approval. A wrong verifier, client, callback or resource spends it all the same.
- The grant row is created when the code is exchanged, so an abandoned approval leaves nothing. A spent code is
  remembered 10 min (`oauth:code_used:<hash>` → grant id) so that a second use ends the grant it made (RFC 6749
  § 4.1.2). (The contract's wording, "approve creates/updates the grant", is met in effect: the approval's code makes
  a new grant per connection. A grant is never updated in place, because two connections of one app — two devices —
  would share a refresh chain and end each other by reuse detection.)

### D7 — Redirect URIs: three kinds, each exact, never redirected to unverified

(Revised in round 2; the first round took only https and loopback http.) A callback is one of
(`services/mcp_redirect_uris.py`):

- **web**: `https://host/…`;
- **loopback**: `http://localhost|127.0.0.1|[::1][:port]/…`;
- **app**: a private-use scheme (D13), `<scheme>:…`, the scheme matching `^[a-z][a-z0-9+.-]{1,63}$`, not blocked, and
  either reverse-DNS (it has a `.`, RFC 8252 § 7.1) or named in `MCP_APP_SCHEMES` (default
  `cursor,vscode,vscode-insiders,windsurf,zed`), the contract's Addendum 2. Blocked, by exact name: the first
  addendum's list (`http`, `https`, `javascript`, `data`, `file`, `vbscript`, `about`, `blob`, `filesystem`, `ftp`,
  `ws`, `wss`, `mailto`, `tel`, `sms`, `intent`, `content`, `view-source`, `chrome`, `chrome-extension`,
  `moz-extension`, `ms-browser-extension`) and Addendum 2's OS handlers (`search`, `search-ms`, `shell`, `jar`, `res`,
  `facetime`, `facetime-audio`, `skype`, `steam`, `smb`, `nfs`, `afp`, `ldap`, `telnet`, `ssh`, `callto`, `sip`,
  `sips`, `vnc`, `rdp`, `webcal`, `irc`, `magnet`, `market`, `itunes`); by prefix: the families `ms-`, `itms` and
  `x-apple` (as Brainstorm-UI reads them, so the page never refuses a scheme accepted here), and, from the security
  review, schemes that open a browser on a URL of their own (`microsoft-edge`, `x-safari-`, `googlechrome`,
  `firefox`, `opera`, `brave`, `edge`: `microsoft-edge:https://evil/` was accepted before). The blocklist wins over
  the allow-list. (Round 2 had only the first list and took any other scheme.)

Every kind: ASCII only; no whitespace, control character or backslash anywhere; no fragment (not even an empty `#`);
no userinfo; at most 2048 characters. A spelling that would only match after normalising (an uppercase scheme, `HTTPS:`)
is refused rather than lowercased, so the string stored is the string shown and the string the code is sent to. A
callback is compared to the client's list as a string, exactly, except that a loopback one matches on any port
(RFC 8252 § 7.3: a native app picks its port when it listens; Claude Code's metadata document lists port-less loopback
callbacks). An app callback never matches loosely: not on another port, path, case or query. Until the client and its
callback both stand, `/oauth/authorize` answers with an HTML page (CSP `default-src 'none'`, `frame-ancestors 'none'`)
and never a redirect. After that, a fault (no `response_type`, no PKCE, another resource) goes back to a loopback or
app callback with `error=`, but is a page for a **web** callback: anyone may register `https://evil/x` anonymously,
and a link to `/oauth/authorize` would otherwise make the MCP's domain redirect there (an open redirector, RFC 9700
§ 4.11.2; the security review). A Deny at `/oauth/decide` still goes back to a web callback: it is a signed-in
person's click on Brainstorm's own page, not a stranger's link, and the client needs the answer (contract
Addendum 2).

Parameters are appended to the callback exactly as registered (`?`, or `&` when it has a query): the first round
re-encoded the callback's own query (`%20` became `+`), so a `redirect_to` no longer started with the registered
callback byte for byte, which is what the consent page checks before following it.

`GET /oauth/requests/{id}` names the callback (`redirect_uri`), its kind (`redirect_kind`) and `redirect_host`: the host
(with a non-default port; `[::1]` bracketed) for web and loopback; for an app with an authority (`scheme://…`)
`<scheme>://<authority>`, and for an opaque one (no `//`) the whole callback without its query (round 2 showed
`<scheme>:`, so `microsoft-edge:https://evil/` would have shown as `microsoft-edge:`). Either way the callback equals
`redirect_host` or continues it with `/` or `?`, which is what Brainstorm-UI checks.

### D8 — Metadata documents are fetched without an SSRF hole

`services/mcp_client_metadata.py`: https on 443 only, a DNS name (no IP literal, userinfo, fragment or dot segments),
resolved by the server and refused unless every address is `is_global` (IPv4-mapped addresses unwrapped), then
connected to that checked address with the name as TLS SNI and Host, so DNS rebinding can't swap the target. No
redirects, no proxy (`trust_env=False`), 5 s for everything including the lookup, 64 KB, JSON object only. Cached in
Redis an hour (`oauth:cimd:<sha256(url)>`); failures aren't cached.

Round 3 (the security review): the request says `Accept-Encoding: identity`, an answer with any other
`Content-Encoding` is refused unread, and the 64 KB are counted in raw bytes (`aiter_raw`): before, httpx asked for
gzip and decoded before the cap, so one 64 KB chunk could inflate to ~150 MB, from an unauthenticated
`/oauth/authorize`. IPv6 forms that carry an IPv4 address are unwrapped or refused: NAT64 (`64:ff9b::/96`, RFC 6052)
is checked as its IPv4 address (`64:ff9b::a00:1` was `is_global`, and is 10.0.0.1); IPv4-compatible (`::/96`), 6to4
(`2002::/16`), Teredo and local-use NAT64 (`64:ff9b:1::/48`) are refused.

Round 4 (the audit, S6 and P5). Every address is still checked before any is dialled (one private answer refuses the
name), but a fetch no longer gives up when the first refuses the connection: each checked address is tried in turn
while one refuses or doesn't connect within 2 s (`CONNECT_TIMEOUT_SECONDS`, so a second fits in the 5 s); any other
failure (a status, a read error, the cap) is final. One module-level TLS context serves every fetch (building one
loaded the CA bundle, ~15 ms with the event loop blocked, per cache miss); the client is still one per fetch, because
its connection pool is keyed by the address it dials, and a shared one could hand one name's connection, made with
its SNI, to another name on the same address.

### D9 — The MCP layer is hand-written JSON-RPC; tools wrap existing services

**Options considered:**
- **A (chosen): a small JSON-RPC handler** (`routers/mcp/protocol.py`): Streamable HTTP, stateless, JSON answers, one
  message per POST, protocol versions `2025-11-25`, `2025-06-18`, `2025-03-26` (echo the client's, else newest; round 5
  adds `2026-07-28` beside them, D21), batches
  refused, notifications 202, GET/DELETE 405. A tool's failure is `isError: true` with a sentence; JSON-RPC errors are
  for protocol faults only. Arguments are checked against the tool's own schema (`additionalProperties: false`), and an
  unknown name is refused with the accepted list.
- **B: the official `mcp` SDK.** Rejected: a new dependency (itself a Light trigger) with sessions and SSE we don't
  use, for four methods. The epic's open question 6 is settled this way.

The eleven v1 tools (`brainstorm_trust`, `_profile`, `_connections`, `_path`, `_alerts`, `_merchants`, `my_graperank`,
`my_preset`, `my_subscription`, `my_support`, `my_assistant`) call the services the HTTP routes call, with the signed-in
person as observer and their preset's cutoffs. Graph tools first check the person's scores exist (the ORE gate's
logic, with a message that says how to get them). `my_preset` is the one writer: it sets a built-in preset only, and
commits before it answers. Never tools: session revocation, the passkey vault, login, admin, billing writes, webhooks,
profile search, starting runs, anything that signs or publishes. A 500's detail never reaches the agent.

Round 4 (the audit, S3, S8, P2). An optional argument sent as empty or blank text counts as not given, as null does
(agents fill every field they see: `cursor: ""` was page one without its total, `pubkey: ""` a refusal instead of the
signed-in person, `topic: "  "` "requires a topic"); a required one is kept for its own refusal. An integer a
PostgreSQL column holds carries that column's `maximum` (`my_support`'s `ticket`, 2147483647: past it asyncpg failed
the query and the agent was told to try again in a minute). Every datetime in an answer is ISO-8601 UTC with `Z`, to
the second, as Connected apps' (`iso_utc_z`): before, raw ones came out as Python's `str` (`2026-12-03 10:00:00.123`,
and `+00:00` from production's timestamptz columns) and model fields as pydantic's naive ISO without `Z`. A field
with its own serializer keeps it: a billing date Flash named as a day stays that day (`YYYY-MM-DD`), as Brainstorm-UI
gets it.

### D10 — Rate limits

- `/oauth/*`: per IP, one bucket per endpoint, `OAUTH_RATE_LIMIT_PER_MINUTE` (default **300**). Generous on purpose:
  hosted apps (Claude.ai, ChatGPT) call `/oauth/token` and `/oauth/register` for all their users from a few shared
  egress addresses, so a tight per-IP limit throttles every user of an app together once refreshes accumulate. The
  ingress in front adds 10 r/s, burst 50, per IP (brainstorm-k8s).
- Refreshes: additionally **per grant**, 10 a minute (`validate_mcp_refresh_allowed`), so one client in a loop can't
  spend its app's shared per-IP budget. (Decided with the orchestrator on 2026-12-03 after the k8s side was rendered;
  the first draft had 30/min per IP and nothing per grant.)
- `/mcp`: per person (pubkey), every app and grant together, `MCP_RATE_LIMIT_PER_MINUTE` (60). Over it, a `tools/call`
  gets a tool error saying how long to wait; other methods a 429 with `Retry-After`. Round 4: the limit is applied to
  the verified JWT's subject *before* the grant is read (D5), so a client in a loop costs a Redis INCR, not a
  PostgreSQL round trip; it now counts every message, notifications included (one per session in practice), and a
  notification over it gets a bare 429. A revoked but unexpired token still spends its person's budget until it
  expires (at most `MCP_ACCESS_TOKEN_MINUTES`), as a live stolen one always could. With Redis out of reach the limit
  fails open (D17).
- Round 3: `/oauth/register` is limited per IP **per hour** instead (`OAUTH_REGISTER_RATE_LIMIT_PER_HOUR`, 600), and
  metadata-document fetches per IP per minute (`OAUTH_CLIENT_DOCUMENT_FETCHES_PER_MINUTE`, 30); D18 says why. The
  hourly figure is 600, not the review round's 10: an app that registers (DCR) for all its users from shared egress
  (ChatGPT, probably; Claude.ai when it doesn't use a metadata document) would otherwise be held to 10 new
  connections an hour per address, which is an outage for every one of its users. Storage stays bounded by the
  global `MCP_MAX_UNUSED_CLIENTS` cap (50,000) and the 24-hour sweep of unused registrations, not by this limit. Metadata-document clients (Claude.ai, VS Code) are
  unaffected after the first fetch (cached an hour, and a cache hit isn't counted). Raise the setting in the chart if
  an app's users are refused.

### D11 — Mounting, headers and settings

- `include_mcp_routers` mounts everything only when `MCP_ENABLED` (default off), as `include_billing_routers` does for
  Flash: on a deployment without it the paths don't exist.
- CORS `expose_headers` gains `WWW-Authenticate` and `Mcp-Protocol-Version`, so a browser-based MCP client can read the
  sign-in challenge and the negotiated version. Allowed origins stay `*` without credentials, as before.
- Settings (all defaulted, so the fast suite imports): `MCP_ENABLED`, `MCP_PUBLIC_URL`, `MCP_SIGNING_KEY` (secret,
  `repr=False`; a validator demands a P-256 PEM (round 9: an `hs512:` secret, D26) and an https or loopback origin only when enabled), `MCP_EVENTS_URL` (since D22 `MCP_RELAY_URL`),
  `MCP_ACCESS_TOKEN_MINUTES`, `MCP_REFRESH_TOKEN_DAYS`, `MCP_RATE_LIMIT_PER_MINUTE`, `OAUTH_RATE_LIMIT_PER_MINUTE`;
  round 2: `MCP_SIGNING_KEY_PREVIOUS` (secret, `repr=False`, verify only) and `MCP_REFRESH_REUSE_GRACE_SECONDS` (D15).

### D12 — Two resource identifiers, one audience

The ingress maps `/` and `/mcp` on the mcp host to `POST /mcp`, so a person may add either URL. (Round 8, D25: there
is no mcp host; the endpoint is `<MCP_PUBLIC_URL>/mcp` only, and the 401 points at the `/mcp` document. Both
identifiers are still taken, so a client that asks for the bare origin still signs in.) RFC 9728 § 3.3 says the
metadata's `resource` must be the identifier the well-known URL was built from, so
`/.well-known/oauth-protected-resource` answers `MCP_PUBLIC_URL` and `/.well-known/oauth-protected-resource/mcp`
answers `MCP_PUBLIC_URL/mcp`. `/oauth/authorize` and `/oauth/token` take either (trailing slash tolerated) or none;
every token's `aud` is `MCP_PUBLIC_URL`. **This deviates from the contract**, which gave both documents
`resource: MCP_PUBLIC_URL`; returning that from the `/mcp` path would make a strict client refuse it. Nothing in the
other repos reads the value.

### D13 — Native apps may connect with a private-use scheme (RFC 8252 § 7.1)

**Why allowed.** Desktop MCP clients — Cursor (`cursor://anysphere.cursor-retrieval/oauth/callback`), VS Code
(`vscode://…`), mobile apps (`com.example.app:/oauth2redirect`) — receive the code at a scheme the operating system
hands to them. Refusing those (the first round) left them unable to connect at all; RFC 8252 § 7.1 and the MCP
authorization spec both expect an authorization server to accept them, with PKCE.

**The residual risk: scheme hijacking on the device.** Nothing stops a second app on the same device from registering
the same scheme. If it does, the OS may hand it the redirect, and with it the authorization code. The server cannot
tell the two apps apart: the registration is public and anyone may register any scheme (D2).

**Why PKCE contains it.** A code alone is worthless at `/oauth/token`: the exchange needs the `code_verifier` whose S256
hash the authorization request carried, and that verifier never leaves the app that started the flow (it isn't in
any URL; an app that only intercepts the redirect never sees it). PKCE is mandatory for every client and every
callback kind (`code_challenge_method=S256` only; a request without it is refused back to the callback, a code
without the matching verifier is refused and spent). So a hijacking app gets a code it can't redeem, and the code is
spent by its failed try. What PKCE doesn't cover is an attacker that *starts* the flow itself under the legitimate
app's name and scheme (it holds its own verifier): that is consent phishing, the same as for any public client, and
is met at the consent page, which for an `app` callback shows the scheme and warns: "This hands access to an app on
this device that registered `<scheme>:`. Only allow it if you just started connecting from that app." (Brainstorm-UI.)
The exposure is also bounded by what a grant can do: read-only tools plus `my_preset`, never publishing or signing
(D9), revocable from Connected apps (D14).

**Options considered:**
- **A (chosen): accept private-use schemes, exact match, a blocklist of schemes a browser or the OS handles itself,
  PKCE mandatory, a warning at consent.**
- **B: loopback only for native apps.** Rejected: RFC 8252 recommends loopback for desktop apps, but Cursor and VS
  Code ship scheme callbacks and won't change for one server; mobile apps can't listen on loopback at all.
- **C: claimed https callbacks only (universal links / app links).** Rejected for the same reason: we don't choose the
  clients' callbacks.

### D14 — Connected apps: the person lists and ends their own grants

`GET /oauth/grants` and `DELETE /oauth/grants/{id}` (`verify_token`: a session JWT, never an MCP token; limited per IP
as `/oauth/*`) serve Brainstorm-UI's Settings section. The list is the caller's live grants (not ended, refresh token
not lapsed), newest first, as a bare `{"grants": [...]}` with `id`, `client_id`, `client_name`, `client_uri`,
`redirect_kind`, `redirect_host`, `created_at`, `last_used_at`. `DELETE` ends the grant (`revoked_by_user`) and
commits before its 204; another person's grant, an ended one and a malformed id are the same 404, so ids can't be
probed. Because the MCP checks the grant on every call (D5), the grant's access tokens are refused at the next call
and its refresh token at the next refresh.

To say where an app connects, each grant now records the approved `redirect_uri` and the client's `client_uri`
(migration `b3f8d2e6a1c4`, which fills them for grants made before it from the registration, or the metadata
document's URL).

**Options considered:**
- **A (chosen): grant rows as they are, two columns more, read and ended by the person.**
- **B: derive the callback from the client at read time.** Rejected: a metadata-document client isn't stored, and a
  registration may list several callbacks; only the grant knows which one the person approved.

### D15 — Token robustness: a refresh retry grace, and key rotation without a round of 401s

- **Refresh reuse grace** (`MCP_REFRESH_REUSE_GRACE_SECONDS`, default 30, 0 turns it off, at most 300), as revised
  in round 3 after the security review (migration `c7a1e5f3b902`):
  - **Refreshes of one grant run one at a time.** The grant is found by any of its tokens (live, sibling, previous,
    retired; one indexed `OR`, no lock), then locked by id (`SELECT … FOR UPDATE`) and read fresh, and only then is
    the token placed. So a second refresh with the same token waits for the first and sees its rotation.
  - **A retry mints a sibling.** The previous token, from its own client, within the grace of its rotation
    (`refresh_rotated_at`), the first time since that rotation, is a retry of a refresh whose answer was lost: it gets
    a new token (`sibling_refresh_hash`) and the rotation's token stays live too. The first of the two used for the
    next rotation wins; the other is retired (`retired_refresh_hashes`, kept while the grant lives), and presenting a
    retired token ends the grant (`refresh_reuse`). So a client that sent one refresh twice keeps its grant whichever
    answer it kept, and a thief racing the client within the grace still ends the grant when either comes back with
    the token the other's use retired.
  - **One retry per rotation.** The previous token presented again once a sibling exists ends the grant: a lost
    answer is retried once; a second retry is a thief (or a broken client). After the grace, as before.
  - **Bounded.** Past `MAX_RETIRED_REFRESH_TOKENS` (16) retired tokens, a retry ends the grant
    (`refresh_retry_limit`) instead of growing the row. A retry moves neither `refresh_rotated_at` nor the previous
    token, so it doesn't extend the grace.
  - **Retired tokens age out** (round 4, the audit's P3; migration `d2c4f6a8b1e3`). The bound counted retired tokens
    over the grant's whole life, so a healthy client losing one refresh answer a week ended its grant after about four
    months. Each retired token now has its time (`retired_refresh_times`), and a rotation, on the locked grant,
    forgets those retired longer ago than `MCP_REFRESH_TOKEN_DAYS`; only the rest count toward the 16. Such a token
    can refresh nothing: its own expiry came at most a lifetime after it was issued, and it was issued before it was
    retired. Presented, it is unknown and ends nothing, as any token older than the previous one already was. What
    is given up: reuse detection for a stolen token presented over a lifetime after the race that retired it, the
    same window every other old token has. The cycling thief of round 3 still meets the bound: sixteen raced retries
    within one lifetime end the grant, and the clock can't be hurried. Tokens retired before the migration are dated
    at the grant's last rotation, the latest they can have been retired.
  Round 2's grace *replaced* the live token with the retry's and remembered the replaced one in a single
  `superseded_refresh_hash`: a thief presenting the previous token twice overwrote it, so the client's own token came
  back as "unknown" without ending the grant and the thief kept it (finding 1), and two concurrent refreshes with one
  token left the client holding a token that ended the grant if it kept the first answer (finding 3).
- **Key rotation.** *(Round 9, D26: the keys are `hs512:` secrets, `kid` the thumbprint of the `oct` JWK, and PREVIOUS
  may also be the legacy P-256 PEM; the rotation steps are the same.)* Every access token's header names its key (`kid`, the RFC 7638 thumbprint of the public key).
  `MCP_SIGNING_KEY_PREVIOUS` (optional PEM, verify only, checked like the signing key when on) is accepted alongside it.
  A token whose `kid` names neither, or names none, is refused before any signature is checked, and a token signed by
  one key but naming the other fails its signature. To rotate: move the key to PREVIOUS, put a new one in
  `MCP_SIGNING_KEY`, remove PREVIOUS after `MCP_ACCESS_TOKEN_MINUTES`.

**Options considered:**
- **A (chosen): as above.**
- **B: return the same new token to a retry** (cache the answer for the grace). Rejected: the plaintext refresh token
  would have to be kept, against D4's "only hashes are stored".
- **D: a table of every refresh token a grant issued** (a token family, each row spent or live). Rejected for now:
  a row per refresh per grant (hourly, for months) and a second table, where the grant row with one sibling slot and
  a bounded retired list serves the only case that needs more than the previous token (a raced retry). Revisit if
  reuse of tokens older than the previous one must also end a grant.
- **C: a JWKS endpoint and `kid` lookup by clients.** Rejected: only this server verifies its tokens; nobody else needs
  the keys.

### D16 — Secrets in a URL stay out of the logs

`GET /oauth/requests/{id}` carries the consent request's only secret in its path, and the request logger
(`app.api.log_requests`, `path=`) and uvicorn's access log both wrote it (the security review). Both now go through
`app/utils/log_redaction.redact_path`: the id becomes `[redacted]`, and so do the values of `code`, `state`, `request`,
`code_verifier` and token parameters wherever a client put them in a query; uvicorn's `uvicorn.access` logger gets a
filter at import (`install_access_log_redaction`). The URL shape (the contract's) is unchanged.

**Options considered:**
- **A (chosen): redact where the line is written.**
- **B: move the id to a header or body.** Rejected: the shape is the contract's, and the consent page and the ingress
  already use it.

### D17 — PostgreSQL out of reach: 503 with Retry-After at `/oauth/token` and `/mcp`

The token endpoint and `/mcp` answer `503 {"error":"temporarily_unavailable"}` with `Retry-After: 5` when the database
can't be reached (`STORE_UNAVAILABLE`: SQLAlchemy's `OperationalError`, `InterfaceError`, pool `TimeoutError`, and
`OSError`, which asyncpg's connect errors come through as). Nothing was committed, so no token exists; a refresh token
is not spent. Before, they were a 500 (J2 asked for this path to be covered).

Round 4 (the audit, S2 and P4):
- **The session version is read plainly** (`select_session_version_on_db`, a bare `db.execute`) at decide, the
  exchange and refresh. Through `execute_db_statement` a pool timeout or a dropped connection became
  `HTTPException(500, detail=repr(ex))`, which `STORE_UNAVAILABLE` didn't catch: with a cold cache `/oauth/token`
  answered 500 carrying the SQLAlchemy error. It is now the 503.
- **A code isn't spent by a store failure.** An exchange that passed every check (client, callback, resource,
  verifier) and then hit `STORE_UNAVAILABLE` before its commit puts the code back for the rest of its five minutes
  (`SET NX`; the code now carries its `expires_at`), so the client's retry after the 503 works, once. A wrong verifier
  still spends it. If Redis is what failed, the code can't go back, and the exchange starts again from authorize. A
  commit that reached PostgreSQL but whose acknowledgement was lost would let the retry make a second grant; the
  first one's tokens were never delivered, so it lapses unused (D14's list shows it until then).
- **Redis out of reach** is `STORE_UNAVAILABLE` too (`RedisError`): the code's GETDEL, the per-grant refresh limit, and
  `/oauth/token`'s per-IP limit, now checked inside the handler so it is the same 503 in the RFC 6749 shape. These
  **fail closed**: the per-IP limit is the only bound on an unauthenticated caller, an exchange needs Redis anyway, and
  a refresh refused for a few seconds leaves the client its access token, whose check needs no Redis. `/mcp`'s
  per-person limit **fails open** (logged): its caller holds a token this server signed, nothing else in a call needs
  Redis now (D5), and the ingress still limits per IP; failing closed would take the whole MCP down with Redis.
  The other OAuth endpoints (`register`, `authorize`, `decide`, `grants`, `revoke`) still 500 with Redis down, as
  every other route (D17's option B, kept for them: a person at a page, or a one-off call).

**Options considered:**
- **A (chosen): 503 on the two endpoints clients call unattended.**
- **B: a 500, as every other route.** Rejected: an MCP client takes a 500 at `/mcp` or the token endpoint as a broken
  server or a refused sign-in; a 503 with `Retry-After` says to try again, and `/mcp` must not answer 401 (sign in
  again) for a grant it couldn't check.

### D18 — Unauthenticated storage is bounded (the security review)

Before, one address could make per minute 300 `mcp_client` rows (≤ 16 KB, kept a day), 300 cached metadata documents
and 300 pending requests. Now:
- `/oauth/register`: `OAUTH_REGISTER_RATE_LIMIT_PER_HOUR` (600) per IP (D10).
- Metadata-document fetches (cache misses at `/oauth/authorize`): `OAUTH_CLIENT_DOCUMENT_FETCHES_PER_MINUTE` (30) per
  IP; over it, a refusal page with 429 and `Retry-After`.
- Registrations no grant uses: past `MCP_MAX_UNUSED_CLIENTS` (50,000) in all, `/oauth/register` answers 503
  `temporarily_unavailable` with `Retry-After: 3600` until the sweep forgets day-old ones
  (`count_unused_mcp_clients_on_db`). Round 4 (the audit, S7): the count reads only registrations made within a day
  and one sweep interval (`SWEEP_INTERVAL`, 6 h, which the cronjob reads too), on `ix_mcp_client_created_at`
  (migration `d2c4f6a8b1e3`): older unused ones are the sweep's, already gone or about to be. It was an anti-join over
  every registration on each one, 100–150 ms at 50k clients and 200k grants by the audit's measure (46–65 ms on this
  sandbox's PostgreSQL 16); now an index range and the anti-join on those rows (7–15 ms). Should the sweep stop
  running, older unused registrations stop counting toward the cap; its failures are logged each round.
- A client's callbacks: at most 10 and 2,048 characters in all (registration and metadata documents).
- Pending requests (`oauth:req:*`) stay bounded by the per-IP authorize limit and their 10-minute life; not changed.

**Options considered:**
- **A (chosen): per-IP limits plus a global cap, all settings.**
- **B: require a registration to be used within minutes.** Rejected: the sweep already forgets unused ones daily, and
  a shorter window would break a person who takes a while at the consent page.

### D19 — The Events MCP (now the Relay MCP, D22) has no default observer; this server hands out the House view

Decided 2026-12-03 by the operator: the relay was built House-unaware and stays so. The Events MCP drops its
`MCP_DEFAULT_OBSERVER`; every read there names its lens (the `/mcp/<npub>` URL, an `observer:` token, or
`include:spam`), and a search naming none is refused with how to name one. This server already knows the House
(`default_observer_pubkey()`), so `initialize`'s instructions name two Events URLs: the signed-in person's own
(`…/mcp/<their npub>`) and Brainstorm's view (`…/mcp/<House npub>`).

**Options considered.**
- **A. (chosen)** The House URL is handed out here, where the House already lives.
- **B. Keep the relay's default observer.** Rejected: it makes a generic relay carry one operator's key, and every
  anonymous `/mcp` caller would silently read through it.
- **C. Discover the House from the relay's NIP-11 or a well-known.** Rejected: still a House concept on the relay.

**Consequence.** An agent that adds the bare `search.brainstorm.world/mcp` without this server is refused until it
names an npub; Brainstorm's own docs should publish the House URL for that case.

### D20 — A tool's graph reads are stopped by Neo4j itself (round 4)

The audit's P1: the 40 s tool deadline is `asyncio.wait_for`; cancelling the coroutine closes the driver's session,
but the query keeps running in Neo4j until it finishes, so an agent retrying a heavy question stacks queries the server
is no longer waiting for. Only shortest paths had a server-side timeout (5 s). Now `call_tool` runs every tool under
`neo4j_query_timeout(35)` (`app/neo4j_db/query_timeout.py`, a context variable, inherited by the tasks a tool starts),
and `user_repo` passes every `session.run` through `timed()`, which makes the read a `Query` with that transaction
timeout while one is set and returns the query unchanged otherwise. 35 s is under the tool's 40, so Neo4j stops first;
a read it stopped (`TransactionTimedOut…`) is the tool's "took too long". The HTTP routes set no timeout, so their reads
are byte for byte what they were (pinned by `test_the_http_routes_graph_reads_are_unchanged`); shortest paths keep
their own `Query` and 5 s.

**Options considered:**
- **A (chosen): a context variable read where each query is run.** One helper, no signature changes, no effect where
  it isn't set.
- **B: a `timeout` parameter on every repo function the tools reach.** Rejected: about twenty functions and every
  caller, HTTP routes included, changed for one caller's need.
- **C: Neo4j's server-wide `db.transaction.timeout`.** Rejected: it would also stop the GrapeRank writes and the
  admin's cleanups, which legitimately run long, and it lives in another repo's chart.

### D21 — Dual-era: MCP 2026-07-28 beside the 2025 versions, and structured tool output (round 5)

Decided 2026-12-04 on the orchestrator's task. The authority is the 2026-07-28 specification itself, read for this:
[changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog),
[basic](https://modelcontextprotocol.io/specification/2026-07-28/basic/index.md),
[versioning](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning.md),
[Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md),
[server/discover](https://modelcontextprotocol.io/specification/2026-07-28/server/discover.md),
[tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools.md),
[caching](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching.md),
[authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/index.md) and its
[client registration](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration.md)
page, and the [schema](https://github.com/modelcontextprotocol/modelcontextprotocol/tree/main/schema/2026-07-28)
(`schema.ts`), with the 2025-03-26 and 2025-06-18 schemas for the structured-output question.

**What 2026-07-28 asks of this server, each checked in the spec:**
- No `initialize` handshake and no sessions. Every request carries `_meta`
  `io.modelcontextprotocol/protocolVersion` and `io.modelcontextprotocol/clientCapabilities` (required: missing is
  `-32602`, HTTP 400) and SHOULD carry `clientInfo`; every result MUST carry `resultType` and SHOULD carry `_meta`
  `io.modelcontextprotocol/serverInfo` (basic § `_meta`, § ResultType).
- `server/discover` MUST be implemented: `supportedVersions`, `capabilities`, `instructions`, `ttlMs`, `cacheScope`.
  The `instructions` that `initialize` used to carry live here now (`DiscoverResult.instructions`), so this is where
  the person's and the House's Relay MCP URLs reach a 2026-07-28 client (D19, D22).
- `ping` is removed (and `initialize` doesn't exist for a modern request); a method the server doesn't have is HTTP
  **404** with `-32601` (Streamable HTTP § Protocol Version Header), so a client can tell it from a legacy server's 404.
- POSTs carry `MCP-Protocol-Version` (matching the `_meta` version), `Mcp-Method` and, for `tools/call`, `Mcp-Name`
  (base64 sentinel `=?base64?…?=` decoded before comparing); missing, mismatched or malformed is `HeaderMismatch`
  `-32020`, HTTP 400 (§ Server Validation). We declare no `x-mcp-header`, so no `Mcp-Param-*` header is ours.
- An unsupported version is `UnsupportedProtocolVersion` `-32022`, HTTP 400, `data: {supported, requested}`
  (versioning § Protocol Version Negotiation).
- `tools/list` (and `server/discover`) carry `ttlMs` (≥ 0) and `cacheScope` (`public` | `private`) (caching); tools
  come in a deterministic order (tools, SHOULD).
- The GET stream is gone (405, as we already answered) and `Mcp-Session-Id` is ignored, never minted.
- "Authorization MUST be included in every HTTP request from client to server" (authorization § Token Requirements):
  nothing in 2026-07-28 makes discovery reachable unauthenticated, so `server/discover` passes the same checks as
  every call (the JWT, the per-person limit, the grant and session version). No unauthenticated surface is added here (round 6's
  server card, D23, is the one public route since); an unauthenticated client still gets the 401 with
  `resource_metadata` (round 7: and `scope`, D24).

**Decisions:**
- **Dual-era on the one endpoint** (versioning § Backward Compatibility: a dual-era server MAY serve both eras
  concurrently). A request is modern when its `MCP-Protocol-Version` header names 2026-07-28 or its `_meta` names a
  version that isn't a 2025 one; then `protocol.negotiate` demands what 2026-07-28 requires, in the order `_meta`
  (-32602), version (-32022), headers (-32020). Anything else is legacy, served as a 2025 request (what that now means, by version, is below): the header's version,
  or 2025-03-26 without one; a 2025 client's own `_meta` (a progress token) changes nothing. In a modern request
  `initialize` and `ping` are 404s; in a legacy one `server/discover` is the `-32601` at 200 it always was.
  Notifications in either era are 202 with no header checks (2026-07-28 defines no client notification over HTTP).
- **What a 2025 client now receives** (rounds 5–7 together; the one statement the rest of the book refers to):
  - **every version, and a request without the header:** an unknown version header is `-32022` with
    `data.supported` (it was `-32600`), still a 400 (the 2026-07-28 rule binds the server whatever the client speaks,
    and a dual-era client reads that code as "a modern server: retry with a supported version"); the 401's challenge
    names `scope="brainstorm"` (D24); a request whose `Origin` isn't allowed is a 403 (D24; desktop and CLI clients
    send none);
  - **2025-03-26 (and no version header):** nothing else of shape; `initialize`, `ping`, `tools/list` and
    `tools/call` answer as before, except the wording D22's rename changes in the instructions and the tool
    descriptions (as in every version);
  - **2025-06-18:** also `outputSchema` on every tool in `tools/list` and `structuredContent` on every successful
    tool result (tool errors carry none). This is a new way for a call to fail: an SDK that validates (both official
    TypeScript SDKs do) fails a call whose `structuredContent` doesn't conform. Held by the schemas being open and the
    test closing them (below);
  - **2025-11-25:** as 2025-06-18, and `initialize`'s `serverInfo` also carries `description`, `websiteUrl` and
    `icons` (D23).
- `supportedVersions` and `-32022`'s `supported` list all four versions, newest first.
- **`cacheScope: "private"`, `ttlMs` one hour, for both `server/discover` and `tools/list`.** The instructions name the
  person's npub and Relay MCP URL, and the graph tools' descriptions their Relay MCP URL, so neither answer is the same for
  everyone ("public" would let a shared cache hand one person's to another). Both change only with a deploy; a client
  that meets a tool it doesn't know re-fetches early.
- Capabilities stay `{"tools": {"listChanged": false}}` in both eras; nothing here is pushed, so no
  `subscriptions/listen` (a 404 like any absent method), no MRTR (`input_required`), no SSE, no logging.
- Every modern result gets `resultType: "complete"` and `serverInfo` in one place, the router's answer
  (`protocol.for_version`), so a tool result, a listing, a rate-limit refusal as a tool error, all carry them.
- **Structured output.** Every tool declares an `outputSchema` (`routers/mcp/output_schemas.py`) and returns that
  object as `structuredContent`, keeping the JSON as text (tools § Structured Content: SHOULD). Both only from
  2025-06-18: 2025-03-26's `schema.ts` has neither `outputSchema` nor `structuredContent`, so a 2025-03-26 request
  (or one without the version header) gets what it got before. A tool error carries no `structuredContent`.
  `structuredContent` is the text parsed back, so the two are the same JSON, datetimes and all. The schemas are the
  tools' own objects by hand and, for the parts that are a model's dump, pydantic's serialization schema with `$defs`
  inlined and titles, docstrings, defaults and formats dropped (the docstrings are internal, and a `$ref` or a `format`
  is one more thing a client's validator must support); only keywords draft-07 (2025-06-18's SDKs) and 2020-12
  (2026-07-28's default) read alike; a tool whose answer has two shapes says so with presence-only `anyOf` branches,
  the form the tools page recommends. The spec's MUST ("structured results that conform to this schema") is held by
  `tests/test_mcp_output_schemas.py`, which runs every tool in every shape over real models and validates with
  `jsonschema` against a closed copy of each schema, as both drafts.

**Options considered:**
- **A (chosen): dual-era by hand in `protocol.py`.** One function decides the era per request; the 2025 path is
  untouched; the new path is three methods.
- **B: 2026-07-28 only.** Rejected: every client in use today (Claude, ChatGPT, Cursor, `@modelcontextprotocol/sdk`
  1.x) is 2025-era and has no way forward to a modern-only server (versioning § Compatibility Matrix: Legacy client,
  Modern server: fails).
- **C: the official Python SDK (`mcp` 2.x, which speaks both eras).** Rejected for D9 B's reasons, and because its
  server owns the transport, where our JWT, per-person limit and grant check run before any JSON-RPC.
- For the schemas, **published closed** (`additionalProperties: false`): rejected, both SDKs fail the call when
  `structuredContent` doesn't validate, so a key added later would break every validating client until it re-lists;
  the test closes them instead, so such a key fails here first. **All by hand**: rejected for the model dumps, which
  would drift from their models silently.

**The 2026-07-28 authorization pages, against what we have:** RFC 9207 `iss` in authorization responses (SHOULD,
error responses included) and `authorization_response_iss_parameter_supported`: already (D6, AC5, AC6). Client ID
Metadata Documents (SHOULD) and `client_id_metadata_document_supported`: already (D2). Dynamic Client Registration is
**deprecated** in 2026-07-28 (changelog, Deprecated 4; PR #2858) in favour of metadata documents, kept "for backwards
compatibility": `/oauth/register` stays, for the clients that still use it (SDK 1.x and 2.x without a
`clientMetadataUrl` both registered in the Checks); nothing is changed. `application_type` in a registration (SEP-837:
clients MUST send it; non-OIDC servers "safely ignore the parameter"): ours ignores it, as it ignores every field it
doesn't read. Credentials bound to the issuer (SEP-2352) is a client rule. `offline_access` SHOULD NOT be in the
resource's `scopes_supported`: it isn't (`["brainstorm"]`). A `scope` in the 401's `WWW-Authenticate` (SHOULD, as in
2025-11-25): not sent in round 5 (Debt); sent since round 7 (D24).

**Real client.** `@modelcontextprotocol/client` 2.4.0 (npm; the official SDK's 2.x client) speaks 2026-07-28
(`versionNegotiation: { mode: { pin: '2026-07-28' } }` or `'auto'`), as does the Python SDK `mcp` 2.3.0;
`@modelcontextprotocol/sdk` 1.32.2 does not (its newest is 2025-11-25). `scripts/mcp_sdk_check/` now signs in with
both TypeScript SDKs in turn (story, Checks, Round 5).

### D22 — The Events MCP is renamed the Relay MCP (round 6)

Decided 2026-12-04 by the user. The MCP in vespa-relay is the **Relay MCP** from now on; its tools keep their names
(`events_search`, `events_count`), so this server still points an `events_*` call there. Here: every "Events MCP" in
the instructions, the tool descriptions and the docs that describe the present; the setting `MCP_EVENTS_URL` becomes
`MCP_RELAY_URL` (`settings.mcp_relay_url`), the name brainstorm-k8s already sets (`server.env.mcpRelayUrl`), with no
alias for the old one: nothing with it was merged or deployed; `ToolContext.events_url`/`house_events_url` and
`events_url_for` become `relay_url`/`house_relay_url` and `relay_url_for`. The instructions say "the Brainstorm Relay
MCP at <url>" where they said "Brainstorm events at <url>". What reads as a record (round 5's note that nothing was
renamed, D19's decision, the story's earlier Checks) keeps the old name.

**Options considered:**
- **A (chosen): rename the setting and the helpers with the words, no alias.** One name in code, docs and the chart;
  `MCP_EVENTS_URL` was in no merged commit and no deployment, so nothing reads it.
- **B: keep `MCP_EVENTS_URL` as a deprecated alias of `MCP_RELAY_URL`.** Rejected: an alias for a name nothing sets
  is code to carry and a second spelling for the chart to drift to.
- **C: rename only the words agents read, keep the setting and helper names.** Rejected: brainstorm-k8s already
  wrote `MCP_RELAY_URL`, so the old setting name would have been the mismatch.

### D23 — `server.json`, `serverInfo` and the server card (round 6)

Decided 2026-12-04 on the orchestrator's task (the user's).

- **`server.json` at the repository root is the MCP Registry entry** (`world.brainstorm/brainstorm`; schema
  [2025-12-11](https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json), vendored in
  `tests/fixtures/mcp/` and checked by `tests/test_mcp_server_metadata.py`, description ≤ 100 characters) and the
  **one source of the static metadata**: `app/routers/mcp/metadata.py` reads it once at import, and `serverInfo` and
  the card take their title, description, version, website and icons from it, so the three can't drift. The image
  has it (`COPY . .`; `.dockerignore` doesn't name it; the test checks both). `serverInfo.name` stays `brainstorm`
  (the registry `name` is the reverse-DNS identifier; the registry and the card hold that one). `serverInfo.version`
  now follows `server.json` (1.0.0, as it was): one number to bump.
- **`serverInfo` by the version's schema.** `Implementation` has `description`, `websiteUrl` and `icons` from
  2025-11-25 (`schema.ts` of each version: 2025-06-18 adds only `title`, 2025-03-26 has `name` and `version`), so
  `initialize` at 2025-11-25 and every 2026-07-28 result (`_meta` serverInfo, `server/discover`) carry them, and
  2025-06-18 and 2025-03-26 get what they got (2025-03-26 has always also been sent `title`: left).
- **The server card** (MCP server-card extension, SEP-2127,
  [schema.ts](https://github.com/modelcontextprotocol/experimental-ext-server-card/blob/main/schema.ts),
  [discovery](https://github.com/modelcontextprotocol/experimental-ext-server-card/blob/main/docs/discovery.md)) at
  **`GET /mcp/server-card`**, unauthenticated; the extension reserves `<streamable-http-url>/server-card`, our endpoint
  is the bare host, so the public URL is `https://mcp.brainstorm.world/server-card`, which brainstorm-k8s' ingress maps
  here (round 8, D25: the endpoint is `https://brainstorm.world/mcp`, so the card is
  `https://brainstorm.world/mcp/server-card`, the extension's own place, with no rewrite). `application/mcp-server-card+json`; `$schema` the extension's v1 URL (it doesn't resolve yet; it is the
  pattern the schema demands); `name`, `version`, `description`, `title`, `websiteUrl`, `repository`, `icons` from
  `server.json`; one remote, `streamable-http` at this deployment's `MCP_PUBLIC_URL` (staging's names staging) with
  `supportedProtocolVersions` = `PROTOCOL_VERSIONS`, the same list `server/discover` gives. No tools or capabilities
  (a card lists no primitives) and nothing about anyone. Built once per process (it can't change while it runs).
  `Cache-Control: public, max-age=3600`, an `ETag` (a hash of the bytes), `If-None-Match` (a list, weak or `*`) →
  304. CORS (the extension's MUST): the route sets `Access-Control-Allow-Origin: *`, `-Allow-Methods: GET`,
  `-Allow-Headers: Content-Type, If-None-Match`, `-Expose-Headers: ETag`; the app's CORS middleware adds its own
  Allow-Origin `*` and its exposed list, to which `ETag` is added (`app/api.py`), and answers a browser's preflight
  itself (allowing GET and the asked headers among the rest); a plain `OPTIONS` reaches the route, 204 with exactly
  the extension's headers. `POST`/`DELETE` are 405; `GET /mcp` stays 405. Mounted with the rest only when
  `MCP_ENABLED`.
- **Options considered.** A path-scoped CORS override so a browser's preflight lists exactly `GET`: rejected, the
  app-wide answer already lets every browser read the card, and a second CORS layer for one path is one more thing to
  keep in step. A per-IP rate limit on the card (the extension's SHOULD): not added; it is one cached, in-memory
  document, the ingress limits per IP, and clients are told to cache it an hour. Building the card per request:
  rejected, nothing in it varies.
- **Runtime consistency** (the extension: a card SHOULD NOT contradict `serverInfo`/`supportedVersions`): the
  version, title, description and icons are the same values by construction; the card's `name` is the registry's
  reverse-DNS name where `serverInfo.name` is `brainstorm`, as registry entries and their servers' `serverInfo`
  commonly differ.

### D24 — The 401 names its scope; the MCP endpoint validates `Origin` (round 7)

Decided 2026-12-04 by the user (via the orchestrator), closing round 5's two debts.

**The scope.** `unauthorized()` sends `WWW-Authenticate: Bearer resource_metadata="…", scope="brainstorm"` (and
`, error="invalid_token"` when a token was given): the 2026-07-28
[authorization page](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/index.md) § Scope
Selection Strategy, "MCP servers SHOULD include a `scope` parameter in the `WWW-Authenticate` header as defined in RFC
6750 Section 3", its example putting `scope` after `resource_metadata`. RFC 6750 § 3 makes each attribute a
comma-separated `name="value"` (quoted string), `scope` a space-delimited list, and fixes no order beyond `realm`
first (we send none). The value is `SCOPE`, the one in `scopes_supported`. **No 403 `insufficient_scope` path:** the
page's Runtime Insufficient Scope Errors apply to a token whose scope falls short of an operation, and every token
this server mints carries the one scope every tool needs, so none can; nothing reads a token's `scope` claim.

**The Origin.** The [Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http.md)
§ Security & Endpoint: servers MUST validate `Origin` on every connection; present and invalid is HTTP 403, whose body
MAY be a JSON-RPC error with no `id`. Policy, decided by the user:
- no `Origin` → allowed (desktop, CLI and server-side clients send none);
- allowed: this deployment's own origin (`MCP_PUBLIC_URL`'s scheme and host; `55a78d2` takes them whatever the
  URL's path, which is defensive only: `check_public_origin` already refuses an `MCP_PUBLIC_URL` with a path), a
  loopback origin (`http(s)://localhost`, `127.0.0.1`
  or `[::1]`, any port: local tools such as the MCP Inspector), or one in **`MCP_ALLOWED_ORIGINS`** (comma-separated
  exact origins, normalized: lowercase scheme and host, the default port dropped, no path; `*` allows any
  well-formed origin, the escape hatch; a malformed entry stops the server at startup while the MCP is on);
- anything else, `null`, a malformed value or two `Origin` headers → 403 `{"jsonrpc": "2.0", "error": {"code":
  -32600, "message": "… MCP_ALLOWED_ORIGINS."}}` (no `id`, as the spec words it; `-32600` Invalid Request rather than
  the TypeScript SDK's `-32000`, which 2026-07-28 reserves as legacy), `Cache-Control: no-store`, `X-Reason:
  origin-not-allowed`, logged at info with the origin and never the token;
- checked first, before the token, the body and the per-person limit, in both eras, so a refusal spends nobody's
  budget; on `POST /mcp` (which the ingress also maps the bare host to) and its `GET`/`DELETE` answers. Not on
  `/mcp/server-card` (public, `Access-Control-Allow-Origin: *`, D23); the app-wide CORS preflight is unchanged.

**Options considered:** allowing every origin, since a bearer token already stands between a rebinding page and a
call (the round-5 reading): rejected, the spec's MUST is unconditional and a browser tool on a stranger's page has no
business here. An allowlist only (no loopback, no own origin): rejected, the Inspector and a same-origin console
would need configuring everywhere. Checking after the token: rejected, a refusal would then differ by whether a
token came, and an invalid one would spend Redis and a decode first.

### D25 — The MCP is the site's `/mcp`, with no host of its own (round 8)

Decided 2026-12-04 by the user, after #188 merged to `staging`. The planned `mcp.brainstorm.world` (staging
`mcp-staging.brainstorm.world`) needed new DNS and never served. The Brainstorm MCP is **`https://brainstorm.world/mcp`**
(staging `https://brainstorm-staging.nosfabrica.com/mcp`): the UI's primary host, whose ingress (brainstorm-k8s)
routes `/mcp`, `/oauth/` and `/.well-known/oauth-` to this server and everything else to Brainstorm-UI.

- `MCP_PUBLIC_URL` stays a bare origin (`check_public_origin` unchanged): the OAuth issuer and every token's `aud`,
  now the site's origin, default `https://brainstorm.world` (`app/core/config.py`, `env.example`).
- **The endpoint is always `<MCP_PUBLIC_URL>/mcp`** (`metadata.endpoint_url`). The bare origin was an endpoint only
  through the dedicated host's `=/` → `/mcp` rewrite, which goes. On the site `/` is the home page.
- The 401's `resource_metadata` is **`<base>/.well-known/oauth-protected-resource/mcp`**, the document built from the
  endpoint (RFC 9728 § 3.1), whose `resource` is `<base>/mcp`, the URL the client connected to (§ 3.3; the MCP
  authorization spec's discovery). D12's two identifiers stay accepted; `invalid_target` names `<base>/mcp`; one
  audience (the base) as before. Brainstorm-UI's consent page shows the request's `resource` as the audience, the
  base, as before (`GET /oauth/requests/{id}`, its contract unchanged).
- The server card's remote is `<base>/mcp`, so `GET /mcp/server-card` is exactly `<endpoint>/server-card` (D23).
  `server.json`'s remote is `https://brainstorm.world/mcp`; its version stays 1.0.0 (nothing was published).
- Nothing names the old host in an answer: the instructions name the Relay MCP's URLs, not this one; `server/discover`
  names no URL.
- **Consent on the same origin.** `/oauth/authorize` still sends the browser to `<FRONTEND_URL>/connect`
  (`settings.frontend_url`), the issuer's own origin wherever `FRONTEND_URL` is the site (as production's is meant to
  be; not read from the chart); nothing assumed two origins. The server sets no
  cookie and CORS stays `*` without credentials; `/connect` calls `/oauth/requests` and `/oauth/decide` on the API
  host with the session's bearer token, as before. The Origin check (D24) counts the site's own pages as the own
  origin, which they now are; Brainstorm-UI never requests `/mcp`.

**Options considered:**
- **A: an own host, `mcp.brainstorm.world`** (the plan). Rejected now: new DNS and a certificate for one path set, and
  a second name for people to learn.
- **B: the API host, `api.brainstorm.world/mcp`** (or `brainstormserver.nosfabrica.com/mcp`). Rejected: the API hosts
  aren't Brainstorm's public name, the consent page and the developer docs would sit on another origin than the issuer,
  and `/.well-known/oauth-*` there would answer for a host people never see.
- **C (chosen): the site's `/mcp`.** One domain for people and agents; the discovery documents, the consent page and
  the developer page share the origin the person already trusts; no DNS.

**Consequences:**
- The issuer is the site's origin, and `/.well-known/oauth-authorization-server` there is this server's: a second
  OAuth server for the site (another product's) would need a host of its own.
- Only the primary UI host serves the MCP. Production's alias `brainstorm.nosfabrica.com` doesn't: the metadata names
  one resource, `https://brainstorm.world/mcp`, and a client that connected through the alias would be refused at the
  resource check.
- The API hosts (`brainstormserver[-staging].nosfabrica.com`) still reach `POST /mcp` through their catch-all to this
  server. A client that connects there gets the 401 naming the site's metadata, whose `resource` isn't the URL it
  connected to, so a conforming client refuses to sign in. **Left open, deliberately:** it fails closed (no token is
  minted for that URL); a token minted for the site works there only because it is the same audience on the same
  server, which gives its holder nothing it doesn't have at `brainstorm.world/mcp`; and closing it means refusing by
  `Host`, which depends on what each ingress forwards and would be one more thing to keep in step with brainstorm-k8s.
  Worth closing if the API hosts ever answer for another deployment's MCP.

### D26 — HS512 under a dedicated secret replaces ES256 (round 9)

Decided 2026-12-04 by the user. NSA's advisory of 2026-12-02 flags every elliptic curve but P-384 and P-521, and
unconfirmed claims say P-256 is broken. This server is the only issuer *and* the only verifier of its `at+jwt` tokens
(no JWKS is published, D15 C), so the public half of a keypair serves no one: the tokens move to **HS512 under a
secret of their own**, with no curve at all.

- **`MCP_SIGNING_KEY`** = `hs512:` + base64url (no padding) of **at least 64 random bytes** (brainstorm-k8s' seal
  script makes exactly 64: 86 characters after the prefix). Anything else is refused at startup, naming the setting,
  never the value: another prefix, characters outside base64url, padding, a body that doesn't round-trip, fewer than
  64 bytes, a PEM on another curve. `Settings` now hides its input in every validation error
  (`hide_input_in_errors`), so no refusal quotes a secret. The secret may not equal `AUTH_SECRET_KEY`.
- **Deprecated, for one deploy:** `MCP_SIGNING_KEY` may still be the legacy P-256 PEM. It then signs ES256 exactly as
  before, and the app logs once at startup: "MCP_SIGNING_KEY is the legacy P-256 key; rotate to an hs512 secret:
  kubeseal/seal-brainstorm-mcp-secrets.sh --namespace <ns> --rotate --from-cluster". Without this there is no safe
  deploy order: pods read the Secret at start, the old image can't read an `hs512:` secret and a new image that
  refused the PEM would not start, so one of the two would take the API down.
- **`MCP_SIGNING_KEY_PREVIOUS`** (optional, verify only, never signs) = a previous `hs512:` secret (HS512) or the
  legacy PEM (ES256 only), for tokens minted before the switch, at most `MCP_ACCESS_TOKEN_MINUTES` (60) old.
- **`kid`** = the RFC 7638 thumbprint: of `{"k":"<base64url secret>","kty":"oct"}` for a secret, of the EC public JWK
  for the legacy PEM (the `kid` it always had, so tokens it signed still find it). Verification takes only a `kid` it
  holds and pins that key's one algorithm, so `none`, HS256, or HS512 computed over the legacy public key are refused;
  `typ: at+jwt`, `iss`, `aud` and the claims are checked as before. Refresh tokens are unchanged.
- **D4's separation holds by construction.** D4 B was rejected for its *shared* key: HS256 under `AUTH_SECRET_KEY`
  for both kinds, held apart only by `typ` and PyJWT's audience default. Here the key is dedicated (and refused if it
  equals `AUTH_SECRET_KEY`), the algorithm differs (HS512 against the sessions' pinned HS256), the MCP verifier takes
  only a `kid` it holds and demands the `typ`, and the session verifier refuses any `at+jwt`. No holder of
  `AUTH_SECRET_KEY` can mint an MCP token, and the MCP secret rotates on its own.
- **The migration, no sign-out at any step:** (1) deploy the new image with the Secret unchanged (current = the PEM:
  ES256 as before, the warning); (2) seal `--rotate` (current = a new `hs512:` secret, PREVIOUS = the PEM) and restart:
  new tokens are HS512, the hour's ES256 tokens still verify; (3) an hour later, seal `--drop-previous` and restart:
  HS512 only. A client whose ES256 token was refused after step 3 would only have held one older than an hour, which
  had expired. Production has no key yet: its first seal is `hs512:` directly.

**Options considered:**
- **A: ES384 (P-384).** Exempt from the advisory and keeps a keypair, but nothing needs a public key; it keeps a curve,
  and with it the next advisory.
- **B: EdDSA (Ed25519).** A 256-bit curve, flagged by the same advisory.
- **C (chosen): HS512 under a dedicated secret.** No curve; the issuer is the verifier. A 512-bit secret holds against
  a quantum adversary (Grover's search halves the effective strength, to 256 bits), where every curve falls to Shor.
- **D: HS512 under `AUTH_SECRET_KEY`.** D4 B again: a shared key. Rejected for D4's reasons.

**Consequences:** no one but this server can verify a token, and nobody needs to (no JWKS, D15 C; a future verifier
elsewhere would need the secret or a return to a keypair); the secret must stay exactly as private as the P-256 key
was (a Sealed Secret, `repr=False`, never in an error or a log); the rotation is the same two-step PREVIOUS dance
(D15), and the PEM can be dropped an hour after the deploy that rotated it.

## Consequences

**Enables**
- Any MCP client signs in with any nostr key and reads people, trust and the person's own account, ranked through
  them, with every signer Brainstorm-UI supports.
- Revocation is immediate: `/oauth/revoke`, sign-out-everywhere, and reuse of a code or refresh token each end the
  grant for the next call.

**Constrains / makes harder**
- The token's claims, the endpoint paths and payloads, and the tool names are a contract with Brainstorm-UI,
  brainstorm-k8s and every connected app; changing one is a coordinated change.
- A key rotation needs two deploys an hour apart (add the new key with the old as PREVIOUS; remove PREVIOUS), or every
  app takes one round of 401s and refreshes (refresh tokens aren't signed, so they survive either way).
- A client that retries a lost refresh *after* the grace, or twice within it, ends its own grant; within it, a thief
  holding the previous token gets one sibling, and the grant ends when the client or the thief next uses the token
  the other's use retired (D15). A token older than the previous one is forgotten: presented, it is "unknown" and
  ends nothing (as in round 1).
- An app that registers per user (DCR) from a few shared addresses is limited to `OAUTH_REGISTER_RATE_LIMIT_PER_HOUR`
  (600) new registrations an hour per address (D10, D18); an abuser spread over many addresses is held by the global
  `MCP_MAX_UNUSED_CLIENTS` cap instead.
- A native app's code can be intercepted on a device where another app registered the same scheme; PKCE makes it
  unredeemable (D13). Consent phishing under a known app's name and scheme is met only at the consent page.
- Rounds 5–7: from 2025-06-18 a change to a tool's answer is a change to a contract clients validate: a key or type
  its `outputSchema` doesn't allow fails the call in a validating SDK (D21). `tests/test_mcp_output_schemas.py` fails
  first; the schemas stay open so an added key alone doesn't.
- `MCP_RELAY_URL` has no alias (D22): renaming or dropping it again is a change coordinated with brainstorm-k8s'
  `server.env`, as `MCP_ALLOWED_ORIGINS` is (D24).
- `server.json`'s `version` is bumped by hand; `serverInfo` and the card follow it, nothing checks it against a release
  (D23). The registry entry names the endpoint, `https://brainstorm.world/mcp` (D25); a host change edits it too.
- `GET /mcp/server-card` is public and unauthenticated with no per-IP limit of ours (the ingress's only), served from
  memory with a one-hour cache and a 304 (D23).
- A browser-based MCP client on another origin is refused (403) until an operator lists its origin in
  `MCP_ALLOWED_ORIGINS` or sets `*` (D24); local tools on loopback and same-origin pages need nothing.

**Debt and follow-ups**
- (Round 1's "no Connected apps" and "native apps can't connect" are closed by D14 and D13.)
- Claimed-https (universal link) callbacks are plain `web` callbacks; nothing checks that the app owns the domain.
- Per-call grant lookup is one indexed read (round 4: joined with the account row, after the limit); if `/mcp`
  traffic grows, a short Redis cache of ended grants would do.
- (Round 5's two debts, no `scope` in the 401's challenge and no `Origin` check, are closed by D24.)
- Rounds 5–7: Brainstorm-UI's `/developers/mcp` and `/llms.txt` repeat this server's tools, limits, protocol
  versions, registry name, card URL and sign-in (Context, cross-repo contract), and `server.json` points at
  Brainstorm-UI's page and favicons. Nothing checks the two against each other: a change on either side is made on
  both by hand (a follow-up could have the page read the live server card and `tools/list` instead). The same holds
  for the MCP host (D1): `server.json`'s remote and Brainstorm-UI's `DEFAULT_MCP_URL` (`lib/mcpAddresses.ts`) and
  `docker-entrypoint.sh`'s fallback are one value; a host change is made in both.
- Round 5: a 2026-07-28 client may cache `server/discover` and `tools/list` an hour (`ttlMs`); a deploy that changes a
  tool reaches it when the hour is up, or sooner if a call fails as unknown.
- Round 4, not done: `my_assistant`'s Treasure Map check (`self_map_service`, shared with its HTTP route) holds its
  session's transaction through its relay reads; `brainstorm_trust` and `brainstorm_profile`'s compromised-key check
  opens a session of its own (`check_compromised`). Each is bounded by its relay or query time, and neither holds the
  request's connection any more.

## Blast radius

- **New:** `app/routers/mcp/` (`__init__.py`, `router.py`, `oauth_router.py`, `protocol.py`, `tools.py`),
  `app/services/mcp_oauth_service.py`, `app/services/mcp_client_metadata.py`, `app/repos/mcp_oauth_repo.py`,
  `app/utils/auth/mcp_keys.py`, `app/utils/auth/mcp_tokens.py`, `app/cronjobs/mcp_oauth_sweep.py`, migration
  `e4b7c2a9d1f6`, models `McpClient` / `McpGrant`. Round 2: `app/services/mcp_redirect_uris.py`, migration
  `b3f8d2e6a1c4` (four `mcp_grant` columns), `GET`/`DELETE /oauth/grants`, settings `MCP_SIGNING_KEY_PREVIOUS` and
  `MCP_REFRESH_REUSE_GRACE_SECONDS`, `scripts/mcp_sdk_check/` (dev tooling: the official MCP TypeScript SDK signing in;
  never in the image; `package-lock.json` pins it). Round 3: `app/utils/log_redaction.py` (D16), migration
  `c7a1e5f3b902` (`sibling_refresh_hash`, `retired_refresh_hashes`; `superseded_refresh_hash` dropped), settings
  `OAUTH_REGISTER_RATE_LIMIT_PER_HOUR`, `OAUTH_CLIENT_DOCUMENT_FETCHES_PER_MINUTE`, `MCP_MAX_UNUSED_CLIENTS`,
  `MCP_APP_SCHEMES`. Round 4 (the audit): `app/neo4j_db/query_timeout.py` (D20), migration `d2c4f6a8b1e3`
  (`mcp_grant.retired_refresh_times`, `ix_mcp_client_created_at`), `tests/test_mcp_audit_fixes.py`.
- **Round 5 (D21):** `app/routers/mcp/output_schemas.py` (new), `protocol.py` (`negotiate`, `for_version`,
  `server/discover`, `answer_result`, `Tool.output_schema`, `ToolContext.protocol_version`), `router.py` (the version
  checked after the body is read, the 404 for a modern unknown method), `tools.py` (each tool's `output_schema`);
  `tests/test_mcp_modern.py`, `tests/test_mcp_output_schemas.py`; `pyproject.toml`/`poetry.lock` (`jsonschema` in the
  dev group, never the image: the Dockerfile installs `--without dev`); `scripts/mcp_sdk_check/` (adds
  `@modelcontextprotocol/client` 2.4.0, pinned in its lockfile). Nothing outside `routers/mcp` changes: the models
  `output_schemas.py` reads are only read (`model_json_schema`). Consumers: MCP clients; Brainstorm-UI reads no
  `/mcp` body, but repeats the supported versions and "stateless" (with the rest of what it repeats, listed under
  round 6): a version added or dropped is a change to its `/developers/mcp` and `/llms.txt` too. No new path; the new request headers (`Mcp-Method`, `Mcp-Name`) must reach the server through
  brainstorm-k8s' ingress, which nginx does for hyphenated headers by default (not checked in that repo's chart).
- **Round 6 (D22, D23):** `server.json` (new, root), `app/routers/mcp/metadata.py` (new), `router.py`
  (`GET`/`OPTIONS /mcp/server-card`), `protocol.py` (`server_info(version)`), `app/api.py` (CORS exposes `ETag`, for
  every route), `app/core/config.py` and `env.example` (`MCP_RELAY_URL`),
  `tests/test_mcp_server_metadata.py`, `tests/fixtures/mcp/` (the two vendored schemas). Consumers: brainstorm-k8s
  (sets `MCP_RELAY_URL`; routes `/server-card`), the MCP Registry (publishes `server.json`), MCP clients, and
  Brainstorm-UI, both ways: the values Brainstorm-UI repeats from this server (its `/developers/mcp`, `pages/DeveloperMcpPage.tsx`, pinned by
  `DeveloperMcpPage.test.tsx`; its `/llms.txt` and `/.well-known/ai-catalog.json`, written by `docker-entrypoint.sh`,
  pinned by `client/src/test/dockerEntrypoint.test.ts`): the 11 tool names with a one-line summary each and their
  limits (`brainstorm_trust` up to 200 pubkeys; `my_preset` the one tool that writes); the supported protocol versions
  (`PROTOCOL_VERSIONS`) and "stateless"; the registry name `world.brainstorm/brainstorm`; the server card's URL
  (`<MCP URL>/server-card`) and media type (`application/mcp-server-card+json`); the sign-in (OAuth 2.1, client ID
  metadata documents, PKCE, the consent page, Connected apps); and that a signed-in agent is told its own Relay MCP
  address and the House's (D19). The other way, `server.json`'s `websiteUrl` (`https://brainstorm.world/developers/mcp`)
  and `icons` (`favicon-192.png`, `favicon.svg`) are Brainstorm-UI's route (`client/src/App.tsx`) and assets
  (`client/public/`), served in `serverInfo` from 2025-11-25 and on the card. A change to any of them, here or there, is a change
  in both repos. The
  exposed `ETag` reaches three existing routes that already send one: `GET /whitelisted/{observer_pubkey}`
  (`routers/router.py`), `GET /user/support` (`routers/support/router.py`) and `GET /admin/support/tickets`
  (`routers/admin/support/router.py`, via `utils/etags.py`). A cross-origin script may now read their `ETag`. Benign:
  CORS already lets any origin read those bodies (`allow_origins=["*"]`, no credentials; the two support listings need
  the caller's bearer token, which the script would have to hold), and each tag is a digest of what that body says, so
  it discloses nothing the body doesn't; Brainstorm-UI, cross-origin to the API, can now use them for conditional GETs.
- **Round 7 (D24):** `app/utils/auth/mcp_origins.py` (new, pure), `router.py` (`origin_refusal`, the challenge's
  `scope`), `app/core/config.py` and `env.example` (`MCP_ALLOWED_ORIGINS`, checked at startup when the MCP is on),
  `tests/test_mcp_origins.py`; `55a78d2` (the own origin from `MCP_PUBLIC_URL`'s scheme and host). Consumers:
  brainstorm-k8s (may set `MCP_ALLOWED_ORIGINS`), browser-based MCP clients on other origins (403 until listed).
  Desktop, CLI and server-side clients send no `Origin` and are unaffected. Brainstorm-UI never requests `/mcp`:
  checked by grep of its `client/src` at `da672ee8` (2026-12-04): its only server calls here are `/oauth/requests`,
  `/oauth/decide` and `/oauth/grants` (`services/api/oauth.ts`); `/mcp` appears only as text and links
  (`lib/mcpAddresses.ts`, the `/developers/mcp` page).
- **Round 9 (D26):** `app/utils/auth/mcp_keys.py` (`TokenKey`, `signing_key`, `previous_key`, `load_hs512_secret`,
  `legacy_es256_key`; `load_signing_key` replaced), `mcp_tokens.py` (HS512, the algorithm pinned per `kid`),
  `app/core/config.py` (the validator; `hide_input_in_errors` for every setting), `app/api.py` (the startup warning),
  `env.example`, `tests/conftest.py` (an `hs512:` test key), `tests/test_mcp_hs512.py`, the key tests in
  `test_mcp_oauth.py`, `test_mcp_token_robustness.py`, `test_mcp_origins.py`. Consumers: brainstorm-k8s' seal script
  and `brainstorm-mcp-secrets` (the format above); MCP clients see a new `alg` and `kid` in a token they never read.
  `hide_input_in_errors` changes only the text of a settings validation error, never which values pass.
- **Round 8 (D25):** `app/core/config.py` and `env.example` (`MCP_PUBLIC_URL`'s default), `metadata.py`
  (`MCP_PATH`, `endpoint_url`; the card's remote), `router.py` (`resource_metadata_url`), `services/mcp_oauth_service.py`
  (`resources()`'s docstring, the `invalid_target` text), `app/api.py` (a log line), `server.json` (the remote);
  tests updated and four added; `scripts/mcp_sdk_check/check.mjs` (the challenge's metadata URL, the card's remote).
  Consumers: brainstorm-k8s (the site's ingress routes the three prefixes; `MCP_PUBLIC_URL` per environment),
  Brainstorm-UI (`DEFAULT_MCP_URL`, its AI catalog and developer page: changed in parallel, `b2090507`), vespa-relay
  (`MCP_BRAINSTORM_URL`, named in its instructions: changed in parallel), MCP clients. Nothing had connected to the old
  host: it never served.
- **Changed in round 4, outside `routers/mcp` and the MCP services:** `app/repos/user_repo.py` (every `session.run`
  through `timed()`: unchanged where no timeout is set, i.e. every HTTP route); `app/services/graperank_preset_service.py`
  (`cached_builtin_preset_params`, used only by `verified_cutoffs.cutoffs_for_saved_preset`, used only by the MCP
  tools; `update_preset_params`, the admin's `PUT /admin/graperank/preset/{id}`, now also drops that cache);
  `app/services/verified_cutoffs.py` (the new function only); `app/utils/datetimes.py` (`iso_utc_z`, new);
  `app/services/session_service.revoke_sessions` (ends grants without an account row too, and commits that, before
  its None; `POST /user/sessions/revoke` and the admin's route answer as before); `app/cronjobs/mcp_oauth_sweep.py`
  (its interval read from the service, same 6 h). Non-consumers checked: `grep -rn "neo4j_query_timeout" app/` finds
  only `routers/mcp/protocol.py`; `grep -rn "cached_builtin_preset_params\|cutoffs_for_saved_preset" app/` only the
  preset service, `verified_cutoffs` and `routers/mcp/tools.py`.
- **Changed:** `app/core/config.py` and `env.example` (settings, validator); `app/api.py` (CORS expose headers, the
  sweep cronjob, a startup log line; round 3: the request logger's path redacted and a filter on uvicorn's access
  log, D16); `app/routers/router.py` (mount); `app/services/session_service.revoke_sessions`
  (ends grants); `app/utils/auth/auth_util.decrypt_jwt_token` (refuses `at+jwt`); `app/utils/rate_limiting`
  (`rate_limit_oauth`, `validate_mcp_call_allowed`, `validate_mcp_refresh_allowed`); `tests/conftest.py` (MCP on with
  a generated key).
- **Consumers:** Brainstorm-UI `/connect` (reads `/oauth/requests/{id}`, posts `/oauth/decide`) and Settings'
  Connected apps (`GET`/`DELETE /oauth/grants`); brainstorm-k8s (the
  mcp host's routes, `MCP_*` env, the `brainstorm-mcp-secrets` Secret); MCP clients. Two existing routes change
  behaviour, both through `revoke_sessions`: `POST /user/sessions/revoke` (sign out everywhere) and the admin's
  `POST /admin/users/{pubkey}/sessions/revoke` (`routers/admin/users/router.py`) now also end every MCP grant of that
  person (`sessions_revoked`), so an admin revoking someone's sessions disconnects their apps too
  (`test_an_admin_revocation_also_ends_the_users_mcp_grants`). That is intended: a revocation is for a key or
  session that may be in the wrong hands, and an app connected as the person is one more such session. (Round 2's
  text said every existing route kept its behaviour, which missed the admin route; the J1 judge.) Every other existing
  route keeps its behaviour: verified non-consumers include the ORE routers (`/.well-known/open-ranking.json` is a
  different path), NIP-05 (`/.well-known/nostr.json`), and every `verify_token` route, whose only change is refusing
  an `at+jwt`, which no session ever was (`grep -rn "revoke_sessions" app/` finds only the two routes above).
