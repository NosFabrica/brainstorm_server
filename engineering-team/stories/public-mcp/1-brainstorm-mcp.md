# Story 1: The Brainstorm MCP and its OAuth 2.1 sign-in

**Status:** Built on branch `claude/determined-curie-sb0hpb` in three rounds (round 2, the contract addendum: native-app
callbacks, Connected apps, refresh grace, key rotation, real-stack integration and an official-SDK interop check;
round 3, the fixes of an independent security review and of three blinded gate judges, J1–J3, who each kicked back
round 2). J1–J3 re-walked after round 3 (no gate-judge spawn was available in the round-3 session either; see How this
story was run). Round 4: the fixes of a correctness/performance audit (S1–S8, P1–P5, two minor notes), each test
failing on round 3's code first; J2 and J3 judged blind (Checks, Round 4). Round 5: MCP 2026-07-28 beside the 2025
versions, and an `outputSchema` and `structuredContent` for every tool (ADR D21; Checks, Round 5). Round 6: the
Events MCP renamed the Relay MCP (`MCP_RELAY_URL`), `server.json`, a richer `serverInfo` and the server card (ADR D22,
D23; Checks, Round 6). Round 7: the 401 names its scope, and `/mcp` validates `Origin` (ADR D24; Checks, Round 7).
Rounds 5–7 merged to `staging` in #188. Round 8: the MCP is the site's `/mcp`, no host of its own (ADR D25; Checks,
Round 8). Round 9: access tokens are HS512 under a dedicated secret (ADR D26; Checks, Round 9). Gate B owed.
**Created:** 2026-12-03
**Type:** Feature
**Epic:** [`epics/public-mcp.md`](../../epics/public-mcp.md), steps 4 and 6
**ADR:** [`public-mcp/0001`](../../decisions/public-mcp/0001-brainstorm-mcp-and-oauth.md)
**Classification:** ADR. Triggers: an auth default, a schema and migration, a cross-repo contract, response headers,
request routing, a wire format, a new dependency (dev-only: the SDK check's npm packages) (ADR § Context). Under [`workflows/light-profile.md`](../../workflows/light-profile.md)
§ Gate A that escalates the story to the Standard phases.

## How this story was run

- **Gate A:** held 2026-12-03 in the building session. The operator: "Let's develop it all the way. Let's make sure
  this is a first class feature." Scope, approach (the contract's Brainstorm MCP + OAuth section) and the ADR
  classification approved together ([`_intake.md`](../_intake.md)).
- **J1–J3:** the profile spawns a blinded gate-judge per gate. The building session had no agent-spawning tool, so
  each rubric was walked by the builder and recorded under Checks. That is weaker than a blinded judge, and Gate B
  should treat these as unverified claims.
- **Mid-build changes from the orchestrator** (recorded in the ADR): the OAuth per-IP default went from 30 to 300 a
  minute, with refreshes also limited per grant (D10); `redirect_host` carries a non-default port (AC5).
- **Round 2** (the contract's addendum of 2026-12-03, which wins over the contract): AC14–AC19 and ADR D7 (revised),
  D13–D15. Same gate classification (ADR; the triggers it adds — a migration, a cross-repo contract, an auth default —
  were already listed). Brainstorm-UI built its side (Connected apps, app callbacks on `/connect`) in parallel.
- **Round 3** (2026-12-03): an independent security review (eight findings, numbered below as in the review) and three
  blinded gate judges (J1 design, J2 test plan, J3 readiness: all KICK_BACK) on round 2, plus the contract's
  Addendum 2 (app-scheme policy, Deny, consent display), which Brainstorm-UI implemented in parallel. Each code finding
  got a test that failed on round 2's code first (Checks, Round 3), then the fix. ADR: D4 and its repo fact corrected,
  D7, D8, D10, D15 revised, D16–D18 new, the admin route named in the blast radius; one more trigger listed (the
  dev-only npm dependency). AC20–AC21 new; AC5, AC9, AC12–AC15, AC17 revised. The orchestrator settled the blocklist's
  reading with Brainstorm-UI mid-round: `ms-`, `itms`, `x-apple` are prefix families, every other listed name exact
  (the server adds browser-launcher families, being stricter than the page is safe).
  The round-3 session had no agent-spawning tool either, so the judges' re-runs are self-walked (Gate self-checks);
  Gate B should spawn them.
- **Round 4** (2026-12-03): a correctness/performance audit of the MCP and OAuth (eight findings S1–S8, five plausible
  P1–P5 the orchestrator asked to fix too, two minor notes). Each got a test that failed on round 3's code first
  (`F` = `tests/test_mcp_audit_fixes.py`, and new `I`/`E` integration tests; Checks, Round 4), then the fix, in one
  commit per area. ADR: D5, D8, D9, D10, D15, D17, D18 revised, D20 new; one migration (`d2c4f6a8b1e3`), already a
  listed trigger. AC22 new. Outside the old blast radius, each named in the ADR's: `user_repo` (a no-op helper on
  every read), the preset service's cache, `verified_cutoffs`, `utils/datetimes`, `revoke_sessions`, the sweep's
  interval constant.
- **Round 5** (2026-12-04, the orchestrator's task): speak MCP 2026-07-28 "dual-era" beside the three 2025 versions,
  and give every tool an `outputSchema` and `structuredContent`; rename nothing (server name and title, tools,
  settings, "Events MCP"). The 2026-07-28 spec was read for it, page by page (ADR D21 links each). Same
  classification (ADR): the triggers it touches, a wire format and a dev-only dependency (`jsonschema`, the SDK
  check's `@modelcontextprotocol/client`), were listed. The new tests were run on round 4's code first (`8e839b1`):
  29 of 34 `M` tests and 30 of 31 `OS` tests failed; the ones that passed are the 2025-era controls (a 2025 client
  without the header or at 2025-03-26 gets what it got; `initialize` never answers 2026-07-28; a 2025 `_meta` stays
  2025; `server/discover` without a token is a 401) and the per-tool test inventory. AC23–AC24 new; AC10, AC19
  extended. No blinded judge was spawned in this session.
- **Round 6** (2026-12-04, the user's decisions via the orchestrator): the Events MCP is the **Relay MCP** everywhere
  that describes the present (its tools keep their `events_` names), the setting `MCP_RELAY_URL` (brainstorm-k8s
  already sets it; no alias); `server.json` (the MCP Registry entry) as the one source of the static metadata;
  `serverInfo` with description, website and icons where the version has them; the server card at
  `GET /mcp/server-card`. ADR D22, D23. AC25 new; AC23's wording and the round-5 handles follow the rename.
- **Round 7** (2026-12-04, the user's ask): round 5's two debts closed (ADR D24): `scope="brainstorm"` in the 401's
  challenge, and `Origin` validated on the MCP endpoint with a new setting, `MCP_ALLOWED_ORIGINS`. AC26 new; AC10's
  401 extended.
- **Round 8** (2026-12-04, the user's decision, on `staging` after #188 merged, branch fast-forwarded to
  `a883930`): the MCP is `https://brainstorm.world/mcp` (staging `https://brainstorm-staging.nosfabrica.com/mcp`), the
  site's own host; `mcp.brainstorm.world` (never served) is dropped. ADR D25. Same classification (ADR); its triggers
  (routing, a cross-repo contract, the issuer) were listed. AC27 new; AC26's and AC25's 401 and card expectations move
  to `<base>/mcp`. brainstorm-k8s (the ingress), Brainstorm-UI and vespa-relay change in parallel.
- **Round 9** (2026-12-04, the user's decision, branch fast-forwarded to `staging` at `d536847`): the access tokens
  move off P-256 to HS512 under a dedicated secret (ADR D26). The `MCP_SIGNING_KEY` format is a contract with
  brainstorm-k8s' seal script. Mid-round the orchestrator changed the contract for deploy-order safety: the legacy PEM
  stays accepted as the current key (signing ES256, a startup warning) until the rotation. Same classification; its
  triggers (an auth default, a cross-repo contract, a wire format) were listed. AC28 new; AC1, AC7 and AC18 revised.

## User-facing description

As someone using an AI agent (Claude, ChatGPT, an IDE), I want to connect it to Brainstorm by signing in with my nostr
key once, so that it can look up people, trust, paths and alerts ranked through my own web of trust, and read my
Brainstorm account, without ever being able to publish, sign or act as me anywhere else.

## Acceptance criteria

- [x] **AC1 — off by default.** With `MCP_ENABLED` false, none of `/mcp`, `/oauth/*`, `/.well-known/oauth-*` is
      mounted. On, the server refuses to start without an `MCP_SIGNING_KEY` (round 9: an `hs512:` secret, or the
      deprecated legacy P-256 PEM, AC28) and an https (or loopback http) `MCP_PUBLIC_URL` origin.
- [x] **AC2 — discovery.** `/.well-known/oauth-protected-resource` names `resource` = `MCP_PUBLIC_URL`, it as the
      authorization server, `bearer_methods_supported: ["header"]`; the `/mcp` variant names `MCP_PUBLIC_URL/mcp` (ADR
      D12). `/.well-known/oauth-authorization-server` gives the contract's issuer, endpoints, `code`, both grant types,
      `S256` only, `none` only and `client_id_metadata_document_supported: true`.
- [x] **AC3 — registration.** `POST /oauth/register` registers a public client (no secret, `none`) whose callbacks
      are each a web, loopback or app callback (AC14), with no fragment; anything else is `invalid_redirect_uri`.
- [x] **AC4 — metadata documents.** An https `client_id` is fetched (https:443 only, public addresses only, pinned,
      no redirects, ≤ 5 s, ≤ 64 KB), must name itself as `client_id`, is cached an hour.
- [x] **AC5 — authorize.** An unknown client or a callback not exactly registered (loopback: any port) gets an HTML
      page and never a redirect. After that, faults go back to a loopback or app callback with `error=`, `state`,
      `iss`, and are a page for a web callback (no open redirector; round 3, ADR D7). PKCE S256
      only; `resource` absent or ours. A good request is kept 10 min and the browser goes to
      `<FRONTEND_URL>/connect?request=<id>`. `GET /oauth/requests/{id}` answers `{client_id, client_name, client_uri,
      logo_uri?, redirect_kind, redirect_uri, redirect_host, resource, expires_at}` (AC15); 404 when unknown or
      expired.
- [x] **AC6 — decide.** `POST /oauth/decide` needs a session (`verify_token`), spends the request, and answers
      `{redirect_to}`: a one-time code (5 min) bound to person, client, callback, challenge, resource and session
      version, or `error=access_denied`; both carry `state` and `iss`.
- [x] **AC7 — token.** The code becomes an HS512 (round 9; ES256 while the legacy PEM is current) `at+jwt` access token with the contract's claims and a rotating
      refresh token. A code works once (a second use ends its grant); a wrong verifier, client, callback or resource
      spends it. A replaced refresh token presented again ends the grant (outside the grace, AC17); an idle one
      (30 days) ends it; another client's is refused unspent.
- [x] **AC8 — revocation.** `POST /oauth/revoke` ends the grant behind a refresh or access token (silent for unknown
      tokens and other clients); sign-out-everywhere ends every grant; either stops the next `/mcp` call.
- [x] **AC9 — the two token kinds never cross.** `/mcp` refuses session JWTs; every `verify_token` route refuses MCP
      tokens; an HS256 token shaped like an access token is refused by both, including one under `AUTH_SECRET_KEY`
      without `aud` (which only the `typ: at+jwt` refusal stops; round 3).
- [x] **AC10 — the MCP.** `POST /mcp` without a live token is a 401 with
      `WWW-Authenticate: Bearer resource_metadata="<MCP_PUBLIC_URL>/.well-known/oauth-protected-resource"`.
      `initialize` negotiates among the three versions and names the person's npub and Relay MCP URL in the contract's
      words; `ping`, `tools/list`, `tools/call`; notifications 202; batches, bad JSON and bad messages are JSON-RPC
      errors; GET/DELETE 405. CORS exposes `WWW-Authenticate` and `Mcp-Protocol-Version`. (Round 5: an unknown
      version header is `-32022` with the supported versions, still a 400; AC23.)
- [x] **AC11 — the tools.** The eleven v1 tools exist, each annotated and closed (`additionalProperties: false`); an
      unknown argument is refused naming the accepted ones; a service failure is a tool error with a sentence (a 500's
      detail never shown). Graph tools rank through the signed-in person and their preset, and say how to get scores
      when there are none. `my_preset` sets only a built-in preset. No tool starts runs, publishes, signs, or touches
      sessions, passkeys, admin, billing writes or webhooks.
- [x] **AC12 — limits.** `/oauth/*` per IP (300/min default; `/oauth/register` 600/hour instead, AC20), refreshes per
      grant (10/min), `/mcp` per person (60/min, every app together; a refused `tools/call` says how long to wait).
- [x] **AC13 — secrets.** Codes, request ids and refresh tokens are stored only hashed; no code or token reaches a log
      line, and no consent request id either (the request logger and uvicorn's access log write
      `/oauth/requests/[redacted]`, and blank `code`/`state`/token values in a query; round 3, ADR D16); neither
      signing key is in the settings' repr.
- [x] **AC14 — native-app callbacks** (round 2; ADR D7, D13). Registration and metadata documents take `web`
      (`https://…`), `loopback` (`http://localhost|127.0.0.1|[::1][:port]/…`, any port) and `app` callbacks: a scheme
      matching `^[a-z][a-z0-9+.-]{1,63}$`, not blocked, and reverse-DNS or in `MCP_APP_SCHEMES` (round 3, contract
      Addendum 2), then something. `cursor://…`, `vscode://…`, `vscode-insiders://…`, `windsurf://…`, `zed://…` and
      `com.example.app:/oauth2redirect` work. Refused: every blocklisted scheme (exact names; the families `ms-`,
      `itms`, `x-apple`; browser launchers `microsoft-edge`, `x-safari-`, `googlechrome`, `firefox`, `opera`,
      `brave`, `edge`), a scheme neither reverse-DNS nor listed (`myapp://`), uppercase spellings (never
      normalised into a match), http(s) lookalikes, whitespace or controls anywhere, fragments (even empty), userinfo,
      backslashes, non-ASCII. An app callback matches exactly; PKCE (S256) is mandatory for it as for every client.
- [x] **AC15 — the callback on the consent page and in the redirect.** `GET /oauth/requests/{id}` adds
      `redirect_kind` and `redirect_uri` and keeps `redirect_host` (host or host:port, `[::1]` bracketed, for web and
      loopback; `<scheme>://<authority>` for an app with an authority, and the whole callback without its query for an
      opaque one, round 3). `/oauth/decide`'s `redirect_to` is the callback
      byte for byte, then `?` (or `&` when it has a query) and the parameters.
- [x] **AC16 — Connected apps** (ADR D14). `GET /oauth/grants` (session) answers `{"grants": [...]}`: the caller's
      live grants, newest first, each `{id, client_id, client_name, client_uri|null, redirect_kind, redirect_host,
      created_at, last_used_at|null}`. `DELETE /oauth/grants/{id}` (session) ends one (`revoked_by_user`), committed,
      204; 404 when not the caller's, already ended or malformed. Its access tokens are refused at the next MCP call,
      its refresh token at the next refresh. An MCP access token can do neither.
- [x] **AC17 — refresh reuse grace** (ADR D15, revised in round 3). `MCP_REFRESH_REUSE_GRACE_SECONDS` (default 30; 0
      off). Refreshes of one grant are serialised (found by any token, locked by id, read fresh). The previous
      refresh token, from its client, within the grace of its rotation, the first time, gets a sibling and keeps the
      grant, the rotation's token staying live too; the first of the two used wins and the other is retired; a
      retired token, or a second retry in the same rotation, ends the grant; two refreshes with one token keep the
      grant whichever answer the client keeps; retrying doesn't extend the grace; outside it, reuse ends the grant;
      past 16 retired tokens a retry ends the grant (`refresh_retry_limit`).
- [x] **AC18 — signing-key rotation** (ADR D15). Every access token carries `kid`, the RFC 7638 thumbprint.
      `MCP_SIGNING_KEY_PREVIOUS` (optional, checked when on, not in the repr; round 9: a previous `hs512:` secret or
      the legacy P-256 PEM, AC28) verifies only: tokens it
      signed work while it is set and are refused once it is removed; a `kid` naming no key we hold, naming none, or
      naming the other key is refused.
- [x] **AC19 — against real stores and a real client.** The integration suite drives the whole flow over HTTP against
      real Postgres, Redis and Neo4j (sign-in via `/authChallenge`, registration and a metadata document, consent,
      tokens, `initialize`/`tools/list`/`tools/call` on `brainstorm_profile`, `brainstorm_trust`, `brainstorm_path`,
      `my_preset`, refresh, a grace retry, Connected apps, revocation, sign-out-everywhere). The official MCP
      TypeScript SDK signs in to a running server (discovery, DCR, PKCE) and calls tools
      (`scripts/mcp_sdk_check/`).
- [x] **AC20 — unauthenticated storage is bounded** (round 3, ADR D18). `/oauth/register` per IP per hour
      (`OAUTH_REGISTER_RATE_LIMIT_PER_HOUR`, 600); metadata-document fetches (cache misses) per IP per minute
      (`OAUTH_CLIENT_DOCUMENT_FETCHES_PER_MINUTE`, 30; over it a 429 page with `Retry-After`; a cached document isn't
      counted); past `MCP_MAX_UNUSED_CLIENTS` (50,000) unused registrations, `/oauth/register` answers 503
      `temporarily_unavailable` with `Retry-After`; a client's callbacks are at most 10 and 2,048 characters in all.
      A metadata document is fetched uncompressed only and counted in raw bytes; an address hiding a private IPv4 one
      in IPv6 (NAT64, IPv4-compatible, 6to4, Teredo) is never fetched (ADR D8).
- [x] **AC21 — PostgreSQL out of reach** (round 3, ADR D17). `/oauth/token` and `/mcp` answer 503
      `temporarily_unavailable` with `Retry-After: 5`; no token is minted, a refresh token isn't spent, the server
      keeps serving. Round 4: a pool timeout too (never a 500 with the error's repr), and Redis out of reach at
      `/oauth/token` (fail closed); `/mcp`'s per-person limit fails open; a code that passed every check survives
      the failure and works once.
- [x] **AC22 — what a call costs** (round 4, the audit; ADR D5, D10, D20). `/mcp` checks the JWT and the per-person
      limit before any database read, then reads the grant and the person's account row in one statement (the session
      version from PostgreSQL, not the cache) and ends that transaction before the tool runs; graph tools read neither
      the scores nor the preset again (built-in preset rows cached in-process 60 s), and end their transaction before
      Neo4j. A tool's graph reads carry a 35 s Neo4j transaction timeout; the HTTP routes' don't change.
- [x] **AC23 — MCP 2026-07-28, dual-era** (round 5, ADR D21). A request whose `MCP-Protocol-Version` header names
      2026-07-28, or whose `_meta` names a non-2025 version, is served statelessly as 2026-07-28 with no
      `initialize`: `server/discover` (all four `supportedVersions`, newest first; the capabilities; the instructions
      naming the person's npub, their Relay MCP URL and the House's; `ttlMs`, `cacheScope: "private"`), `tools/list`
      (the tools in a fixed order, `ttlMs`, `cacheScope: "private"`), `tools/call`; every result carries
      `resultType: "complete"` and `_meta` `serverInfo`. Missing `_meta` version or `clientCapabilities` is 400
      `-32602`; an unsupported version 400 `-32022` with `data.supported` and `data.requested`; a version header,
      `Mcp-Method` or (for `tools/call`) `Mcp-Name` missing or not the body's is 400 `-32020` (a base64-sentinel
      `Mcp-Name` decoded first); `initialize`, `ping` and any other method are 404 `-32601`; a notification 202;
      `Mcp-Session-Id` ignored. The JWT, the per-person limit and the grant and session-version check run on every
      modern request, `server/discover` included. Every other request is served as a 2025 one (2025-11-25, 2025-06-18,
      2025-03-26, `initialize` and `ping`; `initialize` never answers 2026-07-28), receiving exactly what ADR D21's
      "What a 2025 client now receives" lists: an unknown version header is `-32022`; from 2025-06-18 `outputSchema`
      and `structuredContent` (AC24); from 2025-11-25 `serverInfo`'s description, website and icons (AC25); in every
      version the 401's `scope` and the Origin check (AC26).
- [x] **AC24 — structured tool output** (round 5, ADR D21). Each of the eleven tools declares an object
      `outputSchema` and answers that object as `structuredContent`, the text staying its JSON, for 2025-06-18,
      2025-11-25 and 2026-07-28; 2025-03-26 (or no version header) gets neither. A tool error has no
      `structuredContent`. Every tool's real answer, in every shape it has, validates against its schema (closed to
      unnamed keys for the test) as JSON Schema 2020-12 and draft-07.
- [x] **AC25 — what the server says about itself** (round 6, ADR D23). `server.json` at the root validates against the
      MCP Registry's 2025-12-11 schema, its description ≤ 100 characters, and ships in the image. `serverInfo`'s
      title and version, and from 2025-11-25 its description, `websiteUrl` and icons, are `server.json`'s (2025-06-18
      and 2025-03-26 unchanged). `GET /mcp/server-card` answers without a token: `application/mcp-server-card+json`,
      valid against the extension's schema, `server.json`'s fields and one `streamable-http` remote at
      `MCP_PUBLIC_URL` with `supportedProtocolVersions` = the four versions; `Cache-Control: public, max-age=3600`, an
      `ETag`, 304 on a matching `If-None-Match`; the extension's CORS headers, `ETag` exposed, the preflight
      answered; `POST` 405, `GET /mcp` unchanged.
- [x] **AC26 — scope and Origin** (round 7, ADR D24). The 401's `WWW-Authenticate` is
      `Bearer resource_metadata="…", scope="brainstorm"` (and `, error="invalid_token"` for a token refused). A request
      to `POST /mcp` (or `GET`/`DELETE /mcp`) with an `Origin` that isn't this deployment's, a loopback one or one in
      `MCP_ALLOWED_ORIGINS` (`*`: any well-formed one), or with `null`, a malformed one or two, is a 403 JSON-RPC error
      with no `id` naming `MCP_ALLOWED_ORIGINS`, `Cache-Control: no-store`, `X-Reason: origin-not-allowed`, before the
      token and the limit, in both eras; no `Origin` passes. A malformed `MCP_ALLOWED_ORIGINS` entry stops the server
      at startup. The server card and the CORS preflight are unchanged.
- [x] **AC27 — the site's `/mcp`** (round 8, ADR D25). `MCP_PUBLIC_URL` defaults to `https://brainstorm.world` (a bare
      origin, the issuer and audience); the endpoint is `<MCP_PUBLIC_URL>/mcp`. The 401's `resource_metadata` is
      `<base>/.well-known/oauth-protected-resource/mcp`, whose `resource` is `<base>/mcp`; both resource indicators are
      still taken. The server card's remote is `<base>/mcp`, so the card is `<endpoint>/server-card`; `server.json`'s
      remote is `https://brainstorm.world/mcp`. Both official SDKs sign in to `<base>/mcp` end to end, ask for that
      resource, and use the tools and the card there.
- [x] **AC28 — HS512 under a dedicated secret** (round 9, ADR D26). `MCP_SIGNING_KEY` is `hs512:` + base64url (no
      padding) of ≥ 64 bytes and tokens are HS512 with `kid` = the RFC 7638 thumbprint of `{"k":…,"kty":"oct"}`; or,
      deprecated, the legacy P-256 PEM, which signs ES256 as before with a startup warning naming the rotation command.
      Anything else is refused at startup naming the setting, never the value (no refusal quotes an input). `MCP_SIGNING_KEY_PREVIOUS`
      is a previous secret or the legacy PEM and never signs. A token is checked only with the algorithm its `kid`'s key
      takes (`none`, HS256, HS512 over the legacy public key: refused). The MCP secret may not be `AUTH_SECRET_KEY`;
      session and MCP tokens are never taken for each other. The migration (PEM current → `--rotate` → `--drop-previous`)
      signs no one out.

## Design (ADR 0001, in brief)

The ADR is the design. In brief:
- **Approach:** the server is its own authorization server (D1): CIMD and public registration (D2), consent at
  Brainstorm-UI's `/connect` with the session token (D3), `at+jwt` access tokens (ES256 until round 9, HS512 under a
  dedicated secret since, D26) and hashed rotating refresh
  tokens (D4) checked against a live grant and the session version on every call (D5), codes and requests in Redis
  spent by GETDEL (D6), strict callbacks (D7), an SSRF-safe document fetch (D8), and a hand-written JSON-RPC router
  over the existing services (D9). Round 2: native apps' private-use schemes with PKCE (D13), the person's
  Connected apps (D14), a refresh retry grace and key rotation by `kid` (D15). Round 5: MCP 2026-07-28 beside the
  2025 versions on the one endpoint, decided per request, and an `outputSchema`/`structuredContent` per tool (D21).
- **Rejected alternative:** HS256 access tokens under `AUTH_SECRET_KEY` (D4 B): kept apart from sessions only by PyJWT's
  default refusal of an `aud` the verifier didn't ask for and by our `typ` check, both of which a refactor can drop;
  a separate key keeps them apart by construction (ES256 then, a dedicated HS512 secret since round 9, D26) (corrected in round 3: round 2 said the verifier "ignores
  `aud`", which isn't so).
- **Blast radius:** ADR § Blast radius. Grep-verified non-consumers: `/.well-known/open-ranking.json` and
  `/.well-known/nostr.json` (other paths), every `verify_token` route (refuses only `at+jwt`, which no session is).
  Consumers of the changed `revoke_sessions` (`grep -rn revoke_sessions app/`): `POST /user/sessions/revoke` and the
  admin's `POST /admin/users/{pubkey}/sessions/revoke`, which now also ends that person's MCP grants (round 3, the J1
  judge; `test_an_admin_revocation_also_ends_the_users_mcp_grants`).
- **Outside the ADR's blast radius, named (the J3 judge):**
  - `.dockerignore` (`scripts/mcp_sdk_check/`, `node_modules/`) and `.gitignore` (`node_modules`): keep the SDK check's
    Node packages out of the image and the repo. Needed by AC19's check, nothing else.
  - `README.md`: the fast-suite note on `MCP_ENABLED` (round 2: following the README literally unmounted the MCP
    under the fast suite) and the paragraph on running the whole integration suite without the one-click checkout
    (plain containers, strfry's `nofiles`, the Scorecard database so nothing skips). The latter is about every
    integration test, not only this story's; it is here because AC19's Checks needed the whole suite green with
    nothing skipped, and those steps are how the round-2 and round-3 runs were made. Kept, so the Checks can be
    re-run; a reviewer who wants it split out can move it to its own doc change.

## Out of scope

As the contract: starting GrapeRank runs, the Assistant's publishing, support writes, profile search (the Events
MCP's), a JWKS endpoint. (Round 1 also left out Connected apps and custom-scheme callbacks; round 2 built both.)

## Edge cases and regression sentinels

Checked items have a handle; the rest are not covered, with a reason.

- [x] **A loopback callback on another port** (Claude Code's document lists port-less loopback callbacks):
      `test_a_loopback_callback_matches_on_any_port_but_not_another_path`. Not derivable from the contract's
      "exact match".
- [x] **A callback registered with a trailing slash, a query or a port is a different callback:**
      `test_a_callback_not_registered_is_never_redirected_to` (4 cases).
- [x] **A redirect_uri given twice** (parameter pollution): `test_a_callback_given_twice_is_refused_on_a_page`.
- [x] **A metadata document behind DNS rebinding:** the fetch connects to the address it checked
      (`test_it_connects_to_the_address_it_checked_with_the_name_as_sni_and_host`), and one private answer among public
      ones refuses the name. Also checked by hand against a local TLS server (Checks).
- [x] **IPv4-mapped IPv6 and link-local with a zone id:** `test_a_name_resolving_to_a_private_address_is_never_fetched`.
- [x] **A registration whose last grant the sweep removes** is removed in the same sweep: found by the integration test
      against Postgres (the first build checked clients before deleting grants);
      `test_the_sweep_deletes_stale_grants_before_unused_clients` holds it in the fast suite.
- [x] **Two refreshes racing with one token, the grace off:** one rotates and the other is reuse,
      `test_two_refreshes_with_one_token_rotate_it_once_without_a_grace` (integration, row lock). With the grace on,
      see the round-3 items below.
- [x] **One app connected twice (two devices)** gets two grants, so one device's refresh never ends the other's:
      ADR D6; `test_the_limit_is_per_person_not_per_grant` connects twice and both tokens stand.
- [x] **A name built to mislead** (bidi override, NUL): `test_registration_cleans_a_name_meant_to_mislead`.
- [x] **The run's webhook password** (`BrainstormRequestInstance.password`) never reaches `my_graperank`:
      `test_my_graperank_never_shows_the_runs_password`.
- [x] **`my_assistant` for someone with no account** doesn't create an Assistant key:
      `test_my_assistant_never_creates_an_assistant`.
- [x] **A client that loses a refresh answer and retries** (round 1 listed this as not covered): within the grace it
      keeps its grant, `test_a_retry_within_the_grace_keeps_the_grant`; the rotation's token stays live beside the
      retry's, `test_a_retry_leaves_the_rotations_token_live_beside_its_own`.
- [x] **A thief racing the client within the grace**: whichever comes back with the token the other's use retired
      ends the grant, `test_the_token_a_sibling_race_retired_ends_the_grant`. Not derivable from AC17's wording.
- [x] **Round 3, security review finding 1 — a thief presenting the previous token twice within the grace** (round 2
      forgot the client's token, so it came back "unknown" and the thief kept the grant):
      `test_a_second_retry_of_one_token_ends_the_grant`,
      `test_a_thief_retrying_twice_cannot_make_the_grant_forget_the_clients_token`,
      `test_a_thief_cycling_retries_cannot_make_the_grant_forget_the_clients_token` (retry, rotate, retry, rotate:
      every retired token is still remembered), `test_a_thief_retrying_twice_ends_the_grant_against_postgres` (I).
- [x] **Round 3, finding 3 — two refreshes with one token, the client keeping either answer** (round 2 ended the grant
      if it kept the first): `test_keeping_either_answer_of_a_duplicate_refresh_keeps_the_grant` (2, serialised);
      the interleaving step by step on a real asyncio lock (B finds the grant while A holds it, then reads A's
      rotation), `test_two_refreshes_interleaved_on_the_lock_keep_the_grant` (2); on real Postgres row locks,
      concurrently, `test_two_refreshes_with_one_token_race_into_a_sibling` (I, 2).
- [x] **A grant whose retries were raced again and again** stays bounded: past 16 retired tokens a retry ends it,
      `test_a_grant_that_retried_too_often_ends_at_the_next_retry`. The cap itself is AC17's; what is not derivable from it is that the retired tokens past the refresh lifetime stop counting toward it.
- [x] **Round 3, finding 2 — a gzip bomb as a metadata document**: never inflated (a decoder that counts calls proves
      it), any `Content-Encoding` but identity refused, `Accept-Encoding: identity` sent:
      `test_a_gzip_bomb_is_never_inflated`, `test_a_compressed_answer_is_refused_unread` (4),
      `test_the_fetch_asks_for_no_compression`, `test_identity_said_out_loud_is_taken`.
- [x] **Round 3, finding 7 — IPv6 addresses that carry a private IPv4 one** (NAT64 of 10.0.0.1 was `is_global`):
      `test_an_ipv6_address_hiding_a_private_one_is_never_fetched` (11), `test_nat64_of_a_public_address_is_public`.
- [x] **Round 3, finding 4 — an anonymously registered `https://evil/x` used as an open redirector**:
      `test_an_authorize_fault_on_a_web_callback_is_a_page_not_a_redirect` (5); loopback and app still go back,
      `test_an_authorize_fault_on_a_loopback_or_app_callback_still_goes_back` (2); the person's Deny still goes back
      to a web callback, `test_a_web_callback_still_gets_the_persons_deny`.
- [x] **Round 3, finding 5 — storage anyone can grow**: `test_registration_is_limited_per_ip_per_hour`,
      `test_metadata_document_fetches_are_limited_per_ip`, `test_a_cached_metadata_document_is_not_counted`,
      `test_registration_stops_with_503_past_the_unused_cap`, `test_a_used_registration_does_not_count_toward_the_cap`,
      `test_registration_refuses_callbacks_over_2kb_in_all`,
      `test_a_metadata_document_with_callbacks_over_2kb_gets_a_page`,
      `test_registrations_no_grant_uses_are_counted_against_postgres` (I).
- [x] **Round 3, finding 6 — schemes that open a browser or an OS handler** (`microsoft-edge:https://evil/`,
      `ms-msdt:`, `search-ms:`, ...): `test_an_app_scheme_outside_the_policy_is_refused` (42),
      `test_an_app_scheme_inside_the_policy_is_taken` (7), `test_the_allow_list_is_a_setting`,
      `test_exact_blocked_names_do_not_refuse_a_longer_reverse_dns_scheme` (3, the reading agreed with Brainstorm-UI),
      and an opaque callback shown whole, `test_an_opaque_app_callback_is_shown_whole` (5).
- [x] **Round 3, finding 8 — the consent request id in the logs**:
      `test_the_request_logger_never_writes_a_consent_request_id`,
      `test_the_access_log_redacts_the_request_id_and_secret_query_values`; seen live in uvicorn's output (Checks).
- [x] **Round 3, J2 — an HS256 `at+jwt` under `AUTH_SECRET_KEY` without `aud`**, which PyJWT's audience default
      doesn't stop: `test_an_hs256_at_jwt_without_aud_is_never_a_session` (3) and its control
      `test_the_same_token_without_the_at_jwt_header_is_a_session`. With the `typ` refusal disabled, these three
      fail and nothing else does (mutation run, Checks).
- [x] **Round 3, J1 — an admin's session revocation** also ends the person's grants:
      `test_an_admin_revocation_also_ends_the_users_mcp_grants`.
- [x] **A callback with a query of its own** (`?tenant=a%20b&flag`): round 1 re-encoded it (`%20` → `+`), so
      `redirect_to` didn't start with the registered callback; `test_decide_appends_to_a_callback_that_already_has_a_query`.
- [x] **Every blocklisted scheme, in both `scheme://` and `scheme:` shapes**, and 53 other refused shapes:
      `test_a_callback_outside_the_rules_is_refused` (96 cases).
- [x] **`[::1]` loopback on any port, shown bracketed:** `test_the_request_names_the_callback_it_will_use`.
- [x] **Grants made before migration `b3f8d2e6a1c4`** get a callback from their registration or document URL:
      checked by hand (Checks, Migration).
- [x] **A test's Redis client, Neo4j driver or session pool bound to another test's event loop** (found by the full
      integration run: `check_compromised` opens `db_session()` on the global engine): the end-to-end test swaps all
      three wherever a module holds them, and swaps back by identity.
- [x] **Round 4, S1 — a connection idle in transaction through the tool:** `test_verify_ends_its_read_transaction_when_it_writes_nothing`
      (a ping that touches nothing still commits), `test_a_graph_tool_ends_its_transaction_before_it_waits_on_neo4j` (4:
      trust, profile, connections, alerts), and on a real pool `test_verify_holds_no_connection_once_it_answers` (I:
      `pool.checkedout() == 0`, no `idle in transaction` in `pg_stat_activity`) and
      `test_a_graph_call_reads_postgres_once_and_holds_no_connection_over_neo4j` (E: 0 connections held when Neo4j is
      called, was 1). AC22 states the rule; the sentinel is that `brainstorm_path`, which reads no SQL after verify, still holds none.
- [x] **Round 4, S2 — a pool timeout at the token endpoint:** `test_a_pool_timeout_at_the_code_exchange_is_a_503_without_internals`,
      `test_a_pool_timeout_at_refresh_is_a_503_and_spends_nothing`, and the code surviving it,
      `test_a_code_a_store_failure_interrupted_still_works_once` (then once only: a second use is `code_reuse`), with
      its control `test_a_failed_exchange_with_a_wrong_verifier_does_not_restore_the_code`.
- [x] **Round 4, S3 — empty optional arguments:** `test_an_empty_cursor_is_the_first_page_with_its_total`,
      `test_an_empty_pubkey_means_the_signed_in_person` (2: `""` and `"   "`, `pubkey` and `from`),
      `test_a_blank_topic_is_no_topic`; control `test_a_blank_required_argument_is_still_refused`.
- [x] **Round 4, S4 — a host outside UTC:** `test_times_are_epoch_seconds_on_a_host_outside_utc` (`TZ=Europe/Berlin`;
      `client_id_issued_at` and a request's `expires_at` were 3600 s early).
- [x] **Round 4, S5 — round trips per call:** `test_a_client_over_its_limit_costs_no_grant_read`,
      `test_a_notification_over_the_limit_is_a_bare_429` (written with the fix: the limit now counts notifications),
      `test_a_graph_call_takes_the_account_from_the_grant_read`, `test_a_graph_call_without_scores_is_refused_from_the_grant_read`,
      `test_builtin_preset_rows_are_read_once_and_forgotten_on_an_admin_change`; I
      `test_the_grant_read_brings_the_account_in_one_statement` (one statement, counted by SQLAlchemy's event),
      `test_a_sign_out_everywhere_is_seen_at_once_whatever_the_cache_says` (a stale cached version no longer lets a
      call through); E's round-trip count (Checks).
- [x] **Round 4, S6 — a TLS context per fetch:** `test_a_metadata_fetch_client_builds_no_tls_context_of_its_own`
      (no CA bundle loaded across three clients; three distinct clients).
- [x] **Round 4, S7 — the unused-registration count:** `test_the_unused_count_reads_only_registrations_the_sweep_has_not_reached`
      (the compiled SQL), `test_mcp_client_created_at_is_indexed`, `test_registration_counts_from_a_day_and_one_sweep_back`;
      I `test_registrations_older_than_the_sweeps_reach_are_not_counted`; timed by hand at 50k/200k (Checks).
- [x] **Round 4, S8 — a ticket number past PostgreSQL's integer:** `test_a_ticket_number_past_int4_is_refused_before_the_database`.
- [x] **Round 4, P1 — Neo4j running on after the deadline:** `test_a_tools_graph_reads_carry_a_server_side_timeout`
      (every read of `brainstorm_trust` reaches the driver as a `Query` with 35 s), its control
      `test_the_http_routes_graph_reads_are_unchanged`, and `test_a_graph_read_neo4j_stopped_is_said_as_too_long`.
- [x] **Round 4, P2 — datetimes:** `test_my_graperank_times_are_utc_with_z` (naive with microseconds, and an aware
      `+01:00`), `test_a_compromised_since_is_utc_with_z`, `test_a_support_threads_times_are_utc_with_z`.
- [x] **Round 4, P3 — the retry budget over a grant's life:** `test_retired_tokens_past_the_refresh_lifetime_free_the_retry_budget`,
      `test_a_retired_token_within_its_lifetime_still_ends_the_grant`; I
      `test_retired_tokens_keep_their_times_and_age_out_against_postgres`; the round-3 bound still holds
      (`test_a_grant_that_retried_too_often_ends_at_the_next_retry`,
      `test_a_thief_cycling_retries_cannot_make_the_grant_forget_the_clients_token`, unchanged and green).
- [x] **Round 4, P4 — Redis out of reach:** `test_redis_down_at_the_code_exchange_is_a_503`,
      `test_redis_down_at_the_refresh_limit_is_a_503`, `test_redis_down_at_the_token_endpoints_ip_limit_is_a_503`
      (fail closed), `test_redis_down_at_the_mcp_limit_lets_the_call_through` (fail open).
- [x] **Round 4, P5 — one address refusing:** `test_the_next_public_address_is_tried_when_one_refuses` (IPv4 then IPv6,
      both with the name as Host and SNI); controls `test_an_answer_that_is_not_a_connect_failure_is_final`,
      `test_one_private_address_still_refuses_the_name_before_any_connect`.
- [x] **Round 4, minor:** `test_revoke_sessions_ends_grants_even_without_an_account_row`;
      `test_the_unused_grant_ender_is_gone` (dead code; `grep -rn end_grants_for_pubkey app/` finds nothing).
- [x] **Round 5 — a 2025 client's own `_meta` (a progress token) doesn't make it modern:**
      `test_a_2025_request_with_other_meta_stays_2025`. A sentinel for AC23's `_meta` rule (a `_meta` without a
      version), not a scenario beyond it.
- [x] **Round 5 — `initialize` asked for 2026-07-28** (a handshake for a version that has none) answers the newest
      2025 one: `test_initialize_never_negotiates_the_stateless_version`.
- [x] **Round 5 — an `Mcp-Name` that is base64 of another name, or a sentinel that doesn't decode:**
      `test_a_tool_call_names_its_tool_in_mcp_name` (4), `test_mcp_name_may_come_base64_encoded`.
- [x] **Round 5 — the header and the `_meta` disagree on the version, either way round:**
      `test_headers_that_do_not_match_the_body_are_a_header_mismatch`,
      `test_an_unsupported_version_lists_the_supported_ones` (`_meta` naming an unknown version without a header).
- [x] **Round 5 — a rate-limited `tools/call` in 2026-07-28 is still a complete result:**
      `test_the_per_person_limit_counts_modern_requests`.
- [x] **Round 5 — every shape of every answer:** `my_graperank` (no account, no run, counts that aren't JSON, a failed
      run), `my_preset` (read, custom, set), `my_support` (list, thread), `my_assistant` (none, map, map unreadable),
      `brainstorm_path` (network, one hop, unreachable), `brainstorm_profile` (compromised, a successor):
      `tests/test_mcp_output_schemas.py`; its teeth, `test_the_check_refuses_what_a_schema_doesnt_say`.
- [x] **Round 6 — `server.json` missing from the image or malformed:** the image check
      `test_server_json_is_at_the_root_and_in_the_image` (`COPY . .`, not in `.dockerignore`) and the schema check
      `test_server_json_is_a_valid_registry_entry`. Not covered by a test: a missing or unparseable file at run time.
      `metadata.py` reads it at import, and `routers/mcp` is imported only when `MCP_ENABLED`, so such a server fails at
      startup, loudly; one with the MCP off never reads it.
- [x] **Round 6 — `serverInfo` past what a version's schema has** (2025-06-18 has `title`, not `description`):
      `test_description_website_and_icons_only_where_the_schema_has_them` (4),
      `test_initialize_gives_the_negotiated_versions_server_info` (3: the negotiated version decides, not the header).
- [x] **Round 6 — `If-None-Match` as a list, weak (`W/`) or `*`:** `test_a_matching_if_none_match_is_304` (4); a
      stale tag gets the card, `test_another_etag_gets_the_card`.
- [x] **Round 6 — a plain `OPTIONS` against a browser's preflight on the card** (the route answers one, the app's CORS
      middleware the other): `test_the_cors_preflight_is_answered`.
- [x] **Round 6 — staging's card names staging** (the remote is `MCP_PUBLIC_URL`, not `server.json`'s production URL):
      `test_the_card_names_this_deployments_url`.
- [x] **Round 6 — `POST` to the card is not the MCP, and `GET /mcp` stays 405:**
      `test_the_card_is_get_only_and_get_mcp_is_unchanged`.
- [x] **Round 7 — an `MCP_PUBLIC_URL` with a path** (an MCP mounted under one) still lets its own origin in (`55a78d2`):
      `test_the_own_origin_is_the_public_urls_scheme_and_host_whatever_its_path`. Defensive only:
      `check_public_origin` (`utils/auth/mcp_keys.py`) refuses such a URL at startup today. Not derivable from AC26.
- [x] **Round 7 — Origin lookalikes and normalization:** case and the default port (`HTTPS://app.example:443`),
      `[::1]` with a port, `localhost.evil.example`, `127.0.0.2`, `ws://localhost`, userinfo, a path, a query, two
      origins in one header, an out-of-range port, non-ASCII, `null`: `test_normalize_origin` (18),
      `test_origin_allowed` (18); the scheme alone makes another origin (`http://` for an `https://` deployment).
- [x] **Round 7 — two `Origin` headers, one of them good:** `test_two_origin_headers_are_refused`.
- [x] **Round 7 — a refused Origin spends no one's budget:** `test_the_origin_is_checked_before_the_limit`.
- [x] **Round 7 — a malformed `MCP_ALLOWED_ORIGINS` entry:** stops the server at startup,
      `test_settings_refuse_a_bad_allowed_origin_when_on`, `test_a_listed_entry_that_is_no_origin_is_refused`.
- [ ] **Not covered (round 7): a browser-based MCP client on a hosted origin** (one that sends `Origin`). None is in
      use against this server yet; the curl probe (Checks, Round 7) and the G tests stand in.
- [ ] **Not covered (round 8): the MCP reached through production's alias `brainstorm.nosfabrica.com` or the API
      hosts' catch-all** (`brainstormserver[-staging].nosfabrica.com/mcp`). The alias isn't routed (brainstorm-k8s);
      through the API hosts a conforming client refuses to sign in, the metadata's `resource` not being the URL it
      connected to. Left open on purpose (ADR D25: it fails closed; closing it means refusing by `Host`). No test: it
      is the client's check and the ingress's routing.
- [x] **Round 8 — a client that asks for the bare origin as its resource still signs in** (D12's second identifier):
      every fast-suite sign-in does it (`tests/mcp_harness.py`'s `authorize` sends `resource` = the bare base), and
      `test_the_mcp_path_metadata_names_the_resource_it_was_built_from` keeps both documents.
- [ ] **Not covered (round 5): hosted clients (Claude, ChatGPT, Cursor) speaking 2026-07-28.** None was checked; the
      official SDK's 2.4.0 client, pinned and `'auto'`, is the stand-in (Checks, Round 5).
- [ ] **Not covered (round 4): `my_assistant` holding its session through relay reads.** Its Treasure Map check
      (`self_map_service.read_assistant_treasure_map`) is shared with the HTTP route and reads the database before and
      after its relay reads; releasing there is that service's change, not the MCP's (ADR Debt). Nor
      `check_compromised`'s own session (two reads, no wait on Neo4j).
- [ ] **Not covered: a client ID metadata document fetched by the official SDK.** The SDK used DCR (it offers a
      metadata document only when the client sets `clientMetadataUrl`, and the fetch needs a public https host). The
      fetch is covered by `tests/test_mcp_client_metadata.py` and the round-1 SNI check; the document's use end to end
      by `test_the_whole_mcp_over_http_against_postgres_redis_and_neo4j` with the fetch stubbed.
- [ ] **Not covered: real MCP clients** (Claude, ChatGPT, Claude Code, Cursor) against staging. Epic step 8; needs the
      deployment. The official TypeScript SDK against a local server is the nearest stand-in (Checks).

## Error paths, one per external dependency

| Dependency | Failure | Handling | Handle |
|---|---|---|---|
| Redis (requests, codes) | down | `/oauth/token`: 503 `temporarily_unavailable` (round 4, ADR D17); `/oauth/authorize` and `/oauth/decide`: 500, as every Redis-backed route; no code or request is half-made (each is one SET/GETDEL) | F `test_redis_down_at_the_code_exchange_is_a_503`; the 500s not covered: shared |
| Redis (document cache, spent-code memory) | write fails | logged, the flow goes on (a reuse then can't end the grant) | not covered: best-effort by design |
| Redis (rate limits) | down | `/oauth/token` per IP and per grant: 503, fail closed; `/mcp` per person: fails open, logged; the other OAuth endpoints: 500, as every limiter here (ADR D17) | F `test_redis_down_at_the_token_endpoints_ip_limit_is_a_503`, `test_redis_down_at_the_refresh_limit_is_a_503`, `test_redis_down_at_the_mcp_limit_lets_the_call_through`; the 500s not covered: shared |
| PostgreSQL | pool exhausted (`pool_timeout`) at `/oauth/token` | 503, never `execute_db_statement`'s 500 with the error's repr; a code that passed its checks is put back (round 4) | F `test_a_pool_timeout_at_the_code_exchange_is_a_503_without_internals`, `test_a_code_a_store_failure_interrupted_still_works_once`, `test_a_pool_timeout_at_refresh_is_a_503_and_spends_nothing` |
| PostgreSQL | down at `/oauth/token` or `/mcp` | 503 `temporarily_unavailable`, `Retry-After: 5`; nothing minted, the refresh token not spent; the server keeps serving (ADR D17) | H `test_the_token_endpoint_answers_503_and_mints_nothing_while_postgres_is_down`, `test_a_refresh_answers_503_while_postgres_is_down`, `test_the_mcp_answers_503_while_postgres_is_down`; live, Postgres stopped (Checks, Round 3) |
| PostgreSQL | down at `/oauth/register`, `/oauth/authorize`, `/oauth/decide`, `/oauth/grants`, `/oauth/revoke` | 500, as every other route; nothing is claimed saved that isn't committed | not covered: a person at a browser page or a one-off call, retried by hand; shared with every DB-backed route |
| PostgreSQL | two refreshes at once | the grant locked by id and read fresh: one rotates; with the grace, the other is the first retry (a sibling), without it a reuse | I `test_two_refreshes_with_one_token_race_into_a_sibling` (2), `test_two_refreshes_with_one_token_rotate_it_once_without_a_grace`; H `test_two_refreshes_interleaved_on_the_lock_keep_the_grant` (2) |
| PostgreSQL | down during the sweep cronjob | logged ("errored"), the loop sleeps its interval and tries again; the process isn't stopped | H `test_the_sweep_logs_a_db_error_and_keeps_going` |
| A client's metadata document | unreachable, slow, too big, redirecting, private, not JSON, not naming itself, compressed, behind an IPv6 form of a private address | an HTML page naming why; nothing redirected | `tests/test_mcp_client_metadata.py` (29 + 19 in round 3), `test_a_metadata_document_that_does_not_stand_gets_a_page` |
| A client's metadata document | one address refuses the connection | the next checked address (round 4, ADR D8) | F `test_the_next_public_address_is_tried_when_one_refuses` |
| Neo4j (graph tools) | slow | Neo4j stops the read at 35 s (round 4, ADR D20) → "took too long"; the 40 s tool deadline behind it | F `test_a_tools_graph_reads_carry_a_server_side_timeout`, `test_a_graph_read_neo4j_stopped_is_said_as_too_long`; `test_a_slow_tool_is_cut_off` |
| Neo4j / services | 500 | tool error without the detail | `test_a_500s_detail_is_never_shown`, `test_an_unexpected_exception_is_a_tool_error` |
| `/shortestPath` repo | timeout (504) | its own sentence | `test_path_only_hops_and_a_timeout` |
| Search relay (merchants) | unavailable | tool error | `test_merchants_when_the_search_relay_is_down` |
| Relays (Treasure Map) | unread (502) | the offer still answers, with the error beside it | `test_my_assistant_keeps_the_offer_when_the_treasure_map_cannot_be_read` |
| Malformed input | JSON-RPC, args, forms | JSON-RPC error, tool error, OAuth error | `tests/test_mcp_protocol.py`, `test_the_token_endpoint_takes_a_form_once_per_field` |
| Malformed input | a 2026-07-28 request without its `_meta`, with headers not the body's, or at an unknown version (round 5) | 400 `-32602` / `-32020` / `-32022` (with the supported versions); nothing reaches the limit or the grant | M `test_without_its_meta_a_modern_request_is_invalid_params` (4), `test_headers_that_do_not_match_the_body_are_a_header_mismatch` (4), `test_an_unsupported_version_lists_the_supported_ones` (3) |
| Malformed input | a callback or grant id | `invalid_redirect_uri` / a page / 404 | N `test_a_callback_outside_the_rules_is_refused`, A `test_a_malformed_or_unknown_id_is_404` |
| PostgreSQL | the disconnect's commit fails | 500, no 204: the grant isn't claimed ended | not covered: shared by every committing route |
| Settings | `MCP_SIGNING_KEY_PREVIOUS` neither an `hs512:` secret nor the legacy P-256 PEM (round 9: and `MCP_SIGNING_KEY` not an `hs512:` secret or that PEM, X `test_anything_else_is_refused_naming_the_setting_never_the_value`) | the server refuses to start, naming the setting | R `test_settings_check_the_previous_key_when_on` |
| Settings | `MCP_ALLOWED_ORIGINS` names something that isn't an origin (round 7) | the server refuses to start, naming the setting and the entry | G `test_settings_refuse_a_bad_allowed_origin_when_on` |
| `server.json` | missing or unparseable at startup (round 6) | the MCP's import fails, so a server with `MCP_ENABLED` doesn't start; off, it is never read | not covered at run time: the image and schema checks guard the file (Edge cases) |

Rounds 5–7 add no external dependency at run time: the server card is built from memory, the Origin check and the
scope are pure. A 2026-07-28 request meets PostgreSQL and Redis on the same code as a 2025 one: `negotiate` runs first,
then the router's one path for the per-person limit (Redis, fails open) and the grant read (PostgreSQL, 503), whatever
the era, so the PostgreSQL-down and Redis-down handles above (H `test_the_mcp_answers_503_while_postgres_is_down`, F
`test_redis_down_at_the_mcp_limit_lets_the_call_through`, both sent as 2025 `ping`s) cover it; no era-specific test.

## AC→handle lines

Files: `O` = `tests/test_mcp_oauth.py`, `C` = `tests/test_mcp_client_metadata.py`, `P` = `tests/test_mcp_protocol.py`,
`T` = `tests/test_mcp_tools.py`, `I` = `tests/integration/test_mcp_oauth_integration.py`; round 2: `N` =
`tests/test_mcp_native_apps.py`, `A` = `tests/test_mcp_connected_apps.py`, `R` = `tests/test_mcp_token_robustness.py`,
`E` = `tests/integration/test_mcp_end_to_end_integration.py`, `S` = `scripts/mcp_sdk_check/check.mjs`; round 3: `H` =
`tests/test_mcp_hardening.py`, `V` = `tests/test_session_revocation.py`; round 4: `F` = `tests/test_mcp_audit_fixes.py`;
round 5: `M` = `tests/test_mcp_modern.py`, `OS` = `tests/test_mcp_output_schemas.py`; round 9: `X` =
`tests/test_mcp_hs512.py`; round 6: `K` =
`tests/test_mcp_server_metadata.py`; round 7: `G` = `tests/test_mcp_origins.py`.

- AC1 → O `test_nothing_is_mounted_while_the_mcp_is_off`, `test_settings_demand_an_hs512_secret_and_an_origin_when_on`
- AC2 → O `test_protected_resource_metadata_names_the_mcp_url_and_its_issuer`,
  `test_the_mcp_path_metadata_names_the_resource_it_was_built_from`, `test_authorization_server_metadata`
- AC3 → O `test_registration_makes_a_public_client_with_no_secret`,
  `test_registration_refuses_a_callback_outside_the_rules` (6), `test_registration_refuses_no_callbacks_and_foreign_grant_types`,
  `test_registration_bodies_that_are_not_json_or_too_big`
- AC4 → C (the 29 round-1 tests; the 19 round-3 C tests are named under AC20); O `test_a_metadata_document_client_is_fetched_once_and_cached`,
  `test_a_metadata_document_that_does_not_stand_gets_a_page` (4), `test_an_unreadable_metadata_document_gets_a_page`
- AC5 → O `test_a_good_request_goes_to_the_consent_page_and_can_be_read`, `test_an_unknown_client_gets_a_page_and_no_redirect`,
  `test_a_callback_not_registered_is_never_redirected_to` (4), `test_a_callback_given_twice_is_refused_on_a_page`,
  `test_other_faults_go_back_to_the_verified_callback` (5), `test_the_resource_may_be_left_out_or_name_either_path` (5),
  `test_a_loopback_callback_matches_on_any_port_but_not_another_path`, `test_an_unknown_or_malformed_request_id_is_404`,
  `test_the_approved_redirect_is_on_the_host_the_consent_page_showed`
- AC6 → O `test_deciding_needs_a_session`, `test_an_mcp_access_token_cannot_decide`,
  `test_approving_mints_a_code_for_the_callback_and_spends_the_request`, `test_denying_sends_access_denied_back_with_the_state`
- AC7 → O `test_the_code_becomes_an_hs512_at_jwt_for_the_person`, `test_a_code_works_once_and_its_reuse_ends_the_grant`,
  `test_a_code_is_bound_and_a_wrong_try_spends_it` (4), `test_a_sign_out_everywhere_between_approval_and_exchange_kills_the_code`,
  `test_the_token_endpoint_takes_a_form_once_per_field`, `test_http_basic_names_the_client_and_must_agree_with_the_form`,
  `test_refresh_rotates_and_a_replaced_token_ends_the_grant`, `test_another_clients_refresh_token_is_refused_and_not_spent`,
  `test_an_idle_refresh_token_ends_the_grant`; I `test_the_whole_flow_against_postgres_and_redis`,
  `test_refresh_rotation_and_reuse_against_postgres`, `test_two_refreshes_with_one_token_rotate_it_once_without_a_grace`;
  H `test_the_token_endpoint_answers_503_and_mints_nothing_while_postgres_is_down`
- AC8 → O `test_revoking_the_refresh_token_ends_the_grant_and_its_access_token`, `test_revoking_with_the_access_token_ends_the_grant`,
  `test_revoking_is_silent_for_unknown_tokens_and_other_clients`, `test_a_sign_out_everywhere_ends_the_grant_at_refresh`,
  `test_a_sign_out_everywhere_ends_the_grant_at_the_next_call`, `test_revoke_sessions_ends_every_grant_in_its_transaction`,
  `test_a_grant_ended_or_handed_to_another_person_is_refused`; I `test_ending_every_grant_of_a_person_and_the_sweep`;
  V `test_an_admin_revocation_also_ends_the_users_mcp_grants`
- AC9 → O `test_a_session_token_is_refused_at_mcp`, `test_an_mcp_token_is_never_a_session`,
  `test_an_hs256_token_shaped_like_an_access_token_is_refused`, `test_tokens_with_another_key_audience_or_an_expiry_are_refused`,
  `test_an_mcp_access_token_cannot_decide`; V `test_an_hs256_at_jwt_without_aud_is_never_a_session` (3),
  `test_the_same_token_without_the_at_jwt_header_is_a_session`
- AC10 → O `test_no_token_is_a_401_naming_the_resource_metadata`, `test_cors_exposes_the_sign_in_challenge_and_protocol_version`;
  P `test_initialize_negotiates_the_version` (5), `test_the_instructions_name_the_person_and_their_relay_url`, `test_the_instructions_hand_out_the_house_view_the_relay_doesnt_know` (D19), `test_ping`,
  `test_notifications_and_responses_get_202_and_no_body`, `test_protocol_faults_are_json_rpc_errors` (5),
  `test_a_body_that_is_not_json_is_a_parse_error`, `test_an_unknown_method_is_method_not_found`,
  `test_an_unsupported_protocol_version_header_is_refused`, `test_a_body_over_the_limit_is_413`, `test_get_and_delete_are_405`
- AC11 → P `test_tools_list_is_the_v1_set_each_annotated_and_closed`, `test_no_tool_reaches_what_is_never_an_mcp_tool`,
  `test_arguments_are_checked_against_the_tools_own_schema` (12), `test_an_events_tool_asked_here_points_to_the_relay_mcp`,
  `test_an_unknown_tool_lists_the_tools`, `test_tools_call_without_a_name_is_invalid_params`; T (all 24)
- AC12 → P `test_over_the_limit_a_call_is_told_how_long_to_wait`, `test_the_limit_is_per_person_not_per_grant`;
  O `test_a_grant_refreshing_in_a_loop_is_held_back_on_its_own`; H `test_registration_is_limited_per_ip_per_hour`
- AC13 → O `test_no_code_or_token_reaches_a_log_line`, `test_the_signing_key_never_shows_in_the_settings_repr`,
  `test_a_good_request_goes_to_the_consent_page_and_can_be_read` (no raw id in Redis),
  `test_approving_mints_a_code_for_the_callback_and_spends_the_request` (no raw code in Redis),
  `test_the_code_becomes_an_hs512_at_jwt_for_the_person` (refresh stored hashed); R
  `test_the_previous_key_never_shows_in_the_settings_repr`; H
  `test_the_request_logger_never_writes_a_consent_request_id`,
  `test_the_access_log_redacts_the_request_id_and_secret_query_values`
- AC14 → N `test_each_kind_of_callback_and_how_it_is_shown` (12), `test_a_callback_outside_the_rules_is_refused` (96),
  `test_non_strings_are_refused`, `test_the_longest_scheme_allowed_is_64_characters`,
  `test_an_app_callback_matches_exactly_and_loopback_on_any_port`, `test_registration_takes_native_app_callbacks` (4),
  `test_registration_refuses_a_dangerous_scheme_or_shape` (11), `test_an_app_callback_not_registered_exactly_gets_a_page` (6),
  `test_pkce_is_still_required_for_an_app`, `test_an_app_code_needs_its_verifier_and_its_exact_callback`,
  `test_a_metadata_document_may_name_app_callbacks`, `test_a_metadata_document_naming_a_blocked_scheme_gets_a_page`;
  H `test_an_app_scheme_outside_the_policy_is_refused` (42), `test_an_app_scheme_inside_the_policy_is_taken` (7),
  `test_the_allow_list_is_a_setting`, `test_exact_blocked_names_do_not_refuse_a_longer_reverse_dns_scheme` (3)
- AC15 → N `test_an_app_callback_is_shown_with_its_kind_and_exact_uri`, `test_the_request_names_the_callback_it_will_use` (4),
  `test_params_follow_the_callback_byte_for_byte`, `test_decide_appends_to_a_callback_that_already_has_a_query`,
  `test_an_app_denial_and_a_refusal_go_back_to_the_app`; E (both kinds); H
  `test_an_opaque_app_callback_is_shown_whole` (5)
- AC5 (round 3) → H `test_an_authorize_fault_on_a_web_callback_is_a_page_not_a_redirect` (5),
  `test_an_authorize_fault_on_a_loopback_or_app_callback_still_goes_back` (2), `test_a_web_callback_still_gets_the_persons_deny`
- AC16 → A (all 13); I `test_connected_apps_against_postgres`; E `test_the_whole_mcp_over_http_against_postgres_redis_and_neo4j`
  (mint → call → disconnect → call refused → refresh refused, over HTTP); S
- AC17 → R `test_the_default_grace_is_30_seconds`, `test_a_retry_within_the_grace_keeps_the_grant`,
  `test_a_retry_leaves_the_rotations_token_live_beside_its_own`, `test_a_retry_does_not_extend_the_grace`,
  `test_reuse_after_the_grace_ends_the_grant`, `test_the_token_a_sibling_race_retired_ends_the_grant`,
  `test_a_grant_that_retried_too_often_ends_at_the_next_retry`,
  `test_a_grace_of_zero_makes_any_reuse_end_the_grant`, `test_another_client_retrying_is_refused_and_ends_nothing`,
  `test_a_retry_on_an_ended_grant_is_refused`, `test_revoking_with_a_retired_token_ends_the_grant`; H
  `test_a_second_retry_of_one_token_ends_the_grant`,
  `test_a_thief_retrying_twice_cannot_make_the_grant_forget_the_clients_token`,
  `test_a_thief_cycling_retries_cannot_make_the_grant_forget_the_clients_token`,
  `test_keeping_either_answer_of_a_duplicate_refresh_keeps_the_grant` (2),
  `test_two_refreshes_interleaved_on_the_lock_keep_the_grant` (2); I
  `test_two_refreshes_with_one_token_race_into_a_sibling` (2), `test_a_thief_retrying_twice_ends_the_grant_against_postgres`,
  `test_the_reuse_grace_against_postgres`; E; S. (Round 2's two R tests "retrying again in the same grace still works" and "the token a
  retry superseded ends the grant" asserted the behaviour the review found unsafe; they were removed, replaced by the
  H tests and `test_a_retry_leaves_the_rotations_token_live_beside_its_own` /
  `test_the_token_a_sibling_race_retired_ends_the_grant`.)
- AC18 → R `test_every_token_names_its_key_by_rfc7638_thumbprint`, `test_a_rotated_key_keeps_old_tokens_while_previous_is_set`,
  `test_an_unknown_missing_or_mismatched_kid_is_refused`, `test_settings_check_the_previous_key_when_on`; by hand
  against a running server (Checks)
- AC19 → E `test_the_whole_mcp_over_http_against_postgres_redis_and_neo4j`,
  `test_a_sign_out_everywhere_ends_every_connected_app`; S
- AC20 → H `test_registration_is_limited_per_ip_per_hour`, `test_registration_default_leaves_room_for_an_app_on_shared_egress`, `test_metadata_document_fetches_are_limited_per_ip`,
  `test_a_cached_metadata_document_is_not_counted`, `test_registration_stops_with_503_past_the_unused_cap`,
  `test_a_used_registration_does_not_count_toward_the_cap`, `test_registration_refuses_callbacks_over_2kb_in_all`,
  `test_a_metadata_document_with_callbacks_over_2kb_gets_a_page`; C `test_the_fetch_asks_for_no_compression`,
  `test_a_compressed_answer_is_refused_unread` (4), `test_a_gzip_bomb_is_never_inflated`,
  `test_identity_said_out_loud_is_taken`, `test_an_ipv6_address_hiding_a_private_one_is_never_fetched` (11),
  `test_nat64_of_a_public_address_is_public`; I `test_registrations_no_grant_uses_are_counted_against_postgres`
- AC21 → H `test_the_token_endpoint_answers_503_and_mints_nothing_while_postgres_is_down`,
  `test_a_refresh_answers_503_while_postgres_is_down`, `test_the_mcp_answers_503_while_postgres_is_down`,
  `test_the_sweep_logs_a_db_error_and_keeps_going`; live (Checks, Round 3); round 4: F
  `test_a_pool_timeout_at_the_code_exchange_is_a_503_without_internals`,
  `test_a_code_a_store_failure_interrupted_still_works_once`, `test_a_failed_exchange_with_a_wrong_verifier_does_not_restore_the_code`,
  `test_a_pool_timeout_at_refresh_is_a_503_and_spends_nothing`, `test_redis_down_at_the_code_exchange_is_a_503`,
  `test_redis_down_at_the_refresh_limit_is_a_503`, `test_redis_down_at_the_token_endpoints_ip_limit_is_a_503`,
  `test_redis_down_at_the_mcp_limit_lets_the_call_through`
- AC22 → F `test_verify_ends_its_read_transaction_when_it_writes_nothing`,
  `test_a_graph_tool_ends_its_transaction_before_it_waits_on_neo4j` (4), `test_a_client_over_its_limit_costs_no_grant_read`,
  `test_a_notification_over_the_limit_is_a_bare_429`,
  `test_a_graph_call_takes_the_account_from_the_grant_read`, `test_a_graph_call_without_scores_is_refused_from_the_grant_read`,
  `test_builtin_preset_rows_are_read_once_and_forgotten_on_an_admin_change`,
  `test_a_tools_graph_reads_carry_a_server_side_timeout`, `test_the_http_routes_graph_reads_are_unchanged`,
  `test_a_graph_read_neo4j_stopped_is_said_as_too_long`; I `test_verify_holds_no_connection_once_it_answers`,
  `test_the_grant_read_brings_the_account_in_one_statement`,
  `test_a_sign_out_everywhere_is_seen_at_once_whatever_the_cache_says`; E
  `test_a_graph_call_reads_postgres_once_and_holds_no_connection_over_neo4j`
- Round 4, under earlier ACs: AC4 → F `test_a_metadata_fetch_client_builds_no_tls_context_of_its_own`,
  `test_the_next_public_address_is_tried_when_one_refuses`, `test_an_answer_that_is_not_a_connect_failure_is_final`,
  `test_one_private_address_still_refuses_the_name_before_any_connect`; AC3/AC5 → F
  `test_times_are_epoch_seconds_on_a_host_outside_utc`; AC8 → F
  `test_revoke_sessions_ends_grants_even_without_an_account_row`; AC11 → F
  `test_an_empty_cursor_is_the_first_page_with_its_total`, `test_an_empty_pubkey_means_the_signed_in_person` (2),
  `test_a_blank_topic_is_no_topic`, `test_a_blank_required_argument_is_still_refused`,
  `test_a_ticket_number_past_int4_is_refused_before_the_database`, `test_my_graperank_times_are_utc_with_z`,
  `test_a_compromised_since_is_utc_with_z`, `test_a_support_threads_times_are_utc_with_z`; AC17 → F
  `test_retired_tokens_past_the_refresh_lifetime_free_the_retry_budget`,
  `test_a_retired_token_within_its_lifetime_still_ends_the_grant`; I
  `test_retired_tokens_keep_their_times_and_age_out_against_postgres`; AC20 → F
  `test_the_unused_count_reads_only_registrations_the_sweep_has_not_reached`, `test_mcp_client_created_at_is_indexed`,
  `test_registration_counts_from_a_day_and_one_sweep_back`; I
  `test_registrations_older_than_the_sweeps_reach_are_not_counted`; minor → F `test_the_unused_grant_ender_is_gone`
- AC23 → M `test_server_discover_says_versions_capabilities_and_the_instructions`, `test_tools_list_without_initialize`,
  `test_tools_call_answers_structured_content`, `test_a_tool_error_is_still_a_result`,
  `test_mcp_name_may_come_base64_encoded`, `test_a_method_2026_07_28_does_not_have_is_404` (3),
  `test_a_notification_is_202`, `test_a_session_id_is_ignored_and_none_is_minted`,
  `test_without_its_meta_a_modern_request_is_invalid_params` (4),
  `test_headers_that_do_not_match_the_body_are_a_header_mismatch` (4), `test_a_tool_call_names_its_tool_in_mcp_name`
  (4), `test_an_unsupported_version_lists_the_supported_ones` (3), `test_server_discover_needs_the_token`,
  `test_signing_out_everywhere_ends_a_modern_client_too`, `test_the_per_person_limit_counts_modern_requests`,
  `test_a_2025_client_gets_what_it_always_got` (4), `test_initialize_never_negotiates_the_stateless_version`,
  `test_a_2025_request_with_other_meta_stays_2025`; P `test_an_unsupported_protocol_version_header_is_refused`; S
  (the 2026-07-28 half)
- AC24 → OS `test_brainstorm_trust`, `test_brainstorm_profile` (3), `test_brainstorm_connections` (2),
  `test_brainstorm_path` (3), `test_brainstorm_alerts`, `test_brainstorm_merchants` (2), `test_my_graperank` (5),
  `test_my_preset` (3), `test_my_subscription` (2), `test_my_support`, `test_my_assistant` (3),
  `test_every_tool_declares_an_object_output_schema`, `test_every_tool_has_its_test_here`,
  `test_2025_03_26_has_no_structured_output`, `test_a_tool_error_has_no_structured_content`,
  `test_the_check_refuses_what_a_schema_doesnt_say`; M `test_a_2025_client_gets_what_it_always_got`; S (both SDKs
  validate every `structuredContent` against its `outputSchema`)

- AC25 → K `test_server_json_is_a_valid_registry_entry`, `test_server_json_is_at_the_root_and_in_the_image`,
  `test_server_info_reads_server_json`, `test_description_website_and_icons_only_where_the_schema_has_them` (4),
  `test_initialize_gives_the_negotiated_versions_server_info` (3), `test_server_discover_gives_the_described_server_info`,
  `test_the_card_needs_no_token_and_says_what_server_json_says`, `test_the_card_names_this_deployments_url`,
  `test_the_card_is_valid_against_the_extensions_schema`, `test_the_card_carries_cors_and_caching`,
  `test_a_matching_if_none_match_is_304` (4), `test_another_etag_gets_the_card`, `test_the_cors_preflight_is_answered`,
  `test_the_card_is_get_only_and_get_mcp_is_unchanged`, `test_the_card_is_built_once`; S (the 2026-07-28 half)
- Round 6, the rename (D22) → P `test_the_instructions_name_the_person_and_their_relay_url`,
  `test_an_events_tool_asked_here_points_to_the_relay_mcp`; M `test_server_discover_says_versions_capabilities_and_the_instructions`
- AC26 → O `test_no_token_is_a_401_naming_the_resource_metadata`, `test_an_invalid_token_is_a_401_naming_the_scope_too`;
  E `test_the_whole_mcp_over_http_against_postgres_redis_and_neo4j` (the challenge); G `test_normalize_origin` (18),
  `test_origin_allowed` (18), `test_a_listed_entry_that_is_no_origin_is_refused`,
  `test_settings_refuse_a_bad_allowed_origin_when_on`, `test_allowed_origins_reach_the_mcp_in_both_eras` (5),
  `test_other_origins_are_403_with_a_token_or_without` (5), `test_two_origin_headers_are_refused`,
  `test_a_listed_origin_and_the_wildcard`, `test_the_origin_is_checked_before_the_limit`,
  `test_get_and_delete_on_mcp_check_the_origin_too`, `test_the_server_card_and_the_preflight_are_unaffected`,
  `test_a_refusal_logs_the_origin_but_never_the_token`,
  `test_the_own_origin_is_the_public_urls_scheme_and_host_whatever_its_path` (`55a78d2`)

- AC27 → O `test_the_401_points_at_the_metadata_of_the_endpoint_clients_connect_to`,
  `test_the_default_public_url_is_the_sites_origin`, `test_no_token_is_a_401_naming_the_resource_metadata`,
  `test_an_invalid_token_is_a_401_naming_the_scope_too` (both now name the `/mcp` document); K
  `test_the_card_is_at_its_remotes_url_plus_server_card`, `test_server_json_names_the_production_endpoint`,
  `test_the_card_needs_no_token_and_says_what_server_json_says`, `test_the_card_names_this_deployments_url` (remotes at
  `<base>/mcp`); E `test_the_whole_mcp_over_http_against_postgres_redis_and_neo4j` (the challenge); S (both SDKs connect
  to `<base>/mcp`, the challenge's metadata URL and the card's remote checked against it)
- AC28 → X `test_the_secret_is_hs512_colon_base64url_of_64_bytes`,
  `test_anything_else_is_refused_naming_the_setting_never_the_value` (8), `test_settings_refuse_a_bad_key_at_startup_without_quoting_it`,
  `test_a_pem_on_another_curve_is_refused_as_either_key`, `test_the_mcp_secret_is_never_the_session_secret`,
  `test_the_legacy_warning_is_the_runbooks_command`, `test_the_kid_is_the_rfc7638_thumbprint_of_the_oct_jwk`,
  `test_the_legacy_kid_is_the_ec_thumbprint_it_always_had`, `test_tokens_are_hs512_with_typ_and_kid`,
  `test_a_token_whose_algorithm_is_not_its_kids_is_refused`, `test_an_mcp_token_is_never_a_session`,
  `test_a_session_token_is_never_an_mcp_token`, `test_an_at_jwt_under_the_session_secret_is_neither` (2),
  `test_the_migration_from_the_p256_key_signs_no_one_out`, `test_a_rotation_from_one_hs512_secret_to_the_next`; O
  `test_the_code_becomes_an_hs512_at_jwt_for_the_person`, `test_tokens_with_another_key_audience_or_an_expiry_are_refused`,
  `test_settings_demand_an_hs512_secret_and_an_origin_when_on`, `test_the_signing_key_never_shows_in_the_settings_repr`;
  R `test_every_token_names_its_key_by_rfc7638_thumbprint`, `test_a_rotated_key_keeps_old_tokens_while_previous_is_set`,
  `test_an_unknown_missing_or_mismatched_kid_is_refused`, `test_settings_check_the_previous_key_when_on`; V
  `test_an_hs256_at_jwt_without_aud_is_never_a_session` (unchanged, still green); S (all three key stages)

**Round 9 audit (2026-12-04).** An audit of this round's PR found four minor issues, all fixed:
the PREVIOUS key is now refused when it is the session key too
(`test_the_previous_key_is_never_the_session_secret_either`); `signing_key`/`previous_key` are cached
by value, not rebuilt per request (about 4 µs, plus 11 µs for a legacy PEM previous key;
`test_a_key_is_built_once_per_setting_value`); minting with the legacy P-256 key repeats the
warning at most hourly, so a rotation never done stays in the logs
(`test_signing_with_the_legacy_key_warns_again_at_most_hourly`); and brainstorm-k8s's seal script
accepts any secret of 64 bytes or more, as this server does. Gate after the fixes: 2960 passed.

## Checks

Run on 2026-12-03, Python 3.12.3 (CI's
version; Dockerfile `python:3.12`), poetry env from `poetry.lock`.

| Stage | Command | Exit | Result |
|---|---|---|---|
| Baseline (before any change) | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all` | 0 | 2100 passed, 255 deselected; mypy clean (223 files) |
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all`, foreground, exit by brace-redirect | 0 | black, isort, flake8 clean; mypy clean (234 files); 2266 passed, 259 deselected (the integration suite, 4 of them this story's), none skipped |
| Migration | `alembic upgrade head`, `alembic check`, `downgrade -1`, `upgrade head` on a local PostgreSQL 16 | 0 | `alembic check` reports only the two documented orphaned columns (`alembic/CLAUDE.md`) |
| Integration | `pytest tests/integration/test_mcp_oauth_integration.py` on local PostgreSQL 16 + Redis | 0 | 4 passed (the first run caught the sweep-order bug) |
| SNI pinning, by hand | a local TLS server for `app.example` on 127.0.0.1, the private-address check bypassed | — | fetched with SNI and Host `app.example`, certificate verified; another name's certificate refused |

### Round 2 (2026-12-03, Python 3.12.3, Node 24.23.0)

The stores ran as plain containers (`postgres:16`, `redis:7`, `neo4j:5` with bolt on 7688, `ghcr.io/hoytech/strfry` on
7778 with `nofiles = 0`; README § How to run the tests), with a second database `scorecard` so no integration test
skipped. `.env` from `env.example` per the README (no Flash keys, no `MCP_ENABLED`, Neo4j on 7688, strfry on 7778).

| Stage | Command | Exit | Result |
|---|---|---|---|
| Integration baseline (round 1's code) | `SCORECARD_DB_URL=… USER_IDS_ENABLED=true poetry run pytest -m integration` | 0 | 259 passed, 0 skipped (without the Scorecard database: 172 passed, 87 skipped) |
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all`, foreground, exit by brace-redirect | 0 | black, isort, flake8 clean; mypy clean (235 files); 2436 passed, 264 deselected, none skipped (round 1: 2266 / 259) |
| Migration | `alembic upgrade head`; `alembic check`; `downgrade -1`; `upgrade head` | 0 / 255 / 0 / 0 | `alembic check` reports only the two documented orphaned columns. Backfill by hand: a registered client's grant got its first callback and `client_uri`, a document client's grant its document URL |
| Integration, whole suite | `SCORECARD_DB_URL=… USER_IDS_ENABLED=true poetry run pytest -m integration` | 0 | 264 passed, 0 skipped (7 in `I`, 2 in `E`). The first run failed `E` once (the global session pool bound to another test's loop) and skipped `test_backfill_user_ids_integration.py` (the graph held the SDK check's seed); both fixed, see Edge cases |
| Official SDK interop | `MCP_ENABLED=true MCP_PUBLIC_URL=http://localhost:8765 uvicorn app.api:app --port 8765`, then `cd scripts/mcp_sdk_check && npm install && SEED_LOCAL=1 MCP_URL=http://localhost:8765/mcp node check.mjs` | 0 | 67 checks passed with `@modelcontextprotocol/sdk` 1.32.2: the 401's `resource_metadata`, both protected-resource documents and the authorization-server document field by field (RFC 9728 § 2/3.3, RFC 8414 § 2/3.3, RFC 9207) and parsed by the SDK; DCR, PKCE, consent through `/oauth/requests` + `/oauth/decide` with a session from `/authChallenge`, the code exchange; `initialize` (2025-11-25), 11 tools, six `tools/call`s with the seeded graph's numbers (rank 90/40, a 2-hop path); the SDK's own refresh after a refused token; a grace retry; Connected apps list + disconnect → 401 |
| Key rotation, live | token minted; server restarted with a new `MCP_SIGNING_KEY` and the old one as `MCP_SIGNING_KEY_PREVIOUS`; then without PREVIOUS | — | old token 200 with PREVIOUS, 401 without; the new key's token 200; `kid`s differ |
| CORS preflight | `OPTIONS /oauth/grants/{id}` from `http://localhost:3000`, `DELETE` with `authorization` | — | 200, `access-control-allow-methods` includes DELETE |

What the SDK revealed: nothing in the OAuth or MCP exchange failed. The one failure was the script's own: after
seeding (about 5 s of `docker exec`) Node's fetch reused a keep-alive socket uvicorn was closing ("other side
closed"); the script now waits out the idle timeout after seeding. Behind the ingress the client never talks to
uvicorn directly, so this isn't a production path. What round 2 found and fixed elsewhere: `redirect_to` re-encoded a
callback's own query (AC15); following the README literally (`cp env.example .env`) put `MCP_ENABLED=false` in `.env`,
which unmounted the MCP under the fast suite (36 errors in `P` alone); `env.example` now leaves it commented and the
README says so.

### Round 3 (2026-12-03, Python 3.12.3, Node 24.23.0)

Same stores as round 2 (plain containers `postgres:16`, `redis:7`, `neo4j:5` on 7688, strfry on 7778 with
`nofiles = 0`, a `scorecard` database), `.env` from `env.example` per the README.

| Stage | Command | Exit | Result |
|---|---|---|---|
| Proof first (round 2's code) | the round-3 tests (`H`, the new `C` and `V` tests) run in a worktree of round 2's commit `36d78f7`, with its own harness | 1 | 80 failed, 67 passed. Every code finding's tests failed: findings 1/3 (second retry, thief erasing the client's token, keeping the rotation's answer), 2 (identity asked, compressed refused, the bomb inflated), 4 (5 web faults redirected), 5 (register limit, fetch limit, unused cap, 2 KB), 6 (40 of 42 schemes accepted; opaque `redirect_host`), 7 (5 NAT64/IPv4-compatible addresses fetched), 8 (the id in the request log; no access-log filter), J2's 503 paths. Passing there, as they should: controls (loopback/app faults still go back, allowed schemes, the Deny, a cached document, already-refused IPv6 forms) and the tests of behaviour round 2 already had (J1 admin revocation, J2 sweep error path, J2 `at+jwt` refusal: proved by mutation below) |
| Mutation (J2) | `decrypt_jwt_token`'s `at+jwt` refusal disabled; every MCP and session test file run | 1 | exactly 3 failed: `test_an_hs256_at_jwt_without_aud_is_never_a_session` (3); the other 437 passed, as the judge found (refusal restored after) |
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all`, foreground, exit by brace-redirect | 0 | black, isort, flake8 clean; mypy clean (236 files); 2598 passed, 267 deselected, none skipped (round 2: 2436 / 264) |
| Gate, after `ffb7151` (register limit default 10 → 600 an hour; its floor pinned by `test_registration_default_leaves_room_for_an_app_on_shared_egress`) | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all`, foreground, exit by brace-redirect | 0 | black, isort, flake8 clean; mypy clean (236 files); 2599 passed, 267 deselected, none skipped |
| Migration | `alembic upgrade head`; `downgrade -1`; `upgrade head`; `alembic check`; single head `c7a1e5f3b902` | 0 / 0 / 0 / 255 | `alembic check` reports only the two documented orphaned columns. By hand: a grant with `superseded_refresh_hash` gets it in `retired_refresh_hashes` on upgrade, and back on downgrade |
| Integration, whole suite | `SCORECARD_DB_URL=… USER_IDS_ENABLED=true poetry run pytest -m integration` | 0 | 267 passed, 0 skipped (12 in `I`+`E`). A second run on the same `scorecard` database failed `test_reconcile_stops_when_an_id_went_to_another_pubkey` (user ids, not this story: it leaves an id 7000 that its next run collides with); on a freshly migrated `scorecard` database, 267 passed |
| Official SDK interop | the round-2 command, `npm ci` from the new `package-lock.json`, `POSTGRES_CONTAINER`/`NEO4J_CONTAINER` naming the stores | 0 | 67 checks passed (grace retry included: one retry is still taken) |
| PostgreSQL down, live | uvicorn with the MCP on; a live grant; `docker stop` of the Postgres container; `POST /oauth/token` (refresh) and `POST /mcp`; `docker start`; both again | — | both `503` `temporarily_unavailable`, `Retry-After: 5`, `/health` 200 throughout, no traceback; after the restart `/mcp` 200 and the same refresh token rotates (it wasn't spent) |
| Log redaction, live | the SDK run's server output | — | `path=/oauth/requests/[redacted]` (request logger) and `"GET /oauth/requests/[redacted] HTTP/1.1"` (uvicorn's access log) |

### End to end, both MCPs together (2026-12-03, Python 3.12.3, Node 24.23.0)

The first run of every piece at once, wired as production wires them: Vespa `8.733.3` (brainstorm-k8s'
`charts/vespa-relay` pin, 6 GB) with the store's package deployed by a writable vespa-relay, 66,132 events read off
`wss://search.brainstorm.world` through the House's lens (kinds 0, 1, 7, 1111, 1985, 30023, 30402, 39998/39999, the
House's 10040 and 8,651 of its rank service's 30382 cards) published into it; a `RELAY_READ_ONLY` Events MCP relay
with the chart's `mcp:` values behind an nginx stand-in for the ingress (`/mcp` → it, `/` → the writable relay,
`MCP_TRUSTED_PROXY_HOPS=1`); this server (`MCP_EVENTS_URL` that relay, `SEARCH_RELAY_URL` the writable one) on the
plain containers above, Neo4j seeded around a throwaway user whose own 10040 names the House's rank service;
Brainstorm-UI on vite. Drivers: the session's scratchpad `e2e/`.

| Stage | How | Result |
|---|---|---|
| A: this MCP, official SDK 1.32.2 + Chromium | the SDK's authorize URL opened in Playwright → `/connect` → the UI's own nsec login → Allow → the SDK's loopback callback; 11 tools; refresh; Settings › Connected apps Disconnect; Deny; `cursor://` and `com.example.app:/cb` apps (DCR); a framed `/connect` | 81 checks passed. Every graph answer ranked through the user (95/90/25/85 from the seeded influences), the instructions name `<events>/mcp/<npub>`; Disconnect → `InvalidGrantError` on the next call, refresh `invalid_grant`, `/mcp` 401; an app's Deny opens nothing, its Allow hands off a code that exchanges; framed → `connect-framed`, and under the UI's own nginx.conf the browser refuses the frame |
| B: the Events MCP | the same SDK, no sign-in | 74 checks passed after one fix there: an empty answer through an npub with no 10040 said nothing (vespa-relay `41fde2746`) |
| C: integration suite | `pytest -m integration`, then with `SCORECARD_DB_URL` + `USER_IDS_ENABLED=true` | 180 passed, 87 skipped; then 267 passed, 0 skipped. README's "57 tests skip" was wrong (87: 48 + 12 + 7 + 6 + 5 + 5 + 4 by file); fixed |
| C: SDK check | `SEED_LOCAL=1 POSTGRES_CONTAINER=… NEO4J_CONTAINER=… node check.mjs` | 67 checks passed |
| C: PostgreSQL down, live | `docker stop` under a live grant | `/oauth/token` and `/mcp` 503 `temporarily_unavailable`, `Retry-After: 5`, no traceback, `/health` 200; after `docker start` 200 and the same refresh token rotates |

Nothing in this server's MCP or OAuth failed. Seen and left: `POST /user/assistantProfile` (called by the UI after
sign-in) answers 500 with a traceback when no public relay is reachable, as in this sandbox; not the MCP's.

### Round 4 (2026-12-03, Python 3.12.3): the correctness/performance audit

Stores as plain containers (`postgres:16`, `redis:7`, `neo4j:5` with bolt on 7688, `ghcr.io/hoytech/strfry` on 7778
with `nofiles = 0`, a `scorecard` database), `.env` from `env.example` per the README.

| Stage | Command | Exit | Result |
|---|---|---|---|
| Baseline (round 3's code, `1598d65`) | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all`, foreground, brace-redirect | 0 | 2712 passed, 275 deselected; mypy clean |
| Proof first, fast (round 3's code + the new tests, commit `7457227`) | `pytest tests/test_mcp_audit_fixes.py` | 1 | 36 failed, 5 passed (of 41; a 42nd, `test_a_notification_over_the_limit_is_a_bare_429`, was written with the S5 fix, for the behaviour it adds). Every finding's tests failed for the finding's reason: S1 (no commit after a read-only verify; `['sql','sql','neo4j']` with no commit between, ×4 tools), S2 (`QueuePool … timed out` came out of the token endpoint as `execute_db_statement`'s 500, ×3), S3 (`'' is None`; "pubkey is not an npub … ''" ×2; "requires a topic"), S4 (3600.49 s off under `TZ=Europe/Berlin`), S5 (one grant read while over the limit; no `McpAccount`; no preset cache), S6 (`[1, 1, 1]` CA loads for three clients), S7 (no `created_after`; no index; the count called without a bound), S8 (the ticket accepted), P1 (`str` reads, no `Query`; a Neo4j timeout said as "try again in a minute"), P2 (`'2026-12-03 10:00:00.123456'`, `'… .000005+00:00'`, `'….000999'`), P3 (16 old retired tokens kept and the retry refused; no `retired_refresh_times`), P4 (`redis.exceptions.ConnectionError` raised out of the endpoint, ×4), P5 (`could not be fetched` after one refused address), minor (no grants ended without an account row; `end_grants_for_pubkey` present). The 5 passing are the controls (a wrong verifier doesn't restore a code; a blank required argument is refused; HTTP reads unchanged; a non-connect failure is final; one private address refuses the name) |
| Proof first, integration (same commit) | `pytest -m integration tests/integration/test_mcp_oauth_integration.py tests/integration/test_mcp_end_to_end_integration.py` | 1 | 7 failed, 11 passed: `pool.checkedout() == 1` after verify (S1); a stale cached version let the call through (S5); `McpCaller` has no `account` (S5); the count takes no bound (S7, ×2, one of them the existing test, whose call now names its bound); no `retired_refresh_times` (P3); the E2E count `6 == 3` (S1/S5). The other 11 (round 3's) passed |
| Round trips per call, measured | `test_a_graph_call_reads_postgres_once_and_holds_no_connection_over_neo4j -s` (HTTP, a real pool with pre-ping, warm caches) | — | **Before** (round 3): `brainstorm_profile` 6 PostgreSQL statements (grant; scores; preset; preset row; the compromised-key check's 2), 2 pool checkouts, 4 Redis commands (session-version GET + the overview's 3 SCARD), 1 limiter INCR, **1 connection held while Neo4j ran**; `brainstorm_path` 1 statement, 1 checkout, 1 Redis GET, 1 INCR, 1 held. (With a cold session-version cache, one statement more each.) **After**: `brainstorm_profile` 3 statements (the grant+account read; the compromised-key check's 2 on its own session), 2 checkouts, 3 Redis (the SCARDs), 1 INCR, **0 held**; `brainstorm_path` 1 statement, 1 checkout, 0 Redis, 1 INCR, **0 held**. Each checkout is one pre-ping round trip in production (`pool_pre_ping`). Over the limit: 1 INCR, no statement (was 1 statement) |
| S7, timed by hand | 50,000 `mcp_client` (created over 90 days), 200,000 `mcp_grant` over 40,000 of them, `ANALYZE`, `EXPLAIN ANALYZE` ×4 each, PostgreSQL 16 | — | old count: 46–65 ms (parallel hash anti-join over every client); new: 7–15 ms (`ix_mcp_client_created_at` range, ~700 rows, nested-loop anti-join) |
| Migration | `alembic upgrade head`; `downgrade -1`; `upgrade head`; `alembic check`; `alembic heads` | 0 / 0 / 0 / 255 / 0 | single head `d2c4f6a8b1e3`; `alembic check` reports only the two documented orphaned columns. By hand: a grant with two retired tokens and `refresh_rotated_at` 2026-11-01 10:00 got both dated so; one with none got `{}` |
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all`, foreground, brace-redirect | 0 | black, isort, flake8 clean; mypy clean (242 files); 2754 passed, 281 deselected, none skipped, 11 warnings (as the baseline). Run without `.env`, as CI |
| Integration, the MCP's | `pytest -m integration tests/integration/test_mcp_oauth_integration.py tests/integration/test_mcp_end_to_end_integration.py` | 0 | 18 passed (12 + 6 new), 0 skipped |
| Integration, whole suite | `SCORECARD_DB_URL=… USER_IDS_ENABLED=true pytest -m integration -rs`, fresh `scorecard` database and empty graph each run | 1 | 280 passed, 1 failed, 0 skipped. The failure, `test_login_user_id_integration.py::test_login_makes_the_id_once_and_keeps_it` ("Event loop is closed": a pooled connection the TestClient's loop left, pinged from `asyncio.run`), fails the same way on round 3's code in this environment (a worktree of `1598d65`, same stores: 274 passed, that 1 failed), so it isn't this round's; not touched. The first run here also failed `test_the_connection_lists_agree[get_list_of_pubkeys_following_user]` the same way: the new E2E test's sign-in left the Scorecard engine bound to its loop. `loop_local_stores` now disposes that engine too (with the two files alone: 1 failed before, 51 passed after). One run also failed `test_reconcile_stops_when_an_id_went_to_another_pubkey`, whose `victim` and `moved` are the same random node about one run in six (its expected list names one pubkey twice); not this round's |

Not re-run in round 4: the official SDK check (`scripts/mcp_sdk_check/`) and the live PostgreSQL-down probe; nothing
in their paths changed shape (the 503s are pinned by H and F tests).

**Gate judges, round 4.** The fix round's session had no agent-spawning tool, so the orchestrator spawned the
blinded `gate-judge` runs afterwards on HEAD `8756376` (diff base `faeda3e2c1`), each given only the gate, the rubric
section, the repo and the two artifacts:
- **J2 — APPROVE.** Every AC1–AC22 has handles and all 207 named handles exist; every external dependency has an
  error-path row or a reasoned not-covered line; in a worktree of `1598d65` with this round's
  `tests/test_mcp_audit_fixes.py`, 37 of 42 failed for their findings' reasons and the 5 named controls passed (42/42
  at HEAD). Non-blocking notes fixed after: two "not derivable" labels (S1, the retired-token cap) and AC4's count.
  It noted Flash has no row of its own; `read_subscription_view` absorbs `FlashUnavailable`
  (`app/core/flash_plan_cache.py`) and anything else is the generic services row.
- **J3 — APPROVE.** `poe check_all` exit 0 on a clean tree (2754 passed, 281 deselected, mypy clean on 242 files); the
  story's own commits equal `git diff origin/staging HEAD` and stay inside the ADR's blast radius plus the three
  named files (the extra files in `git diff faeda3e2c1` come from #144 and #187, merged in from `staging`); all 210
  backticked handles exist; no skip or vacuous test hides a failure.

### Round 5 (2026-12-04, Python 3.12.3, Node 22.23.5): MCP 2026-07-28 and structured output

Stores as plain containers (`postgres:16` as `bsmcp-postgres`, `redis:7`, `neo4j:5` as `bsmcp-neo4j`), migrated with
`alembic upgrade head`; the server run by hand with `MCP_ENABLED=true MCP_PUBLIC_URL=http://localhost:8765` and a fresh
P-256 key, on port 8765.

| Stage | Command | Exit | Result |
|---|---|---|---|
| Baseline (round 4's code, `8e839b1`) | the round-4 gate's figure | 0 | 2754 passed, 281 deselected |
| Proof first (round 4's code + the new tests) | `pytest tests/test_mcp_modern.py tests/test_mcp_output_schemas.py` in a worktree of `8e839b1` | 1 | `M`: 29 failed, 5 passed (the 2025 controls: no header and 2025-03-26 unchanged, `initialize` at 2026-07-28, a 2025 `_meta`, discover without a token → 401); `OS`: 30 failed, 1 passed (`test_every_tool_has_its_test_here`, an inventory) |
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all` | 0 | black, isort, flake8 clean; mypy clean (243 files); 2819 passed, 281 deselected, none skipped, 11 warnings (as the baseline); run without `.env`, as CI |
| Integration, the MCP's | `pytest -m integration tests/integration/test_mcp_oauth_integration.py tests/integration/test_mcp_end_to_end_integration.py` | 0 | 18 passed, 0 skipped |
| Official SDKs, both eras | `cd scripts/mcp_sdk_check && npm ci && SEED_LOCAL=1 MCP_URL=http://localhost:8765/mcp node check.mjs` | 0 | 103 checks passed. 2025: `@modelcontextprotocol/sdk` 1.32.2 as in round 2 (`initialize` at 2025-11-25; its `callTool` validates `structuredContent` against `outputSchema`). 2026-07-28: `@modelcontextprotocol/client` 2.4.0 pinned to 2026-07-28: its own DCR, PKCE and consent, `finishAuth` with the response's `iss`; era `modern`, no `initialize`; `server/discover` (the four versions, `serverInfo` `brainstorm`, instructions with the person's and the House's Events URLs); 11 tools each with an object `outputSchema`; ten `tools/call`s whose `structuredContent` the SDK validated and which equal their text; the seeded graph's numbers (90/40, 2 hops); raw: no `Mcp-Method` → 400 `-32020`, wrong `Mcp-Name` → 400 `-32020`, `2099-01-01` → 400 `-32022` listing the four, `initialize` → 404 `-32601`, `tools/list` with `resultType`, `ttlMs`, `cacheScope: "private"`; then `'auto'` negotiation found the modern era by itself |

Which SDKs speak 2026-07-28 (checked 2026-12-04): `@modelcontextprotocol/sdk` 1.32.2 (npm `latest`) does not (newest
2025-11-25); `@modelcontextprotocol/client` 2.4.0 (npm, the 2.x split) does, opt-in (`versionNegotiation`); the
Python SDK `mcp` 2.3.0 (PyPI) ships a 2026-07-28 client and server too (not run here: one real client was enough).
The SDK 2.x client warned once that our test provider kept no discovery state (SEP-2352); the provider now keeps it.

### Round 6 (2026-12-04, Python 3.12.3, Node 22.23.5): the Relay MCP, `server.json`, the server card

Same stores and server as round 5 (containers recreated after a container restart).

| Stage | Command | Exit | Result |
|---|---|---|---|
| Gate, after the rename (`673b2fb`) | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all` | 0 | mypy clean (243 files); 2819 passed, 281 deselected |
| Gate | the same, after the metadata and the card | 0 | black, isort, flake8 clean; mypy clean (244 files); 2842 passed, 281 deselected, none skipped |
| Integration, the MCP's | `pytest -m integration tests/integration/test_mcp_oauth_integration.py tests/integration/test_mcp_end_to_end_integration.py` | 0 | 18 passed |
| Official SDKs, both eras | `SEED_LOCAL=1 MCP_URL=http://localhost:8765/mcp node check.mjs` | 0 | 107 checks passed: round 5's, the instructions' two Relay MCP URLs, `server/discover`'s `serverInfo` with `server.json`'s description, `websiteUrl` and two icons, `GET /mcp/server-card` without a token (`application/mcp-server-card+json`, `world.brainstorm/brainstorm`, the remote with the four versions) and 304 on its `ETag` |
| The card by hand | `curl -D - http://localhost:8765/mcp/server-card` | 0 | 200, the four CORS headers as the extension writes them, `cache-control: public, max-age=3600`, an `etag`, 754 bytes |

### Round 7 (2026-12-04, Python 3.12.3, Node 22.23.5): the 401's scope, `Origin`

Same stores and server as round 6 (containers recreated; Docker restarted first).

| Stage | Command | Exit | Result |
|---|---|---|---|
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all` | 0 | black, isort, flake8 clean; mypy clean (245 files); 2897 passed, 281 deselected, none skipped |
| Gate, after `55a78d2` (the orchestrator's: the own origin from `MCP_PUBLIC_URL`'s scheme and host, and its test) | the same | 0 | 2898 passed, 281 deselected, none skipped |
| Integration, the MCP's | `pytest -m integration tests/integration/test_mcp_oauth_integration.py tests/integration/test_mcp_end_to_end_integration.py` | 1, then 0 | the first run failed `E` on its pinned 401 challenge (no `scope`), which the fast suite doesn't reach; fixed (`f3f9dcf`): 18 passed |
| Official SDKs, both eras | `SEED_LOCAL=1 MCP_URL=http://localhost:8765/mcp node check.mjs` | 0 | 107 checks passed, unchanged: Node's fetch sends no `Origin` |
| By hand | `curl -X POST /mcp -H 'Origin: https://evil.example'`; `curl -X POST /mcp` without a token | — | 403, `x-reason: origin-not-allowed`, `cache-control: no-store`, a JSON-RPC error with no `id`; 401 `Bearer resource_metadata="http://localhost:8765/.well-known/oauth-protected-resource", scope="brainstorm"` |

### Round 8 (2026-12-04, Python 3.12.3, Node 22.23.5): the site's `/mcp`

The branch fast-forwarded to `origin/staging` (`a883930`, which holds #188's merge `090587c`). Stores as plain
containers (`postgres:16`, `redis:7`, `neo4j:5`), the server run by hand with `MCP_ENABLED=true
MCP_PUBLIC_URL=http://localhost:8765` on port 8765, so the endpoint is `http://localhost:8765/mcp`.

| Stage | Command | Exit | Result |
|---|---|---|---|
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all` | 0 | black, isort, flake8 clean; mypy clean (246 files); 2934 passed, 293 deselected, none skipped (four tests new) |
| Integration, the MCP's | `pytest -m integration tests/integration/test_mcp_oauth_integration.py tests/integration/test_mcp_end_to_end_integration.py` | 0 | 18 passed |
| Official SDKs, both eras, at `<base>/mcp` | `SEED_LOCAL=1 MCP_URL=http://localhost:8765/mcp node check.mjs` | 0 | 108 checks passed: the 401 names `…/.well-known/oauth-protected-resource/mcp`; SDK 1.32.2 (2025-11-25) and SDK 2.4.0 (2026-07-28, pinned, then `'auto'`) each register, consent and exchange a code with `resource=http://localhost:8765/mcp` (the server's log: both `/oauth/authorize` calls asked for it), call the tools with the seeded numbers, refresh; the card's remote is `http://localhost:8765/mcp` |
| By hand | `curl -X POST /mcp` without a token; `curl /mcp/server-card` | — | `Bearer resource_metadata="http://localhost:8765/.well-known/oauth-protected-resource/mcp", scope="brainstorm"`; `remotes: [{"type": "streamable-http", "url": "http://localhost:8765/mcp", …}]` |

### Round 9 (2026-12-04, Python 3.12.3, Node 22.23.5): HS512

The branch fast-forwarded to `origin/staging` (`d536847`). Stores as plain containers; the server run by hand at
`MCP_PUBLIC_URL=http://localhost:8765`, the endpoint `http://localhost:8765/mcp`, through the three key stages of the
migration in turn.

| Stage | Command | Exit | Result |
|---|---|---|---|
| Gate | `PYTEST_ADDOPTS="-m 'not integration'" poetry run poe check_all` | 0 | black, isort, flake8 clean; mypy clean (246 files); 2957 passed, 293 deselected, none skipped |
| Integration, the MCP's | `pytest -m integration tests/integration/test_mcp_oauth_integration.py tests/integration/test_mcp_end_to_end_integration.py` (hs512 key) | 0 | 18 passed |
| 1. The legacy PEM current | server with `MCP_SIGNING_KEY` = the old P-256 PEM; `SEED_LOCAL=1 MCP_URL=http://localhost:8765/mcp node check.mjs` | 0 | the startup warning logged, word for word; 108 checks passed (both SDK generations, ES256 tokens) |
| 2. `--rotate` | restarted with `MCP_SIGNING_KEY` = a new `hs512:` secret, `MCP_SIGNING_KEY_PREVIOUS` = the PEM; an ES256 token minted in stage 1 for a live grant, then the SDK check | 0 | the stage-1 token: `POST /mcp` 200; no warning; 108 checks passed (HS512 tokens) |
| 3. `--drop-previous` | restarted without PREVIOUS; the same stage-1 token, then the SDK check | 0 | the stage-1 token: 401; 108 checks passed |

### Gate judges, rounds 5–7 (2026-12-04)

The orchestrator spawned the three blinded `gate-judge` runs on `git diff 8e839b1..55a78d2`. All three: **KICK_BACK**,
each on the book, not the code:
- **J1 — KICK_BACK.** The book said 2025 clients are served "as before" (and "the one change") while D21, D23 and D24
  give them `outputSchema`/`structuredContent`, a richer `serverInfo`, a scope and an Origin check; the blast radius
  didn't name the three routes whose `ETag` the CORS change exposes, nor how "Brainstorm-UI never calls `/mcp`" was
  verified; the trigger text was stale (round 6 named none, the Context list lacked the new route and headers, and
  said no dependency was in `poetry.lock`); D22 had no Options; Consequences recorded nothing of D22–D24. Fixed: D21's
  "What a 2025 client now receives", by version, which the round headers and AC23 now refer to; the three `ETag`
  routes named, with why it is benign; the Brainstorm-UI grep stated; the round headers and Context list name every
  trigger, `jsonschema` in `poetry.lock` included; D22's Options; five Consequences.
- **J2 — KICK_BACK.** No round-6 or round-7 edge cases, the public-URL-with-a-path case (`55a78d2`) nowhere; no error
  path rows for rounds 6–7; the 2026-07-28 era's PostgreSQL-down and Redis-down unaccounted for. Fixed: twelve
  round-6/7 entries in Edge cases (one not covered, with its reason), two error-path rows and a paragraph saying the
  two eras share those paths and handles.
- **J3 — KICK_BACK.** `test_the_own_origin_is_the_public_urls_scheme_and_host_whatever_its_path` had no handle, and
  Checks recorded 2897 passed where HEAD gives 2898. Fixed: the handle is in AC26's line, `55a78d2` and the 2898-passed
  gate are in Round 7's table, and the story says the change is defensive (`check_public_origin` refuses a path).

Re-judged blind on `git diff 8e839b1..5026f6b` (fresh spawns, each given its own prior findings verbatim):
- **J3 — APPROVE.** Its own `poe check_all` at `5026f6b`: exit 0, 2898 passed, 281 deselected, none skipped; every
  new or renamed test has a handle and every planned handle exists; the diff stays inside the blast radius.
- **J2 — APPROVE.** Every round 5–7 handle and count checked against `pytest --collect-only`; the 401-scope handles
  fail by assertion on `8e839b1`; the shared PostgreSQL/Redis path confirmed in `router.py`. Two non-blocking notes:
  the round-5 `_meta` entry's "not derivable" claim, and a missing blank line before `## Checks`. Both fixed.
- **J1 — KICK_BACK** (its second on this phase in a row, so the human was paged, per the profile). All five prior
  findings resolved; one new: the blast radius and the Context's cross-repo list didn't name Brainstorm-UI, which
  publishes the server card's URL and media type (`/llms.txt`, `/.well-known/ai-catalog.json`, `/developers/mcp`).
  Fixed: both name it, with its files and test. Non-blocking, also fixed: the 2025-03-26 bullet now names D22's
  wording change, and `protocol.py`'s two docstrings no longer say legacy is served "exactly as before".
- **J1 (third run, on `50c4b32`) — KICK_BACK.** Every prior finding resolved; new, of the same kind: round 5's blast
  radius said "MCP clients only" though Brainstorm-UI repeats the supported versions and "stateless", round 6's
  Brainstorm-UI entry left out the registry name, and `server.json`'s `websiteUrl` and `icons` depend on Brainstorm-UI.
  Fixed by a sweep of everything Brainstorm-UI repeats from this server rather than the items named one by one: the
  Context's cross-repo list and round 6's blast radius now list it all (tools and limits, versions, registry name,
  card URL and media type, sign-in, the Relay addresses) and both directions; round 5's names it; a Consequence
  records that nothing checks the two repos against each other.
- **J1 (fourth run, on `7a8c782`) — APPROVE.** Every prior finding resolved; each value the ADR says Brainstorm-UI
  repeats was checked against its checkout (`da672ee8`), and the non-consumer claim held under grep. One non-blocking
  note: the MCP host (`server.json`'s remote, Brainstorm-UI's `DEFAULT_MCP_URL` and its entrypoint's fallback) is a
  rounds 1–4 coupling the ADR now also names in Consequences.

All three gates of rounds 5–7 stand at APPROVE: J1 (fourth run, `7a8c782`), J2 and J3 (second run, `5026f6b`; the
commits since change the book and two docstrings only). Gate B is owed.

### Gate self-checks (no blinded judge available)

Round 3 (after three blinded judges kicked round 2 back; the round-3 session could not spawn them again). J1: the
ADR's repo fact on `decrypt_jwt_token` is now what PyJWT 2.15.1 does (reproduced: an `aud`-bearing token raises
`InvalidAudienceError`), D4 B's rejection rests on that default being droppable and on key separation; the blast
radius names the admin route (`grep -rn revoke_sessions app/`: two routes) with a test; the dev-only npm dependency
is a listed trigger with a lockfile; D15–D18 each name their modules and settings, with real rejected options (D15 D,
D16 B, D17 B, D18 B). J2: the Postgres-down row is covered (fast and live), the sweep's DB error has a row and a
test, the stale handles are gone, the `at+jwt` refusal is measured (mutation above). Round-3 edge cases not derivable
from an AC: the thief cycling retries, the retired-token cap, the exact-name reading. Every handle named in this
file was checked to exist (`grep -oE` of every backticked `test_` name against `def` lines in `tests/`: 161, none
missing). J3: gate and integration above; outside the ADR's blast radius only `.dockerignore`, `.gitignore` and
`README.md`, named and justified under Design; no skip markers in the run (`grep -ci skipped`: 0).

Round 2 walked the same rubrics: J1, D13–D15 each name modules, endpoints and settings, with real rejected options
(D13 B/C, D14 B, D15 B/C), and the blast radius adds the new module, migration, endpoints, settings and script
(non-consumer grep: `/oauth/grants` is a new path; no existing route is under `/oauth/`). J2, the new edge cases are
listed above, some not derivable from an AC (the thief racing within the grace, a callback's own query); every new AC
has handles; the plan fails on round 1's code (round 1 refused `cursor://` and `[::1]`, had no `/oauth/grants`, no
`kid` check, ended the grant on any reuse). J3, the gate and integration results are above, the diff stays inside the
updated blast radius plus docs and tests, and `grep -n skip` over the new tests finds none.

Round 1:

- **J1 (design):** the ADR names modules and endpoints (D1–D12, Blast radius); one rejected alternative per decision
  with a real reason; every trigger listed in Context; Options considered and Consequences present. Non-consumer
  grep: `/.well-known/open-ranking.json` (`routers/open_ranking/well_known.py`) and `/.well-known/nostr.json`
  (`routers/nip05/well_known.py`) don't collide with `/.well-known/oauth-*`.
- **J2 (test plan):** edge cases above include scenarios no AC states (loopback ports, rebinding, the sweep order,
  two devices); every external dependency has an error-path row; every AC has handles; the plan fails on the
  pre-implementation code (no `/oauth/*` or `/mcp` route existed: every O/P test 404s there).
- **J3 (readiness):** the gate command's result is in the table above; the diff stays inside the ADR's blast radius
  (plus docs and tests); every planned handle exists; `grep -n skip` over the new tests finds none. (Round 2's
  renames left two stale handles in this file, which the round-2 J3 judge found; round 3 checks this mechanically.)
