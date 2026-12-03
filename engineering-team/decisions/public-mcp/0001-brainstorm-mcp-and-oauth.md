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

## Context

Brainstorm's people-and-trust functions become an MCP that anyone's AI agent can use, signed in as any nostr key
(the epic's "Brainstorm MCP"). Its sibling, the Events MCP, lives in vespa-relay and needs no sign-in. This server has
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
- **response headers**: CORS now exposes `WWW-Authenticate` and `Mcp-Protocol-Version`; the MCP answers
  `Mcp-Protocol-Version`;
- **request routing**: root-mounted `/mcp`, `/oauth/*`, `/.well-known/oauth-*`;
- a **wire format**: the access token's claims and the MCP tools' names and inputs;
- a **new dependency**, dev-only: `scripts/mcp_sdk_check/` installs `@modelcontextprotocol/sdk` and `nostr-tools` from
  npm (pinned in its `package.json` and `package-lock.json`) to sign in with the official MCP SDK. It is never in the
  server's image (`.dockerignore`) nor in `poetry.lock`; the server itself takes no new dependency (D9).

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
  (`https://mcp.brainstorm.world`). Tokens are minted and checked in one process, so no key travels between services.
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

`verify_mcp_access_token` decodes the JWT, then reads its grant by primary key: it must be live, the same person's and
the same client's; then the person's session version (the same cached read `verify_token` uses). A grant made before a
bump is ended on the spot (`sessions_revoked`). `revoke_sessions` also ends every grant of the person in its own
transaction, before it commits. So revocation (`/oauth/revoke`, a reused code or refresh token, sign-out-everywhere)
takes effect on the next call, not at the token's expiry. `last_used_at` is written at most every 5 minutes.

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

### D9 — The MCP layer is hand-written JSON-RPC; tools wrap existing services

**Options considered:**
- **A (chosen): a small JSON-RPC handler** (`routers/mcp/protocol.py`): Streamable HTTP, stateless, JSON answers, one
  message per POST, protocol versions `2025-11-25`, `2025-06-18`, `2025-03-26` (echo the client's, else newest), batches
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

### D10 — Rate limits

- `/oauth/*`: per IP, one bucket per endpoint, `OAUTH_RATE_LIMIT_PER_MINUTE` (default **300**). Generous on purpose:
  hosted apps (Claude.ai, ChatGPT) call `/oauth/token` and `/oauth/register` for all their users from a few shared
  egress addresses, so a tight per-IP limit throttles every user of an app together once refreshes accumulate. The
  ingress in front adds 10 r/s, burst 50, per IP (brainstorm-k8s).
- Refreshes: additionally **per grant**, 10 a minute (`validate_mcp_refresh_allowed`), so one client in a loop can't
  spend its app's shared per-IP budget. (Decided with the orchestrator on 2026-12-03 after the k8s side was rendered;
  the first draft had 30/min per IP and nothing per grant.)
- `/mcp`: per person (pubkey), every app and grant together, `MCP_RATE_LIMIT_PER_MINUTE` (60). Over it, a `tools/call`
  gets a tool error saying how long to wait; other methods a 429 with `Retry-After`.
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
  `repr=False`; a validator demands a P-256 PEM and an https or loopback origin only when enabled), `MCP_EVENTS_URL`,
  `MCP_ACCESS_TOKEN_MINUTES`, `MCP_REFRESH_TOKEN_DAYS`, `MCP_RATE_LIMIT_PER_MINUTE`, `OAUTH_RATE_LIMIT_PER_MINUTE`;
  round 2: `MCP_SIGNING_KEY_PREVIOUS` (secret, `repr=False`, verify only) and `MCP_REFRESH_REUSE_GRACE_SECONDS` (D15).

### D12 — Two resource identifiers, one audience

The ingress maps `/` and `/mcp` on the mcp host to `POST /mcp`, so a person may add either URL. RFC 9728 § 3.3 says the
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
  Round 2's grace *replaced* the live token with the retry's and remembered the replaced one in a single
  `superseded_refresh_hash`: a thief presenting the previous token twice overwrote it, so the client's own token came
  back as "unknown" without ending the grant and the thief kept it (finding 1), and two concurrent refreshes with one
  token left the client holding a token that ended the grant if it kept the first answer (finding 3).
- **Key rotation.** Every access token's header names its key (`kid`, the RFC 7638 thumbprint of the public key).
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
is not spent; a code is (GETDEL ran first), so an exchange starts again from authorize. Before, they were a 500
(J2 asked for this path to be covered).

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
  (`count_unused_mcp_clients_on_db`).
- A client's callbacks: at most 10 and 2,048 characters in all (registration and metadata documents).
- Pending requests (`oauth:req:*`) stay bounded by the per-IP authorize limit and their 10-minute life; not changed.

**Options considered:**
- **A (chosen): per-IP limits plus a global cap, all settings.**
- **B: require a registration to be used within minutes.** Rejected: the sweep already forgets unused ones daily, and
  a shorter window would break a person who takes a while at the consent page.

### D19 — The Events MCP has no default observer; this server hands out the House view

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

**Debt and follow-ups**
- (Round 1's "no Connected apps" and "native apps can't connect" are closed by D14 and D13.)
- Claimed-https (universal link) callbacks are plain `web` callbacks; nothing checks that the app owns the domain.
- Per-call grant lookup is one indexed read; if `/mcp` traffic grows, a short Redis cache of ended grants would do.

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
  `MCP_APP_SCHEMES`.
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
