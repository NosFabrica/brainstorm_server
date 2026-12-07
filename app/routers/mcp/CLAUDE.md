# app/routers/mcp

The Brainstorm MCP and its OAuth 2.1 authorization server
([ADR public-mcp/0001](../../../engineering-team/decisions/public-mcp/0001-brainstorm-mcp-and-oauth.md);
epic `engineering-team/epics/public-mcp.md`). Mounted by `include_mcp_routers` (`__init__.py`) **only when
`MCP_ENABLED`**; off, none of these paths exist. All root-mounted: the specs fix the paths.

| File | What |
|---|---|
| `oauth_router.py` | `/.well-known/oauth-protected-resource` (+ `/mcp`), `/.well-known/oauth-authorization-server`, `POST /oauth/register`, `GET /oauth/authorize`, `GET /oauth/requests/{id}`, `POST /oauth/decide` (`verify_token`), `GET /oauth/grants` and `DELETE /oauth/grants/{id}` (Connected apps, `verify_token`), `POST /oauth/token`, `POST /oauth/revoke`. HTTP only; the logic is `services/mcp_oauth_service.py` |
| `router.py` | `GET /mcp/server-card`, unauthenticated: the server card (SEP-2127; the public URL is `https://brainstorm.world/mcp/server-card`, the endpoint + `/server-card`, ADR D25), built once, ETag/304, `Cache-Control: public, max-age=3600`, the extension's CORS (ADR D23). `POST /mcp` (GET/DELETE 405), the endpoint, always `<MCP_PUBLIC_URL>/mcp` (`metadata.endpoint_url`; the site's own host, ADR D25). `Origin` first (`origin_refusal`: none, this deployment's own, loopback or `MCP_ALLOWED_ORIGINS` pass; anything else a 403 before the token, ADR D24; `app/utils/auth/mcp_origins.py`), then the JWT (`utils/auth/mcp_tokens.decode_access_token`: HS512 under `MCP_SIGNING_KEY`, the `kid`'s key pinning its one algorithm, ES256 only for the legacy P-256 PEM; ADR D26; 401 + `WWW-Authenticate: Bearer resource_metadata=…, scope="brainstorm"`, no store asked), then the body (≤ 256 KB), its version and era (`negotiate`, 400s), the per-person limit on the token's subject (fails open if Redis is down), and only then the grant, one PostgreSQL read (401; 503 + `Retry-After` while PostgreSQL can't be reached, as `/oauth/token`, ADR D5, D17) |
| `protocol.py` | The hand-written JSON-RPC layer, dual-era (ADR D21): `negotiate` decides per request between MCP 2026-07-28 (the header or `_meta` names it: `_meta` version and capabilities, `Mcp-Method`/`Mcp-Name` checked against the body; `server/discover`, `tools/list`, `tools/call`; `resultType` and `serverInfo` on every result via `for_version`; `ttlMs`/`cacheScope: "private"` on the listings) and the 2025 versions (what each receives: ADR D21): `initialize` (instructions with the person's npub, their Relay MCP URL and the House's: the Relay MCP has no default observer, ADR D19), `ping`, `tools/list`, `tools/call`, argument checking against each tool's schema (an optional argument sent as empty or blank text is not given), the one exception → tool-error mapper (`error_text`: a 500's detail is never shown), the 40 s tool deadline and the 35 s Neo4j transaction timeout under it (ADR D20), every datetime in an answer as UTC with Z (`_json`, `json_ready`) |
| `metadata.py` | Reads `server.json` (the repo root's MCP Registry entry) once: `serverInfo` by version (`server_info`: description, `websiteUrl`, icons from 2025-11-25) and the server card (`server_card`). Change the title, description, version, website or icons in `server.json` only (ADR D23) |
| `output_schemas.py` | Each tool's `outputSchema` (ADR D21): the tools' objects by hand, model dumps as pydantic's serialization schema inlined (`model_schema`). Open for clients; `tests/test_mcp_output_schemas.py` closes them and validates every tool's every shape. `structuredContent` (`answer_result`) only from 2025-06-18 |
| `tools.py` | The eleven v1 tools over existing services. Graph tools rank through the signed-in person (`ctx.caller.pubkey` as observer, their preset's cutoffs) after `_require_scores`, both from what the grant read brought (`ctx.caller.account`); `_cutoffs` ends the session's transaction before any Neo4j call; `my_preset` is the only writer (built-in presets only, committed before answering) |

## Rules

- **Bodies are the specs' shapes**, never the `{data}` envelope: RFC 8414/9728 documents, RFC 6749 `{error,
  error_description}` with `Cache-Control: no-store`, JSON-RPC 2.0. `GET /oauth/requests/{id}` and `/oauth/decide`
  are read by Brainstorm-UI's `/connect` as bare objects (`404` = expired).
- **Never redirect to an unverified callback, nor to a web one on a stranger's link.** `/oauth/authorize` answers an
  HTML page (strict CSP) until the client and its exact callback stand; only then do faults go back with `error=`, and
  only to a loopback or app callback: a web callback anyone may register, so its faults are a page too (RFC 9700
  § 4.11.2, ADR D7). A Deny at `/oauth/decide` (the person's click) still goes back to every kind. Callbacks are `web`, `loopback` or `app`
  (a native app's own scheme, RFC 8252), checked and shown by `services/mcp_redirect_uris.py` (ADR D7, D13); never
  loosen a check there by normalising (lowercasing, trimming) a callback into a match. Parameters are appended to the
  callback byte for byte (`with_params`): Brainstorm-UI follows `redirect_to` only if it starts with the callback.
- **`GET /oauth/requests/{id}`, `/oauth/decide` and `/oauth/grants` are Brainstorm-UI's** (the consent page and
  Settings' Connected apps): their fields are a cross-repo contract. A grant that isn't the caller's and one already
  ended are the same 404.
- **Tool errors are results** (`isError: true`, a sentence saying what to do); JSON-RPC errors are for protocol faults.
  Never let a service's 500 detail (it can carry SQL) reach the agent.
- **A new tool** must be read-only unless the contract says otherwise, rank through the caller, bound its answer,
  declare `additionalProperties: false` (and a `maximum` on any integer a database column holds), declare an
  `outputSchema` (an object, in `output_schemas.py`) with a `test_<name>` in `tests/test_mcp_output_schemas.py` for
  every shape it answers in, end its
  transaction (`ctx.db.commit()`) before waiting on Neo4j or a relay, pass model fields through `json_ready`, and
  get a line in the story's AC→handle list. Never: sessions, passkeys,
  login, admin, billing writes, webhooks, publishing, signing, starting runs, profile search (the Relay MCP's).
- **Both eras, every check.** A 2026-07-28 request, `server/discover` included, passes the JWT, the per-person limit
  and the grant like any other (the spec wants authorization on every request); a 2025 request gets what ADR D21's
  "What a 2025 client now receives" lists, by version (the unknown-version code, structured output from 2025-06-18,
  the richer `serverInfo` from 2025-11-25, the scope and the Origin check), and a change meant for 2026-07-28 alone
  goes behind `is_modern`. The server's name, the tools and the settings are a contract
  (ADR D21); the sibling is the Relay MCP, at `MCP_RELAY_URL` (ADR D22).
- Nothing here logs a code, a request id, a token or a verifier. The request logger and uvicorn's access log write
  `/oauth/requests/[redacted]` (`app/utils/log_redaction.py`, ADR D16).

Tests: `tests/test_mcp_origins.py` (Origin), `tests/test_mcp_server_metadata.py` (`server.json` against the vendored registry schema, `serverInfo`, the
card), `tests/test_mcp_oauth.py`, `tests/test_mcp_protocol.py` (the 2025 era), `tests/test_mcp_modern.py` (2026-07-28
and both eras together), `tests/test_mcp_tools.py`, `tests/test_mcp_output_schemas.py`,
`tests/test_mcp_client_metadata.py`, `tests/test_mcp_native_apps.py`, `tests/test_mcp_connected_apps.py`,
`tests/test_mcp_token_robustness.py`, `tests/test_mcp_hardening.py` (the security review's fixes),
`tests/test_mcp_audit_fixes.py` (the correctness/performance audit's) (fakes in
`tests/mcp_harness.py`), and
`tests/integration/test_mcp_oauth_integration.py` (real Postgres and Redis) and
`tests/integration/test_mcp_end_to_end_integration.py` (the whole flow over HTTP against Postgres, Redis and Neo4j).
Against a running server, the official MCP TypeScript SDK, 1.x as a 2025 client and 2.x as a 2026-07-28 one:
`scripts/mcp_sdk_check/` (see `scripts/CLAUDE.md`).
