// Signs in to the Brainstorm MCP with the official MCP TypeScript SDK, the way
// an MCP client does, then lists and calls tools. Story public-mcp/1, Checks.
// Twice: as a 2025 client (@modelcontextprotocol/sdk 1.x: initialize,
// 2025-11-25) and as a 2026-07-28 one (@modelcontextprotocol/client 2.x pinned
// to 2026-07-28: no initialize, server/discover, per-request _meta and
// Mcp-Method / Mcp-Name headers), each with its own sign-in and grant.
//
//   cd scripts/mcp_sdk_check && npm install
//   MCP_URL=http://localhost:8765/mcp API_URL=http://localhost:8765 node check.mjs
//
// The SDK does everything a client does on its own: the 401, protected-resource
// discovery (RFC 9728), authorization-server discovery (RFC 8414), dynamic
// registration (RFC 7591), PKCE, the token exchange and refresh. The one step a
// person does in a browser (Brainstorm-UI's /connect page) is done here the way
// that page does it: sign in to Brainstorm with a throwaway nostr key
// (/authChallenge, a signed kind 22242), read GET /oauth/requests/{id}, POST
// /oauth/decide with the session, and hand the code back to the SDK.
//
// Settings (environment):
//   MCP_URL     the MCP's URL (default http://localhost:8765/mcp)
//   API_URL     the API serving /authChallenge and /oauth/decide (default: MCP_URL's origin)
//   NSEC_HEX    the key to sign in with (default: a new throwaway key; each
//               sign-in with a new key creates a Brainstorm account, so don't
//               point this at production)
//   SEED_LOCAL  "1": mark the account's scores as computed and seed a tiny graph
//               in the local test stack's containers (POSTGRES_CONTAINER and
//               NEO4J_CONTAINER, default bsmcp-postgres and bsmcp-neo4j), so
//               the graph tools answer with numbers, which are then checked;
//               the graph is removed at the end (the account row stays)
//   VERBOSE     "1": print each tool's whole answer
//
// Exits non-zero on the first thing that doesn't hold, naming it.

import { execFileSync } from 'node:child_process';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import {
  UnauthorizedError,
  discoverAuthorizationServerMetadata,
  discoverOAuthProtectedResourceMetadata,
} from '@modelcontextprotocol/sdk/client/auth.js';
import {
  Client as ModernClient,
  StreamableHTTPClientTransport as ModernTransport,
  UnauthorizedError as ModernUnauthorizedError,
} from '@modelcontextprotocol/client';
import { finalizeEvent, generateSecretKey, getPublicKey } from 'nostr-tools/pure';
import { hexToBytes } from 'nostr-tools/utils';
import * as nip19 from 'nostr-tools/nip19';

const MCP_URL = new URL(process.env.MCP_URL ?? 'http://localhost:8765/mcp');
const API_URL = new URL(process.env.API_URL ?? MCP_URL.origin);
const REDIRECT = 'http://127.0.0.1:53682/callback';
const POSTGRES_CONTAINER = process.env.POSTGRES_CONTAINER ?? 'bsmcp-postgres';
const NEO4J_CONTAINER = process.env.NEO4J_CONTAINER ?? 'bsmcp-neo4j';

let failures = 0;
function check(what, ok, detail) {
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}${detail ? ` — ${detail}` : ''}`);
  if (!ok) failures += 1;
  return ok;
}
function must(what, ok, detail) {
  if (!check(what, ok, detail)) {
    console.error('stopping: a step the rest depends on failed');
    process.exit(1);
  }
}

// --- 1. Discovery documents, field by field -----------------------------------

async function json(url) {
  const res = await fetch(url);
  must(`GET ${url} is 200 JSON`, res.ok && (res.headers.get('content-type') ?? '').includes('application/json'), `${res.status}`);
  return res.json();
}

async function checkDiscovery() {
  const unauth = await fetch(MCP_URL, {
    method: 'POST',
    headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream' },
    body: JSON.stringify({ jsonrpc: '2.0', id: 0, method: 'ping' }),
  });
  const challenge = unauth.headers.get('www-authenticate') ?? '';
  must('POST /mcp without a token is 401', unauth.status === 401, `${unauth.status}`);
  const match = /resource_metadata="([^"]+)"/.exec(challenge);
  must('WWW-Authenticate names resource_metadata (RFC 9728 § 5.1)', !!match, challenge);
  // ADR D25: the endpoint is <base>/mcp, so the metadata named is the one built from it.
  check('resource_metadata is the endpoint\'s own (RFC 9728 § 3.1: /.well-known/oauth-protected-resource/mcp)', match[1] === `${MCP_URL.origin}/.well-known/oauth-protected-resource${MCP_URL.pathname}`, match[1]);

  // RFC 9728 § 2, § 3.3: the document at the well-known URL built from a
  // resource identifier names that same identifier.
  for (const [path, resource] of [
    ['/.well-known/oauth-protected-resource', MCP_URL.origin],
    ['/.well-known/oauth-protected-resource/mcp', `${MCP_URL.origin}/mcp`],
  ]) {
    const prm = await json(new URL(path, MCP_URL.origin));
    check(`${path}: resource (REQUIRED) = ${resource}`, prm.resource === resource, prm.resource);
    check(`${path}: authorization_servers is a non-empty array of issuers`, Array.isArray(prm.authorization_servers) && prm.authorization_servers.length > 0, JSON.stringify(prm.authorization_servers));
    check(`${path}: bearer_methods_supported = ["header"]`, JSON.stringify(prm.bearer_methods_supported) === '["header"]');
    check(`${path}: scopes_supported is an array`, Array.isArray(prm.scopes_supported));
    check(`${path}: resource_name is a string`, typeof prm.resource_name === 'string');
  }
  const viaSdk = await discoverOAuthProtectedResourceMetadata(MCP_URL);
  check('the SDK parses the protected-resource metadata', !!viaSdk?.resource, viaSdk?.resource);

  const issuer = viaSdk.authorization_servers[0];
  const asm = await json(new URL('/.well-known/oauth-authorization-server', issuer));
  // RFC 8414 § 2 (REQUIRED / RECOMMENDED / OPTIONAL) and § 3.3 (issuer match).
  check('AS: issuer (REQUIRED) is the issuer it was fetched for (§ 3.3)', asm.issuer === issuer, asm.issuer);
  for (const field of ['authorization_endpoint', 'token_endpoint', 'registration_endpoint', 'revocation_endpoint']) {
    check(`AS: ${field} is a URL under the issuer`, typeof asm[field] === 'string' && asm[field].startsWith(issuer + '/'), asm[field]);
  }
  check('AS: response_types_supported (REQUIRED) = ["code"]', JSON.stringify(asm.response_types_supported) === '["code"]');
  check('AS: grant_types_supported = authorization_code, refresh_token', JSON.stringify(asm.grant_types_supported) === '["authorization_code","refresh_token"]');
  check('AS: code_challenge_methods_supported = ["S256"] (RFC 7636 § 4.2; MCP requires S256)', JSON.stringify(asm.code_challenge_methods_supported) === '["S256"]');
  check('AS: token_endpoint_auth_methods_supported = ["none"]', JSON.stringify(asm.token_endpoint_auth_methods_supported) === '["none"]');
  check('AS: revocation_endpoint_auth_methods_supported = ["none"]', JSON.stringify(asm.revocation_endpoint_auth_methods_supported) === '["none"]');
  check('AS: response_modes_supported = ["query"]', JSON.stringify(asm.response_modes_supported) === '["query"]');
  check('AS: scopes_supported is an array', Array.isArray(asm.scopes_supported));
  check('AS: authorization_response_iss_parameter_supported (RFC 9207) = true', asm.authorization_response_iss_parameter_supported === true);
  check('AS: client_id_metadata_document_supported = true', asm.client_id_metadata_document_supported === true);
  check('AS: no jwks_uri (no signed metadata or JWT client auth offered)', !('jwks_uri' in asm));
  const asmViaSdk = await discoverAuthorizationServerMetadata(issuer);
  check('the SDK parses the authorization-server metadata', asmViaSdk?.issuer === issuer);
}

// --- 2. The person's side: Brainstorm sign-in and the consent decision --------

const secret = process.env.NSEC_HEX ? hexToBytes(process.env.NSEC_HEX) : generateSecretKey();
const pubkey = getPublicKey(secret);
let sessionJwt;

async function signIn() {
  const res = await fetch(new URL(`/authChallenge/${pubkey}`, API_URL));
  must('GET /authChallenge/{pubkey}', res.ok, `${res.status}`);
  const { data } = await res.json();
  const event = finalizeEvent(
    {
      kind: 22242,
      created_at: Math.floor(Date.now() / 1000),
      tags: [['t', 'brainstorm_login'], ['challenge', data.challenge]],
      content: '',
    },
    secret,
  );
  const verify = await fetch(new URL(`/authChallenge/${pubkey}/verify`, API_URL), {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ signed_event: event }),
  });
  must('POST /authChallenge/{pubkey}/verify mints a session', verify.ok, `${verify.status}`);
  sessionJwt = (await verify.json()).data.token;
}

// What Brainstorm-UI's /connect page does with the authorization URL.
async function consent(authorizationUrl, clientName) {
  const authorize = await fetch(authorizationUrl, { redirect: 'manual' });
  must('GET /oauth/authorize sends the browser to /connect', authorize.status === 302, `${authorize.status}`);
  const connect = new URL(authorize.headers.get('location'));
  must('… /connect?request=<id>', connect.pathname === '/connect' && connect.searchParams.has('request'), connect.href);
  const id = connect.searchParams.get('request');
  const shown = await (await fetch(new URL(`/oauth/requests/${id}`, API_URL))).json();
  check('GET /oauth/requests/{id} shows the app and its callback', shown.client_name === clientName && shown.redirect_uri === REDIRECT && shown.redirect_kind === 'loopback' && shown.redirect_host === '127.0.0.1:53682', JSON.stringify(shown));
  const decided = await fetch(new URL('/oauth/decide', API_URL), {
    method: 'POST',
    headers: { 'content-type': 'application/json', authorization: `Bearer ${sessionJwt}` },
    body: JSON.stringify({ request: id, approve: true }),
  });
  must('POST /oauth/decide approves', decided.ok, `${decided.status}`);
  const back = new URL((await decided.json()).redirect_to);
  must('redirect_to is the registered callback + ?code', back.href.startsWith(REDIRECT + '?') && back.searchParams.has('code'), back.href);
  check('redirect_to carries state and iss (RFC 9207)', back.searchParams.has('state') && back.searchParams.get('iss') === authorizationUrl.origin);
  return { code: back.searchParams.get('code'), iss: back.searchParams.get('iss') };
}

// --- 3. The SDK's OAuth client provider, kept in memory ------------------------

class MemoryProvider {
  constructor(name = 'Brainstorm SDK check') {
    this.name = name;
    this.info = undefined;
    this.saved = undefined;
    this.verifier = undefined;
    this.pendingCode = undefined;
    this.pendingIss = undefined;
  }
  get redirectUrl() { return REDIRECT; }
  get clientMetadata() {
    return {
      client_name: this.name,
      redirect_uris: [REDIRECT],
      grant_types: ['authorization_code', 'refresh_token'],
      response_types: ['code'],
      token_endpoint_auth_method: 'none',
    };
  }
  state() { return 'sdk-check-state'; }
  clientInformation() { return this.info; }
  saveClientInformation(info) { this.info = info; }
  tokens() { return this.saved; }
  saveTokens(tokens) { this.saved = tokens; }
  async redirectToAuthorization(url) {
    const { code, iss } = await consent(url, this.name);
    this.pendingCode = code;
    this.pendingIss = iss;
  }
  saveCodeVerifier(v) { this.verifier = v; }
  codeVerifier() { return this.verifier; }
  // SDK 2.x: the authorization server found at redirect time, so the code is
  // redeemed only with the issuer it was asked of (SEP-2352). 1.x ignores these.
  saveDiscoveryState(state) { this.discovery = state; }
  discoveryState() { return this.discovery; }
}

// Two other people, real keys (a pubkey must be a point on the curve).
const alice = getPublicKey(generateSecretKey());
const bob = getPublicKey(generateSecretKey());

function seedLocal() {
  const sql = `UPDATE brainstorm_nsec SET last_time_calculated_graperank = now() WHERE pubkey = '${pubkey}'`;
  execFileSync('docker', ['exec', POSTGRES_CONTAINER, 'psql', '-U', 'postgres', '-q', '-c', sql]);
  const key = `influence_${pubkey}`;
  const cypher =
    `MERGE (me:NostrUser {pubkey: '${pubkey}'}) SET me.\`${key}\` = 1.0 ` +
    `MERGE (a:NostrUser {pubkey: '${alice}'}) SET a.\`${key}\` = 0.9 ` +
    `MERGE (b:NostrUser {pubkey: '${bob}'}) SET b.\`${key}\` = 0.4 ` +
    'MERGE (me)-[:FOLLOWS]->(a) MERGE (a)-[:FOLLOWS]->(b)';
  execFileSync('docker', ['exec', NEO4J_CONTAINER, 'cypher-shell', '-u', 'neo4j', '-p', 'password', cypher]);
}

async function main() {
  console.log(`MCP ${MCP_URL.href}, API ${API_URL.href}, signing in as ${nip19.npubEncode(pubkey)}`);
  await checkDiscovery();
  await signIn();
  if (process.env.SEED_LOCAL === '1') {
    seedLocal();
    console.log('     seeded scores and a 3-node graph in the local containers');
    // Seeding takes about uvicorn's 5 s keep-alive: wait until the server has
    // closed the idle sockets, or the next POST may go out on one it is
    // closing ("other side closed"; a local artefact, not the OAuth flow).
    await new Promise((resolve) => setTimeout(resolve, 6000));
  }

  const provider = new MemoryProvider();
  let transport = new StreamableHTTPClientTransport(MCP_URL, { authProvider: provider });
  let client = new Client({ name: 'brainstorm-sdk-check', version: '1.0.0' });
  try {
    await client.connect(transport);
    must('the first connect asks for sign-in', false, 'it connected without a token');
  } catch (e) {
    must('the first connect asks for sign-in (UnauthorizedError)', e instanceof UnauthorizedError, `${e} ${e.cause ?? ''}`);
  }
  must('the SDK registered itself (DCR)', !!provider.info?.client_id?.startsWith('bmc_'), provider.info?.client_id);
  must('the consent step produced a code', !!provider.pendingCode);
  await transport.finishAuth(provider.pendingCode);
  must('the SDK exchanged the code for tokens', !!provider.saved?.access_token && !!provider.saved?.refresh_token);
  check('token_type is Bearer, expires_in a number', provider.saved.token_type === 'Bearer' && typeof provider.saved.expires_in === 'number');

  transport = new StreamableHTTPClientTransport(MCP_URL, { authProvider: provider });
  client = new Client({ name: 'brainstorm-sdk-check', version: '1.0.0' });
  await client.connect(transport);
  const info = client.getServerVersion();
  check('initialize: serverInfo.name = brainstorm', info?.name === 'brainstorm', JSON.stringify(info));
  check('initialize: instructions name the person', (client.getInstructions() ?? '').includes(nip19.npubEncode(pubkey)));
  check('initialize: negotiated a supported version', ['2025-11-25', '2025-06-18', '2025-03-26'].includes(transport.protocolVersion), transport.protocolVersion);

  const { tools } = await client.listTools();
  check('tools/list: the eleven v1 tools', tools.length === 11, tools.map((t) => t.name).join(', '));
  check('every tool is annotated and closed', tools.every((t) => t.annotations && t.inputSchema?.additionalProperties === false));

  const calls = [
    ['my_preset', {}],
    ['my_graperank', {}],
    ['my_subscription', {}],
    ['brainstorm_profile', {}],
    ['brainstorm_trust', { pubkeys: [alice, bob] }],
    ['brainstorm_path', { to: bob }],
  ];
  const answers = {};
  for (const [name, args] of calls) {
    const result = await client.callTool({ name, arguments: args });
    const text = result.content?.[0]?.text ?? '';
    check(`tools/call ${name}${result.isError ? ' (a tool error, as a result)' : ''}`, Array.isArray(result.content) && typeof text === 'string', (process.env.VERBOSE ? text : text.slice(0, 160)).replace(/\s+/g, ' '));
    if (!result.isError) answers[name] = JSON.parse(text);
  }
  if (process.env.SEED_LOCAL === '1') {
    const trust = Object.fromEntries((answers.brainstorm_trust?.results ?? []).map((r) => [r.pubkey, r]));
    check('brainstorm_trust ranks through the person (0.9 → 90, 0.4 → 40)', trust[alice]?.rank === 90 && trust[bob]?.rank === 40);
    check('brainstorm_path finds me → alice → bob', answers.brainstorm_path?.reachable === true && answers.brainstorm_path?.hops === 2);
    check('brainstorm_profile counts the one follow', answers.brainstorm_profile?.counts?.following === 1);
    check('my_graperank says the scores are ready', answers.my_graperank?.scores_ready === true);
  }
  const unknownArg = await client.callTool({ name: 'my_preset', arguments: { nope: 1 } });
  check('an unknown argument is a tool error naming the accepted ones', unknownArg.isError === true, unknownArg.content[0].text);
  await client.ping();
  check('ping', true);

  // Refresh the way the SDK does on a 401: expire the access token locally.
  const before = provider.saved.refresh_token;
  provider.saved = { ...provider.saved, access_token: 'expired.' + provider.saved.access_token };
  await client.close();
  transport = new StreamableHTTPClientTransport(MCP_URL, { authProvider: provider });
  client = new Client({ name: 'brainstorm-sdk-check', version: '1.0.0' });
  await client.connect(transport);
  check('a refused token makes the SDK refresh, and it reconnects', provider.saved.refresh_token !== before);
  await client.listTools();

  // Retry within the grace: the replaced refresh token once more.
  const retry = await fetch(new URL('/oauth/token', API_URL), {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ grant_type: 'refresh_token', refresh_token: before, client_id: provider.info.client_id }),
  });
  check('the replaced refresh token, within the grace, rotates again', retry.ok, `${retry.status}`);
  const retried = await retry.json();
  provider.saved = { ...provider.saved, ...retried };

  // Connected apps: the person disconnects the app; the next call is refused.
  const listed = await (await fetch(new URL('/oauth/grants', API_URL), { headers: { authorization: `Bearer ${sessionJwt}` } })).json();
  const mine = listed.grants.find((g) => g.client_id === provider.info.client_id);
  check('GET /oauth/grants lists the app', !!mine, JSON.stringify(listed));
  const gone = await fetch(new URL(`/oauth/grants/${mine.id}`, API_URL), { method: 'DELETE', headers: { authorization: `Bearer ${sessionJwt}` } });
  check('DELETE /oauth/grants/{id} is 204', gone.status === 204, `${gone.status}`);
  const after = await fetch(MCP_URL, {
    method: 'POST',
    headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', authorization: `Bearer ${provider.saved.access_token}`, 'mcp-protocol-version': transport.protocolVersion },
    body: JSON.stringify({ jsonrpc: '2.0', id: 9, method: 'ping' }),
  });
  check('after disconnecting, the access token is refused (401)', after.status === 401, `${after.status}`);
  await client.close();

  await modernEra();

  if (process.env.SEED_LOCAL === '1') {
    execFileSync('docker', ['exec', NEO4J_CONTAINER, 'cypher-shell', '-u', 'neo4j', '-p', 'password',
      `MATCH (u:NostrUser) WHERE u.pubkey IN ['${pubkey}', '${alice}', '${bob}'] DETACH DELETE u`]);
    console.log('     removed the seeded graph');
  }

  console.log(failures ? `\n${failures} check(s) failed` : '\nall checks passed');
  process.exit(failures ? 1 : 0);
}

// --- 4. A 2026-07-28 client: SDK 2.x pinned to the stateless revision ----------

const MODERN = '2026-07-28';
const MODERN_OPTIONS = { versionNegotiation: { mode: { pin: MODERN } } };

// One raw 2026-07-28 request, to see what the server says to a malformed one.
async function rawModern(token, method, params, headers) {
  const res = await fetch(MCP_URL, {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      accept: 'application/json, text/event-stream',
      authorization: `Bearer ${token}`,
      ...headers,
    },
    body: JSON.stringify({
      jsonrpc: '2.0',
      id: 1,
      method,
      params: {
        ...params,
        _meta: {
          'io.modelcontextprotocol/protocolVersion': MODERN,
          'io.modelcontextprotocol/clientCapabilities': {},
        },
      },
    }),
  });
  return { status: res.status, body: await res.json() };
}

async function modernEra() {
  console.log(`\n     as a ${MODERN} client (@modelcontextprotocol/client 2.x)`);
  const provider = new MemoryProvider('Brainstorm SDK check (2026-07-28)');
  let transport = new ModernTransport(MCP_URL, { authProvider: provider });
  let client = new ModernClient({ name: 'brainstorm-sdk-check-modern', version: '1.0.0' }, MODERN_OPTIONS);
  try {
    await client.connect(transport);
    must('2026-07-28: the first connect asks for sign-in', false, 'it connected without a token');
  } catch (e) {
    must('2026-07-28: the first connect asks for sign-in (UnauthorizedError)', e instanceof ModernUnauthorizedError, `${e} ${e.cause ?? ''}`);
  }
  must('2026-07-28: the SDK registered itself (DCR)', !!provider.info?.client_id?.startsWith('bmc_'), provider.info?.client_id);
  // SDK 2.x checks the authorization response's iss (RFC 9207) against the issuer.
  await transport.finishAuth(provider.pendingCode, provider.pendingIss);
  must('2026-07-28: the SDK exchanged the code for tokens', !!provider.saved?.access_token);

  transport = new ModernTransport(MCP_URL, { authProvider: provider });
  client = new ModernClient({ name: 'brainstorm-sdk-check-modern', version: '1.0.0' }, MODERN_OPTIONS);
  await client.connect(transport);
  check('2026-07-28: the era is modern (no initialize)', client.getProtocolEra() === 'modern', client.getProtocolEra());
  check('2026-07-28: negotiated 2026-07-28', client.getNegotiatedProtocolVersion() === MODERN, client.getNegotiatedProtocolVersion());
  const discovered = client.getDiscoverResult();
  check('server/discover: supportedVersions has 2026-07-28 and the 2025 ones', JSON.stringify(discovered?.supportedVersions) === JSON.stringify([MODERN, '2025-11-25', '2025-06-18', '2025-03-26']), JSON.stringify(discovered?.supportedVersions));
  check('server/discover: serverInfo in _meta, name = brainstorm', client.getServerVersion()?.name === 'brainstorm', JSON.stringify(client.getServerVersion()));
  const info = client.getServerVersion() ?? {};
  check('server/discover: serverInfo has description, websiteUrl and icons (server.json\'s)', !!info.description && info.websiteUrl === 'https://brainstorm.world/developers/mcp' && info.icons?.length === 2, JSON.stringify(info));

  // The server card: no token, the registry's identity, this endpoint and its versions.
  const cardRes = await fetch(new URL('/mcp/server-card', MCP_URL.origin), { headers: { accept: 'application/mcp-server-card+json' } });
  const card = await cardRes.json();
  check('GET /mcp/server-card: 200 application/mcp-server-card+json, no token', cardRes.status === 200 && cardRes.headers.get('content-type') === 'application/mcp-server-card+json', `${cardRes.status} ${cardRes.headers.get('content-type')}`);
  check('server card: name, description, remotes[0] = this server with the discover versions', card.name === 'world.brainstorm/brainstorm' && card.description === info.description && card.remotes?.[0]?.type === 'streamable-http' && card.remotes?.[0]?.url === MCP_URL.href && JSON.stringify(card.remotes?.[0]?.supportedProtocolVersions) === JSON.stringify(discovered?.supportedVersions), JSON.stringify(card.remotes));
  const again = await fetch(new URL('/mcp/server-card', MCP_URL.origin), { headers: { 'if-none-match': cardRes.headers.get('etag') } });
  check('server card: If-None-Match with its ETag is 304', again.status === 304, `${again.status}`);
  const instructions = client.getInstructions() ?? '';
  const relayUrls = new Set(instructions.match(/\/mcp\/npub1[0-9a-z]+/g) ?? []);
  check('server/discover: instructions name the person', instructions.includes(nip19.npubEncode(pubkey)));
  check("server/discover: instructions name the person's Relay MCP URL and the House's", relayUrls.has(`/mcp/${nip19.npubEncode(pubkey)}`) && relayUrls.size === 2, [...relayUrls].join(' '));

  const { tools } = await client.listTools();
  check('2026-07-28 tools/list: the eleven v1 tools', tools.length === 11, tools.map((t) => t.name).join(', '));
  check('2026-07-28 tools/list: every tool has an object outputSchema', tools.every((t) => t.outputSchema?.type === 'object'));

  const calls = [
    ['my_preset', {}],
    ['my_graperank', {}],
    ['my_subscription', {}],
    ['my_support', {}],
    ['my_assistant', {}],
    ['brainstorm_profile', {}],
    ['brainstorm_trust', { pubkeys: [alice, bob] }],
    ['brainstorm_path', { to: bob }],
    ['brainstorm_connections', { kind: 'following' }],
    ['brainstorm_alerts', {}],
  ];
  const answers = {};
  for (const [name, args] of calls) {
    // The SDK validates structuredContent against the tool's outputSchema and
    // throws when it doesn't conform (or is missing from a non-error result).
    let result;
    try {
      result = await client.callTool({ name, arguments: args });
    } catch (e) {
      check(`2026-07-28 tools/call ${name}`, false, `${e}`);
      continue;
    }
    const text = result.content?.[0]?.text ?? '';
    if (result.isError) {
      check(`2026-07-28 tools/call ${name} (a tool error, as a result, no structuredContent)`, result.structuredContent === undefined, text.slice(0, 160));
      continue;
    }
    const same = JSON.stringify(result.structuredContent) === JSON.stringify(JSON.parse(text));
    check(`2026-07-28 tools/call ${name}: structuredContent, the same as the text`, same, (process.env.VERBOSE ? text : text.slice(0, 160)).replace(/\s+/g, ' '));
    answers[name] = result.structuredContent;
  }
  if (process.env.SEED_LOCAL === '1') {
    const trust = Object.fromEntries((answers.brainstorm_trust?.results ?? []).map((r) => [r.pubkey, r]));
    check('2026-07-28 brainstorm_trust ranks through the person (90, 40)', trust[alice]?.rank === 90 && trust[bob]?.rank === 40);
    check('2026-07-28 brainstorm_path finds me → alice → bob', answers.brainstorm_path?.reachable === true && answers.brainstorm_path?.hops === 2);
  }
  const unknownArg = await client.callTool({ name: 'my_preset', arguments: { nope: 1 } });
  check('2026-07-28: an unknown argument is a tool error', unknownArg.isError === true, unknownArg.content[0].text);

  // What the SDK never sends: the server's answers to malformed modern requests.
  const token = provider.saved.access_token;
  const v = { 'mcp-protocol-version': MODERN };
  let r = await rawModern(token, 'tools/list', {}, v);
  check('raw: no Mcp-Method is 400 HeaderMismatch (-32020)', r.status === 400 && r.body.error?.code === -32020, JSON.stringify(r.body));
  r = await rawModern(token, 'tools/call', { name: 'my_preset' }, { ...v, 'mcp-method': 'tools/call', 'mcp-name': 'my_support' });
  check('raw: an Mcp-Name not the body\'s is 400 -32020', r.status === 400 && r.body.error?.code === -32020, JSON.stringify(r.body));
  r = await rawModern(token, 'tools/list', {}, { 'mcp-protocol-version': '2099-01-01', 'mcp-method': 'tools/list' });
  check('raw: an unknown version is 400 UnsupportedProtocolVersion (-32022) listing the supported', r.status === 400 && r.body.error?.code === -32022 && r.body.error?.data?.supported?.[0] === MODERN, JSON.stringify(r.body));
  r = await rawModern(token, 'initialize', {}, { ...v, 'mcp-method': 'initialize' });
  check('raw: initialize in 2026-07-28 is 404 -32601', r.status === 404 && r.body.error?.code === -32601, JSON.stringify(r.body));
  r = await rawModern(token, 'tools/list', {}, { ...v, 'mcp-method': 'tools/list' });
  check('raw: tools/list carries resultType, ttlMs and cacheScope private', r.status === 200 && r.body.result?.resultType === 'complete' && r.body.result?.cacheScope === 'private' && typeof r.body.result?.ttlMs === 'number');
  await client.close();

  // The SDK's own probe: 'auto' finds the modern era by itself.
  const auto = new ModernClient({ name: 'brainstorm-sdk-check-auto', version: '1.0.0' }, { versionNegotiation: { mode: 'auto' } });
  await auto.connect(new ModernTransport(MCP_URL, { authProvider: provider }));
  check("2026-07-28: 'auto' negotiation probes server/discover and stays modern", auto.getProtocolEra() === 'modern' && auto.getNegotiatedProtocolVersion() === MODERN, `${auto.getProtocolEra()} ${auto.getNegotiatedProtocolVersion()}`);
  await auto.close();
}

main().catch((e) => {
  console.error('FAIL', e);
  process.exit(1);
});

