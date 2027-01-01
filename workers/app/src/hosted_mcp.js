// The reader host's MCP endpoint, `POST /mcp`: a tenant's reader connects their own AI tool to it
// with the tenant's MCP token and reads their digest through the read-only tools get_digest and
// search_articles (hosted_mcp_search.js, ADR-0086). A token made since ADR-0076 also manages the
// tenant's sources, through list_sources, add_sources and remove_sources (hosted_mcp_sources.js): a
// token made before it has no mark and keeps to the two that read, and a call of a source tool by it
// is a tool error that writes and reads nothing. Why a bearer per tenant, and what the endpoint
// answers and refuses:
// docs/decisions/0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md,
// docs/decisions/0076-an-agent-manages-a-hosted-readers-sources-over-mcp.md.
// No workerd-only imports: vitest runs this under Node.
//
// It is Streamable HTTP without state, and serves both eras of the protocol on one path: a request
// that carries its version in `_meta` is served by the current revision, 2026-07-28; `initialize`
// and the requests after it are served by the revision the client named, 2025-11-25 or 2025-06-18,
// with no session. 2025-03-26 is not served: it requires a server to take JSON-RPC batches, which
// this endpoint refuses. No session id is made or read, GET and DELETE are 405, and every
// answer is one JSON body, never a stream.
// https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
// https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning#backward-compatibility-with-initialization-based-versions
//
// The token alone names the tenant: no argument, header or path does, so no request reaches another
// tenant's digest. A missing, malformed, unknown or revoked token, and the token of a tenant that is
// not active, all get one 401, the same bytes. The token is never logged, and no answer carries it.
// get_digest reads the tenant's object and the tenant's schedule in the registry, and nothing else:
// it wakes no container and calls no model, and its one write is a row of the tenant's own
// `reading_views`, channel `mcp`, when it answers an issue (ADR-0077); a call that answers none
// writes nothing, and a record that fails changes nothing the caller sees. search_articles reads the
// tenant's published issues, `stored_articles` for the published dates of what it answers, and the
// schedule, and writes nothing. add_sources and remove_sources are the other writes, to the tenant's
// `sources` and no other table, and the one fetch is add_sources's check of a new feed. get_digest takes one optional time, `at`,
// and reads the newest issue saved at or before it, now when it is left out; an issue is named by a
// date and a time, never a period, and every answer opens with a block of the instant it is as of,
// the issue and its link, the tenant's schedule and the next issue, and nothing else of the registry
// row (hosted_mcp_schedule.js, ADR-0068).
//
// While the forwarding flag is on for the tenant (hosted_flags.js, ADR-0124), a token that manages
// sources also gets get_forwarding_setup (hosted_mcp_forwarding.js), which reads the tenant's
// newsletter address from the registry and writes nothing; while it is off the tool is not listed and
// a call of it is an unknown tool's.
//
// The same endpoint lists three prompts a reader picks in their AI tool, whats_new, read_about and, for a
// token that manages sources, find_sources (hosted_mcp_prompts.js); they write and log nothing of the reader's text.
//
// While the Worker has OAuth (hosted_oauth.js, ADR-0084), a token that is not an MCP token may be an
// OAuth grant's, which opens what a token that manages sources opens, for the tenant the
// grant names; every refusal's 401 then names the metadata a client finds the authorization
// server by. Without it, nothing here changes.

import { crossSite } from "./cross_site.js";
import { digestText } from "./hosted_digest_text.js";
import { SEARCH_TOOL, callSearchTool, searchTool } from "./hosted_mcp_search.js";
import { getPrompt, promptList } from "./hosted_mcp_prompts.js";
import { callSourceTool, SOURCE_TOOLS, sourceTools, WRITE_TOOLS } from "./hosted_mcp_sources.js";
import { FORWARDING_TOOL, callForwardingTool, forwardingTool } from "./hosted_mcp_forwarding.js";
import { answerBlock, answerZone, instantLabel, issueLabel, parseAt, savedTime } from "./hosted_mcp_schedule.js";
import { newToken, tokenHash } from "./hosted_session.js";
import { translator } from "./hosted_settings.js";

export const MCP_PATH = "/mcp";

// The most bytes a request's body may hold. A get_digest call with its `_meta` is under 2 KB, and an
// add_sources call of the most feeds with ordinary addresses is a few KB; the cap only refuses a body
// sent to make the Worker read and parse megabytes, so a call of many addresses near the policy's
// longest is refused 413 and goes in two.
// grade A: far over any ordinary request this endpoint has a use for, far under a Worker's
// memory (ADR-0067, ADR-0076).
export const MCP_BODY_LIMIT = 64 * 1024;

// How long a client may keep the answer of `tools/list` or `server/discover` fresh, the caching
// hint 2026-07-28 requires on both. Each is worded in the tenant's language, so each is `private`:
// a cache must not serve one token's answer to another.
// https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching
// grade A: the tools and their words change only with a deploy, the reader's language, or a flag the
// operator switches for the tenant (ADR-0124), none of them often enough that five minutes stale
// matters, and five minutes is the spec's own example (ADR-0067).
export const MCP_LIST_TTL_MS = 5 * 60 * 1000;
const CACHE_HINT = { ttlMs: MCP_LIST_TTL_MS, cacheScope: "private" };

// The protocol revisions this endpoint serves: the current one, by per-request `_meta`, and the
// two before it, by `initialize`. Not 2025-03-26, whose servers MUST take a JSON-RPC batch: a
// request after `initialize` with no MCP-Protocol-Version header is that revision's, and is
// refused, as 2026-07-28's transport says a server that does not serve it must.
// grade A: each revision is a branch the code compares (ADR-0067).
export const MODERN_VERSIONS = ["2026-07-28"];
export const LEGACY_VERSIONS = ["2025-11-25", "2025-06-18"];

// A token's own prefix, so a secret scanner can name one found in a file, and no session token,
// which has none, is ever taken for one.
// grade A: the shape the registry's hash is made from; changing it ends every token (ADR-0067).
export const MCP_TOKEN_PREFIX = "cyris_mcp_";
const TOKEN = /^cyris_mcp_[A-Za-z0-9_-]{43}$/;

// A new MCP token: the prefix and 32 random bytes, base64url, as a session token is made.
export const newMcpToken = () => `${MCP_TOKEN_PREFIX}${newToken()}`;
export const isMcpToken = (value) => typeof value === "string" && TOKEN.test(value);

// The line a reader runs to connect Claude Code to `endpoint` with `token`, by its `http`
// transport and an `Authorization` header: what the reader's page and the operator's route show.
export const connectCommand = (endpoint, token) =>
  `claude mcp add --transport http cyris ${endpoint} --header "Authorization: Bearer ${token}"`;

// The token an `Authorization: Bearer <token>` header carries, or null for any other header.
export function bearerToken(request) {
  const match = /^Bearer[ \t]+(\S+)[ \t]*$/i.exec(request.headers.get("Authorization") ?? "");
  return match ? match[1] : null;
}

// The Workers Rate Limiting binding that caps one tenant's calls (wrangler.hosted.toml
// `[[ratelimits]]`, which holds the cap); hosted.js asks it with the tenant as the key, after the
// token is checked.
export const MCP_LIMIT = "MCP_LIMIT";

export const TOOL_NAME = "get_digest";

// The most characters of a bad `at` an error repeats back, so a long value is not echoed whole.
// grade A: far over any date-time, far under the body cap (ADR-0068).
const MAX_ECHO = 64;
const SERVER_INFO = { name: "cyris", version: "1.0.0" };
// The tools, and the prompts a reader picks (hosted_mcp_prompts.js), neither with a list-changed notice:
// an answer is whole and no stream is opened.
const CAPABILITIES = { tools: {}, prompts: {} };

// The `_meta` keys and the error codes this endpoint reads and answers with, from the 2026-07-28
// schema.
const META_VERSION = "io.modelcontextprotocol/protocolVersion";
const META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities";
const META_SERVER = "io.modelcontextprotocol/serverInfo";
const PARSE_ERROR = -32700;
const INVALID_REQUEST = -32600;
const METHOD_NOT_FOUND = -32601;
const INVALID_PARAMS = -32602;
const HEADER_MISMATCH = -32020;
const UNSUPPORTED_VERSION = -32022;

const HEADERS = { "Content-Type": "application/json", "Cache-Control": "no-store" };
const answer = (body, status = 200, headers = {}) =>
  new Response(body === null ? null : JSON.stringify(body), { status, headers: { ...HEADERS, ...headers } });
const rpcResult = (id, result) => answer({ jsonrpc: "2.0", id, result });
const rpcError = (id, code, message, { status = 200, data } = {}) =>
  answer({ jsonrpc: "2.0", ...(id === undefined ? {} : { id }), error: { code, message, ...(data ? { data } : {}) } }, status);

// The one answer for every request whose token opens nothing: the same status, header and body
// whatever was wrong with it, so no answer tells a revoked token from one never issued, or an
// active tenant from a paused one.
const UNAUTHORIZED = (challenge = 'Bearer realm="cyris"') => answer({ error: "unauthorized" }, 401, { "WWW-Authenticate": challenge });

// `deps`: `tenantFor(tokenHash)`, `{tenant, manages_sources}` for the tenant an active token opens, or
// null (the registry's `mcpTenant`); `oauth`, optional, `{grant(token), challenge}`: the tenant an
// OAuth grant's token opens, `{tenant, manages_sources}` or null (hosted_oauth.js `grantTenant`),
// and the `WWW-Authenticate` every 401 then carries; `sources`, what hosted_mcp_sources.js's tools take; `limit(tenant)`, whether the tenant may make another call now; `language(tenant)`,
// the catalog tag the tenant's interface language reaches, which words the tools and the layers' labels, never an issue's own text (ADR-0102); `issue(tenant, {at})`, the
// tenant's object's `digestIssue`, `at` in whole seconds since the epoch; `search(tenant, asked)`,
// the tenant's object's `searchArticles`; `schedule(tenant)`, the registry's schedule the hourly tick reads,
// `{times, timeZone}` or null (`registrySchedule`); `read(tenant, {date, period})`, optional, the
// tenant's object's `recordMcpReading`, called once an issue is answered; `forwarding(tenant)`, optional,
// whether the forwarding flag is on for the tenant (hosted_flags.js `flagOn`), and `address(tenant)`,
// the tenant's newsletter address or null (hosted_inbox.js `inboxAddress`), which get_forwarding_setup
// reads; and `log(what, fields)`, a log line that names no token.
export async function handleMcp(request, deps) {
  // A request a browser sent from another site, or from a sandboxed page, which says `Origin:
  // null`: the spec's guard against a page reaching the endpoint through the reader's browser.
  // An agent sends no Origin.
  if (crossSite(request)) return rpcError(undefined, INVALID_REQUEST, "Origin not allowed", { status: 403 });
  if (request.method !== "POST") {
    return answer({ error: "the MCP endpoint takes POST; it opens no stream and holds no session" }, 405, { Allow: "POST" });
  }
  if (Number(request.headers.get("Content-Length") ?? 0) > MCP_BODY_LIMIT) return tooLarge();

  // The token first, before the body is read: a request that opens nothing costs one hash and,
  // for a token of the right shape, one read of the registry.
  const refused = () => UNAUTHORIZED(deps.oauth?.challenge);
  const token = bearerToken(request);
  let opened = null;
  if (isMcpToken(token)) opened = await deps.tenantFor(await tokenHash(token));
  else if (token !== null && deps.oauth) opened = await deps.oauth.grant(token);
  // Anything but a tenant id fails closed, as a registry from before the mark answers a bare id.
  if (typeof opened?.tenant !== "string" || opened.tenant === "") return refused();
  const { tenant } = opened;
  const manages = opened.manages_sources === true;

  const text = await boundedText(request);
  if (text === null) return tooLarge();
  let message;
  try {
    message = JSON.parse(text);
  } catch {
    return rpcError(null, PARSE_ERROR, "the body is not JSON", { status: 400 });
  }
  if (Array.isArray(message)) return rpcError(null, INVALID_REQUEST, "send one JSON-RPC message per POST, not a batch", { status: 400 });
  if (message === null || typeof message !== "object" || message.jsonrpc !== "2.0") {
    return rpcError(null, INVALID_REQUEST, "the body is not a JSON-RPC 2.0 message", { status: 400 });
  }
  // A notification, or a response a client of an earlier revision may send, is taken and needs no
  // answer.
  if (!Object.hasOwn(message, "id")) return answer(null, 202);
  if (!Object.hasOwn(message, "method") && (Object.hasOwn(message, "result") || Object.hasOwn(message, "error"))) {
    return answer(null, 202);
  }
  const { id, method } = message;
  if ((typeof id !== "string" && typeof id !== "number") || typeof method !== "string") {
    return rpcError(null, INVALID_REQUEST, "a request has a string or number id and a method", { status: 400 });
  }
  const params = message.params ?? {};
  if (params === null || typeof params !== "object" || Array.isArray(params)) {
    return rpcError(id, INVALID_PARAMS, "params is an object", { status: 400 });
  }
  if (!(await deps.limit(tenant))) {
    return answer({ error: "too many calls; try again in a minute" }, 429, { "Retry-After": "60" });
  }
  const call = { request, tenant, manages, id, method, params, deps };
  if (method === "initialize") return initialize(call);
  return params._meta && Object.hasOwn(params._meta, META_VERSION) ? modern(call) : legacy(call);
}

const tooLarge = () => rpcError(null, INVALID_REQUEST, `the body is over ${MCP_BODY_LIMIT} bytes`, { status: 413 });

// The body as text, or null once it passes MCP_BODY_LIMIT bytes, which a request without a
// Content-Length, or one that understated it, still cannot get past.
async function boundedText(request) {
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MCP_BODY_LIMIT) {
      await reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, at);
    at += chunk.byteLength;
  }
  return new TextDecoder().decode(bytes);
}

// A request of the current revision: its version, its capabilities and its mirrored headers are
// checked as the transport says, and the result carries `resultType` and the server's identity.
async function modern({ request, tenant, manages, id, method, params, deps }) {
  const meta = params._meta;
  const version = meta[META_VERSION];
  if (typeof version !== "string") return rpcError(id, INVALID_PARAMS, `${META_VERSION} is a string`, { status: 400 });
  if (request.headers.get("MCP-Protocol-Version") !== version) {
    return rpcError(id, HEADER_MISMATCH, "MCP-Protocol-Version does not match the request's protocol version", { status: 400 });
  }
  if (!MODERN_VERSIONS.includes(version)) {
    const data = { supported: [...MODERN_VERSIONS, ...LEGACY_VERSIONS], requested: version };
    return rpcError(id, UNSUPPORTED_VERSION, "Unsupported protocol version", { status: 400, data });
  }
  const capabilities = meta[META_CAPABILITIES];
  if (capabilities === null || typeof capabilities !== "object" || Array.isArray(capabilities)) {
    return rpcError(id, INVALID_PARAMS, `${META_CAPABILITIES} is required`, { status: 400 });
  }
  if (request.headers.get("Mcp-Method") !== method) {
    return rpcError(id, HEADER_MISMATCH, "Mcp-Method does not match the request's method", { status: 400 });
  }
  if ((method === "tools/call" || method === "prompts/get") && headerValue(request.headers.get("Mcp-Name")) !== params.name) {
    return rpcError(id, HEADER_MISMATCH, "Mcp-Name does not match the name in the request", { status: 400 });
  }
  const complete = (result) => rpcResult(id, { resultType: "complete", ...result, _meta: { [META_SERVER]: SERVER_INFO } });
  if (method === "server/discover") {
    const t = translator(await deps.language(tenant));
    return complete({
      ...CACHE_HINT,
      supportedVersions: [...MODERN_VERSIONS, ...LEGACY_VERSIONS],
      capabilities: CAPABILITIES,
      instructions: instructions(t, manages),
    });
  }
  if (method === "ping") return complete({});
  if (method === "tools/list") return complete({ ...CACHE_HINT, tools: await tools(tenant, manages, deps) });
  if (method === "tools/call") return toolCall({ request, tenant, manages, id, params, deps, done: complete });
  if (method === "prompts/list") return complete({ ...CACHE_HINT, prompts: await prompts(tenant, manages, deps) });
  if (method === "prompts/get") return promptCall({ tenant, manages, id, params, deps, done: complete });
  return rpcError(id, METHOD_NOT_FOUND, `Method not found: ${method}`, { status: 404 });
}

// A header value the transport may Base64-encode: `=?base64?<value>?=`, decoded as UTF-8.
function headerValue(raw) {
  const encoded = /^=\?base64\?([A-Za-z0-9+/=]*)\?=$/.exec(raw ?? "");
  if (!encoded) return raw;
  try {
    return new TextDecoder().decode(Uint8Array.from(atob(encoded[1]), (c) => c.charCodeAt(0)));
  } catch {
    return null;
  }
}

// `initialize`, which only a client of an earlier revision sends: the revision it named when this
// endpoint serves it, else the newest earlier one, and no session.
async function initialize({ tenant, manages, id, params, deps }) {
  const asked = params.protocolVersion;
  const t = translator(await deps.language(tenant));
  return rpcResult(id, {
    protocolVersion: LEGACY_VERSIONS.includes(asked) ? asked : LEGACY_VERSIONS[0],
    capabilities: CAPABILITIES,
    serverInfo: SERVER_INFO,
    instructions: instructions(t, manages),
  });
}

// What the server tells the agent: what Cyris is, when and how to use the tools that read, and the
// digest's caution, its first 512 characters standing alone; and for a token that manages sources
// how to tend them (ADR-0076), so a read-only token's names no tool it cannot call.
const instructions = (t, manages) => (manages ? `${t("mcp.instructions")} ${t("mcp.instructions_sources")}` : t("mcp.instructions"));

// A request after `initialize`: its revision is its MCP-Protocol-Version header. One with no header
// is a 2025-03-26 client's, which this endpoint does not serve, and is refused as 2026-07-28's
// server validation refuses a missing header. A header that names the current revision belongs to
// a request with `_meta`, so one without it is malformed.
async function legacy({ request, tenant, manages, id, method, params, deps }) {
  const version = request.headers.get("MCP-Protocol-Version");
  if (version === null) {
    const data = { supported: [...MODERN_VERSIONS, ...LEGACY_VERSIONS] };
    return rpcError(id, HEADER_MISMATCH, "MCP-Protocol-Version is required; 2025-03-26 is not served", { status: 400, data });
  }
  if (MODERN_VERSIONS.includes(version)) {
    return rpcError(id, INVALID_PARAMS, `a ${version} request carries ${META_VERSION} in params._meta`, { status: 400 });
  }
  if (!LEGACY_VERSIONS.includes(version)) {
    const data = { supported: [...MODERN_VERSIONS, ...LEGACY_VERSIONS], requested: version };
    return rpcError(id, INVALID_REQUEST, "Unsupported protocol version", { status: 400, data });
  }
  if (method === "ping") return rpcResult(id, {});
  if (method === "tools/list") return rpcResult(id, { tools: await tools(tenant, manages, deps) });
  if (method === "tools/call") return toolCall({ request, tenant, manages, id, params, deps, done: (result) => rpcResult(id, result) });
  if (method === "prompts/list") return rpcResult(id, { prompts: await prompts(tenant, manages, deps) });
  if (method === "prompts/get") return promptCall({ tenant, manages, id, params, deps, done: (result) => rpcResult(id, result) });
  return rpcError(id, METHOD_NOT_FOUND, `Method not found: ${method}`);
}

// The tools `manages` lets the token call, worded in the tenant's language: the two that read the
// tenant's issues for every token, and the source tools for one that manages sources, with the
// forwarding tool after them while its flag is on for the tenant.
async function tools(tenant, manages, deps) {
  const t = translator(await deps.language(tenant));
  const reads = [await tool(tenant, deps), searchTool(t)];
  if (!manages) return reads;
  return [...reads, ...sourceTools(t), ...((await forwardingOn(tenant, deps)) ? [forwardingTool(t)] : [])];
}

// Whether the forwarding flag is on for the tenant: false with no way to ask, as for a test's deps.
const forwardingOn = async (tenant, deps) => typeof deps.forwarding === "function" && (await deps.forwarding(tenant)) === true;

// The prompts `manages` lets the token use, worded in the tenant's language.
async function prompts(tenant, manages, deps) {
  return promptList(translator(await deps.language(tenant)), manages);
}

// `prompts/get`: the prompt filled in with its arguments, or the invalid-params error. What was
// asked for is logged by name alone, never an argument, which is the reader's own text.
async function promptCall({ tenant, manages, id, params, deps, done }) {
  const t = translator(await deps.language(tenant));
  const got = getPrompt(params.name, params.arguments ?? {}, { t, manages });
  if (got.error) return rpcError(id, INVALID_PARAMS, got.error);
  deps.log("mcp prompts/get", { tenant, prompt: params.name });
  return done(got.result);
}

// get_digest, worded in the tenant's language.
async function tool(tenant, deps) {
  const t = translator(await deps.language(tenant));
  return {
    name: TOOL_NAME,
    title: t("mcp.tool_title"),
    description: t("mcp.tool_description"),
    inputSchema: {
      type: "object",
      properties: {
        at: { type: "string", description: t("mcp.param_at") },
      },
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  };
}

// Records that `issue`, a `digests` row, was answered to the tenant's agent (ADR-0077). A record that
// fails, or has nowhere to go, is an answer with no record, never an answer that changes: the
// reader's agent asked for the digest, not for this.
async function recordReading(tenant, issue, deps) {
  if (typeof deps.read !== "function") return;
  try {
    await deps.read(tenant, { date: issue.date, period: issue.period });
  } catch (error) {
    deps.log("mcp reading not recorded", { tenant, error: String(error?.message ?? error) });
  }
}

// get_digest: the issue that was newest at `at`, or now, as text under the answer's block. An
// argument the tool does not take, or an `at` it cannot read, is a tool error the agent can correct;
// so is a time before the first issue, which gives the block as an answer that finds no issue. A
// tenant whose object cannot be read is told to try again, and the reason is logged with the tenant,
// never the token.
async function toolCall({ request, tenant, manages, id, params, deps, done }) {
  const isSourceTool = SOURCE_TOOLS.includes(params.name);
  // The flag is asked only for a call of its tool; off, the tool is unknown, whatever the token.
  const isForwarding = params.name === FORWARDING_TOOL && (await forwardingOn(tenant, deps));
  if (params.name !== TOOL_NAME && params.name !== SEARCH_TOOL && !isSourceTool && !isForwarding) return rpcError(id, INVALID_PARAMS, `Unknown tool: ${String(params.name)}`);
  const args = params.arguments ?? {};
  if (args === null || typeof args !== "object" || Array.isArray(args)) return rpcError(id, INVALID_PARAMS, "arguments is an object");
  const t = translator(await deps.language(tenant));
  const failed = (text) => done({ content: [{ type: "text", text }], isError: true });
  if (isSourceTool) {
    if (!manages) return failed(t("mcp.sources_old_token"));
    try {
      return done(await callSourceTool(params.name, args, { tenant, t, deps }));
    } catch (error) {
      // A write's error can carry a feed address or a name, which no log line holds (ADR-0076): only
      // its class. A read's cannot, so its message is logged.
      const why = WRITE_TOOLS.includes(params.name) ? String(error?.name ?? "Error") : String(error?.message ?? error);
      deps.log("mcp source tool failed", { tenant, tool: params.name, error: why });
      return failed(t("mcp.sources_unreadable"));
    }
  }
  if (isForwarding) {
    if (!manages) return failed(t("mcp.forwarding_old_token"));
    try {
      return done(await callForwardingTool(args, { tenant, t, deps }));
    } catch (error) {
      // Only the error's class: a message could carry the address, which no log line holds.
      deps.log("mcp get_forwarding_setup unreadable", { tenant, error: String(error?.name ?? "Error") });
      return failed(t("mcp.forwarding_unreadable"));
    }
  }
  if (params.name === SEARCH_TOOL) {
    try {
      return done(await callSearchTool(args, { tenant, t, origin: new URL(request.url).origin, deps }));
    } catch (error) {
      deps.log("mcp search_articles unreadable", { tenant, error: String(error?.message ?? error) });
      return failed(t("mcp.unreadable"));
    }
  }
  const extra = Object.keys(args).find((name) => name !== "at");
  if (extra !== undefined) return failed(t("mcp.refused_argument", { name: extra }));
  const now = new Date();
  const given = args.at ?? null;

  // The tenant's schedule, from the registry: unreadable is not the same as none.
  let schedule = null;
  let unreadable = false;
  try {
    schedule = await deps.schedule(tenant);
  } catch (error) {
    deps.log("mcp get_digest schedule unreadable", { tenant, error: String(error?.message ?? error) });
    unreadable = true;
  }
  const zone = unreadable ? answerZone(null) : answerZone(schedule);
  const asOf = given === null ? now : parseAt(given, zone);
  if (asOf === null) return failed(t("mcp.refused_at", { value: String(given).slice(0, MAX_ECHO) }));

  let found;
  try {
    found = await deps.issue(tenant, { at: Math.floor(asOf.getTime() / 1000) });
  } catch (error) {
    deps.log("mcp get_digest unreadable", { tenant, error: String(error?.message ?? error) });
    return failed(t("mcp.unreadable"));
  }
  const block = (issue) =>
    answerBlock({ asOf, issue, origin: new URL(request.url).origin, next: found.next, schedule, unreadable });
  if (!found.issue) {
    deps.log("mcp get_digest", { tenant, as_of: asOf.toISOString(), found: false });
    const first = found.first ? t("mcp.first_issue", { first: issueLabel(found.first, zone) }) : null;
    return failed([block(null), t("mcp.no_issue", { as_of: instantLabel(asOf, zone) }), first].filter(Boolean).join("\n"));
  }
  let content;
  try {
    content = JSON.parse(found.issue.content);
  } catch {
    content = null;
  }
  if (content === null || typeof content !== "object") {
    deps.log("mcp get_digest unreadable issue", { tenant, date: found.issue.date, time: savedTime(found.issue.saved_at, zone) });
    return failed(t("mcp.unreadable_issue"));
  }
  const text = [block(found.issue), digestText({ ...content, date: found.issue.date }, t, savedTime(found.issue.saved_at, zone))].join("\n");
  deps.log("mcp get_digest", { tenant, issue: issueLabel(found.issue, zone), found: true, chars: text.length });
  await recordReading(tenant, found.issue, deps);
  return done({ content: [{ type: "text", text }], isError: false });
}
