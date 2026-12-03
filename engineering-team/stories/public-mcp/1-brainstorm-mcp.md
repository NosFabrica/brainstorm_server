# Story 1: The Brainstorm MCP and its OAuth 2.1 sign-in

**Status:** Built on branch `claude/determined-curie-sb0hpb`; J1–J3 self-checked (no gate-judge spawn was available in
the building session; see How this story was run). Gate B owed.
**Created:** 2026-12-03
**Type:** Feature
**Epic:** [`epics/public-mcp.md`](../../epics/public-mcp.md), steps 4 and 6
**ADR:** [`public-mcp/0001`](../../decisions/public-mcp/0001-brainstorm-mcp-and-oauth.md)
**Classification:** ADR. Triggers: an auth default, a schema and migration, a cross-repo contract, response headers,
request routing, a wire format (ADR § Context). Under [`workflows/light-profile.md`](../../workflows/light-profile.md)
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

## User-facing description

As someone using an AI agent (Claude, ChatGPT, an IDE), I want to connect it to Brainstorm by signing in with my nostr
key once, so that it can look up people, trust, paths and alerts ranked through my own web of trust, and read my
Brainstorm account, without ever being able to publish, sign or act as me anywhere else.

## Acceptance criteria

- [x] **AC1 — off by default.** With `MCP_ENABLED` false, none of `/mcp`, `/oauth/*`, `/.well-known/oauth-*` is
      mounted. On, the server refuses to start without a P-256 `MCP_SIGNING_KEY` and an https (or loopback http)
      `MCP_PUBLIC_URL` origin.
- [x] **AC2 — discovery.** `/.well-known/oauth-protected-resource` names `resource` = `MCP_PUBLIC_URL`, it as the
      authorization server, `bearer_methods_supported: ["header"]`; the `/mcp` variant names `MCP_PUBLIC_URL/mcp` (ADR
      D12). `/.well-known/oauth-authorization-server` gives the contract's issuer, endpoints, `code`, both grant types,
      `S256` only, `none` only and `client_id_metadata_document_supported: true`.
- [x] **AC3 — registration.** `POST /oauth/register` registers a public client (no secret, `none`) whose callbacks
      are each https, or http on localhost/127.0.0.1, with no fragment; anything else is `invalid_redirect_uri`.
- [x] **AC4 — metadata documents.** An https `client_id` is fetched (https:443 only, public addresses only, pinned,
      no redirects, ≤ 5 s, ≤ 64 KB), must name itself as `client_id`, is cached an hour.
- [x] **AC5 — authorize.** An unknown client or a callback not exactly registered (loopback: any port) gets an HTML
      page and never a redirect. After that, faults go back to the callback with `error=`, `state`, `iss`. PKCE S256
      only; `resource` absent or ours. A good request is kept 10 min and the browser goes to
      `<FRONTEND_URL>/connect?request=<id>`. `GET /oauth/requests/{id}` answers `{client_id, client_name, client_uri,
      logo_uri?, redirect_host, resource, expires_at}` (`redirect_host` bare, or host:port off the default port); 404
      when unknown or expired.
- [x] **AC6 — decide.** `POST /oauth/decide` needs a session (`verify_token`), spends the request, and answers
      `{redirect_to}`: a one-time code (5 min) bound to person, client, callback, challenge, resource and session
      version, or `error=access_denied`; both carry `state` and `iss`.
- [x] **AC7 — token.** The code becomes an ES256 `at+jwt` access token with the contract's claims and a rotating
      refresh token. A code works once (a second use ends its grant); a wrong verifier, client, callback or resource
      spends it. A replaced refresh token presented again ends the grant; an idle one (30 days) ends it; another
      client's is refused unspent.
- [x] **AC8 — revocation.** `POST /oauth/revoke` ends the grant behind a refresh or access token (silent for unknown
      tokens and other clients); sign-out-everywhere ends every grant; either stops the next `/mcp` call.
- [x] **AC9 — the two token kinds never cross.** `/mcp` refuses session JWTs; every `verify_token` route refuses MCP
      tokens; an HS256 token shaped like an access token is refused by both.
- [x] **AC10 — the MCP.** `POST /mcp` without a live token is a 401 with
      `WWW-Authenticate: Bearer resource_metadata="<MCP_PUBLIC_URL>/.well-known/oauth-protected-resource"`.
      `initialize` negotiates among the three versions and names the person's npub and Events URL in the contract's
      words; `ping`, `tools/list`, `tools/call`; notifications 202; batches, bad JSON and bad messages are JSON-RPC
      errors; GET/DELETE 405. CORS exposes `WWW-Authenticate` and `Mcp-Protocol-Version`.
- [x] **AC11 — the tools.** The eleven v1 tools exist, each annotated and closed (`additionalProperties: false`); an
      unknown argument is refused naming the accepted ones; a service failure is a tool error with a sentence (a 500's
      detail never shown). Graph tools rank through the signed-in person and their preset, and say how to get scores
      when there are none. `my_preset` sets only a built-in preset. No tool starts runs, publishes, signs, or touches
      sessions, passkeys, admin, billing writes or webhooks.
- [x] **AC12 — limits.** `/oauth/*` per IP (300/min default), refreshes per grant (10/min), `/mcp` per person
      (60/min, every app together; a refused `tools/call` says how long to wait).
- [x] **AC13 — secrets.** Codes, request ids and refresh tokens are stored only hashed; no code or token reaches a log
      line; the signing key isn't in the settings' repr.

## Design (ADR 0001, in brief)

The ADR is the design. In brief:
- **Approach:** the server is its own authorization server (D1): CIMD and public registration (D2), consent at
  Brainstorm-UI's `/connect` with the session token (D3), ES256 `at+jwt` access tokens and hashed rotating refresh
  tokens (D4) checked against a live grant and the session version on every call (D5), codes and requests in Redis
  spent by GETDEL (D6), strict callbacks (D7), an SSRF-safe document fetch (D8), and a hand-written JSON-RPC router
  over the existing services (D9).
- **Rejected alternative:** HS256 access tokens under `AUTH_SECRET_KEY` (D4 B): the session verifier ignores `aud`, so
  only a separate key makes the two kinds impossible to swap.
- **Blast radius:** ADR § Blast radius. Grep-verified non-consumers: `/.well-known/open-ranking.json` and
  `/.well-known/nostr.json` (other paths), every `verify_token` route (refuses only `at+jwt`, which no session is).

## Out of scope

As the contract: starting GrapeRank runs, the Assistant's publishing, support writes, profile search (the Events
MCP's), a "Connected apps" list in the UI, custom-scheme callbacks, a JWKS endpoint.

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
- [x] **Two refreshes racing with one token rotate it once:** `test_two_refreshes_with_one_token_rotate_it_once`
      (integration, row lock).
- [x] **One app connected twice (two devices)** gets two grants, so one device's refresh never ends the other's:
      ADR D6; `test_the_limit_is_per_person_not_per_grant` connects twice and both tokens stand.
- [x] **A name built to mislead** (bidi override, NUL): `test_registration_cleans_a_name_meant_to_mislead`.
- [x] **The run's webhook password** (`BrainstormRequestInstance.password`) never reaches `my_graperank`:
      `test_my_graperank_never_shows_the_runs_password`.
- [x] **`my_assistant` for someone with no account** doesn't create an Assistant key:
      `test_my_assistant_never_creates_an_assistant`.
- [ ] **Not covered: a client that loses a refresh answer and retries** ends its own grant (ADR Consequences). That is
      the specified behaviour; nothing to test beyond `test_refresh_rotates_and_a_replaced_token_ends_the_grant`.
- [ ] **Not covered: real MCP clients** (Claude, ChatGPT, Claude Code) against staging. Epic step 8; needs the
      deployment.

## Error paths, one per external dependency

| Dependency | Failure | Handling | Handle |
|---|---|---|---|
| Redis (requests, codes) | down | the endpoint 500s; no code or request is half-made (each is one SET/GETDEL) | not covered: shared by every Redis-backed route |
| Redis (document cache, spent-code memory) | write fails | logged, the flow goes on (a reuse then can't end the grant) | not covered: best-effort by design |
| Redis (rate limits) | down | 500, as every limiter here | not covered: shared |
| PostgreSQL | down | token/register/verify 500 before answering; nothing is claimed saved that isn't committed | integration suite (happy paths) |
| PostgreSQL | two refreshes at once | `FOR UPDATE`: one rotates, the other is a reuse | `test_two_refreshes_with_one_token_rotate_it_once` |
| A client's metadata document | unreachable, slow, too big, redirecting, private, not JSON, not naming itself | an HTML page naming why; nothing redirected | `tests/test_mcp_client_metadata.py` (29), `test_a_metadata_document_that_does_not_stand_gets_a_page` |
| Neo4j (graph tools) | slow | 40 s tool deadline → tool error | `test_a_slow_tool_is_cut_off` |
| Neo4j / services | 500 | tool error without the detail | `test_a_500s_detail_is_never_shown`, `test_an_unexpected_exception_is_a_tool_error` |
| `/shortestPath` repo | timeout (504) | its own sentence | `test_path_only_hops_and_a_timeout` |
| Search relay (merchants) | unavailable | tool error | `test_merchants_when_the_search_relay_is_down` |
| Relays (Treasure Map) | unread (502) | the offer still answers, with the error beside it | `test_my_assistant_keeps_the_offer_when_the_treasure_map_cannot_be_read` |
| Malformed input | JSON-RPC, args, forms | JSON-RPC error, tool error, OAuth error | `tests/test_mcp_protocol.py`, `test_the_token_endpoint_takes_a_form_once_per_field` |

## AC→handle lines

Files: `O` = `tests/test_mcp_oauth.py`, `C` = `tests/test_mcp_client_metadata.py`, `P` = `tests/test_mcp_protocol.py`,
`T` = `tests/test_mcp_tools.py`, `I` = `tests/integration/test_mcp_oauth_integration.py`.

- AC1 → O `test_nothing_is_mounted_while_the_mcp_is_off`, `test_settings_demand_a_p256_key_and_an_origin_when_on`
- AC2 → O `test_protected_resource_metadata_names_the_mcp_url_and_its_issuer`,
  `test_the_mcp_path_metadata_names_the_resource_it_was_built_from`, `test_authorization_server_metadata`
- AC3 → O `test_registration_makes_a_public_client_with_no_secret`,
  `test_registration_refuses_a_callback_outside_the_rules` (8), `test_registration_refuses_no_callbacks_and_foreign_grant_types`,
  `test_registration_bodies_that_are_not_json_or_too_big`
- AC4 → C (all 29); O `test_a_metadata_document_client_is_fetched_once_and_cached`,
  `test_a_metadata_document_that_does_not_stand_gets_a_page` (4), `test_an_unreadable_metadata_document_gets_a_page`
- AC5 → O `test_a_good_request_goes_to_the_consent_page_and_can_be_read`, `test_an_unknown_client_gets_a_page_and_no_redirect`,
  `test_a_callback_not_registered_is_never_redirected_to` (4), `test_a_callback_given_twice_is_refused_on_a_page`,
  `test_other_faults_go_back_to_the_verified_callback` (5), `test_the_resource_may_be_left_out_or_name_either_path` (5),
  `test_a_loopback_callback_matches_on_any_port_but_not_another_path`, `test_an_unknown_or_malformed_request_id_is_404`,
  `test_the_approved_redirect_is_on_the_host_the_consent_page_showed`
- AC6 → O `test_deciding_needs_a_session`, `test_an_mcp_access_token_cannot_decide`,
  `test_approving_mints_a_code_for_the_callback_and_spends_the_request`, `test_denying_sends_access_denied_back_with_the_state`
- AC7 → O `test_the_code_becomes_an_es256_at_jwt_for_the_person`, `test_a_code_works_once_and_its_reuse_ends_the_grant`,
  `test_a_code_is_bound_and_a_wrong_try_spends_it` (4), `test_a_sign_out_everywhere_between_approval_and_exchange_kills_the_code`,
  `test_the_token_endpoint_takes_a_form_once_per_field`, `test_http_basic_names_the_client_and_must_agree_with_the_form`,
  `test_refresh_rotates_and_a_replaced_token_ends_the_grant`, `test_another_clients_refresh_token_is_refused_and_not_spent`,
  `test_an_idle_refresh_token_ends_the_grant`; I `test_the_whole_flow_against_postgres_and_redis`,
  `test_refresh_rotation_and_reuse_against_postgres`, `test_two_refreshes_with_one_token_rotate_it_once`
- AC8 → O `test_revoking_the_refresh_token_ends_the_grant_and_its_access_token`, `test_revoking_with_the_access_token_ends_the_grant`,
  `test_revoking_is_silent_for_unknown_tokens_and_other_clients`, `test_a_sign_out_everywhere_ends_the_grant_at_refresh`,
  `test_a_sign_out_everywhere_ends_the_grant_at_the_next_call`, `test_revoke_sessions_ends_every_grant_in_its_transaction`,
  `test_a_grant_ended_or_handed_to_another_person_is_refused`; I `test_ending_every_grant_of_a_person_and_the_sweep`
- AC9 → O `test_a_session_token_is_refused_at_mcp`, `test_an_mcp_token_is_never_a_session`,
  `test_an_hs256_token_shaped_like_an_access_token_is_refused`, `test_tokens_with_another_key_audience_or_an_expiry_are_refused`,
  `test_an_mcp_access_token_cannot_decide`
- AC10 → O `test_no_token_is_a_401_naming_the_resource_metadata`, `test_cors_exposes_the_sign_in_challenge_and_protocol_version`;
  P `test_initialize_negotiates_the_version` (5), `test_the_instructions_name_the_person_and_their_events_url`, `test_ping`,
  `test_notifications_and_responses_get_202_and_no_body`, `test_protocol_faults_are_json_rpc_errors` (5),
  `test_a_body_that_is_not_json_is_a_parse_error`, `test_an_unknown_method_is_method_not_found`,
  `test_an_unsupported_protocol_version_header_is_refused`, `test_a_body_over_the_limit_is_413`, `test_get_and_delete_are_405`
- AC11 → P `test_tools_list_is_the_v1_set_each_annotated_and_closed`, `test_no_tool_reaches_what_is_never_an_mcp_tool`,
  `test_arguments_are_checked_against_the_tools_own_schema` (12), `test_an_events_tool_asked_here_points_to_brainstorm_events`,
  `test_an_unknown_tool_lists_the_tools`, `test_tools_call_without_a_name_is_invalid_params`; T (all 24)
- AC12 → P `test_over_the_limit_a_call_is_told_how_long_to_wait`, `test_the_limit_is_per_person_not_per_grant`;
  O `test_a_grant_refreshing_in_a_loop_is_held_back_on_its_own`
- AC13 → O `test_no_code_or_token_reaches_a_log_line`, `test_the_signing_key_never_shows_in_the_settings_repr`,
  `test_a_good_request_goes_to_the_consent_page_and_can_be_read` (no raw id in Redis),
  `test_approving_mints_a_code_for_the_callback_and_spends_the_request` (no raw code in Redis),
  `test_the_code_becomes_an_es256_at_jwt_for_the_person` (refresh stored hashed)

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

### Gate self-checks (no blinded judge available)

- **J1 (design):** the ADR names modules and endpoints (D1–D12, Blast radius); one rejected alternative per decision
  with a real reason; every trigger listed in Context; Options considered and Consequences present. Non-consumer
  grep: `/.well-known/open-ranking.json` (`routers/open_ranking/well_known.py`) and `/.well-known/nostr.json`
  (`routers/nip05/well_known.py`) don't collide with `/.well-known/oauth-*`.
- **J2 (test plan):** edge cases above include scenarios no AC states (loopback ports, rebinding, the sweep order,
  two devices); every external dependency has an error-path row; every AC has handles; the plan fails on the
  pre-implementation code (no `/oauth/*` or `/mcp` route existed: every O/P test 404s there).
- **J3 (readiness):** the gate command's result is in the table above; the diff stays inside the ADR's blast radius
  (plus docs and tests); every planned handle exists; `grep -n skip` over the new tests finds none.
