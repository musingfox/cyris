// The reader host's MCP endpoint, `POST /mcp`: a tenant's reader connects their own AI tool to it
// with the tenant's MCP token and reads their digest through one read-only tool, get_digest. Why a
// bearer per tenant, and what the endpoint answers and refuses:
// docs/decisions/0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md.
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
// The tool reads the tenant's object and the tenant's schedule in the registry, and nothing else: it
// writes no row, wakes no container and calls no model. An issue is named by a date and a time, never
// a period, and every answer that names issues opens with a block of the issue, the tenant's
// schedule and the next issue, and nothing else of the registry row (hosted_mcp_schedule.js,
// ADR-0068).

import { crossSite } from "./cross_site.js";
import { digestText } from "./hosted_digest_text.js";
import { answerBlock, answerZone, hourWindows, issueLabel, savedTime } from "./hosted_mcp_schedule.js";
import { newToken, tokenHash } from "./hosted_session.js";
import { translator } from "./hosted_settings.js";

export const MCP_PATH = "/mcp";

// The most bytes a request's body may hold. A get_digest call with its `_meta` is under 2 KB; the
// cap only refuses a body sent to make the Worker read and parse megabytes.
// grade A: thirty times the largest request this endpoint has a use for, far under a Worker's
// memory (ADR-0067).
export const MCP_BODY_LIMIT = 64 * 1024;

// How long a client may keep the answer of `tools/list` or `server/discover` fresh, the caching
// hint 2026-07-28 requires on both. Each is worded in the tenant's language, so each is `private`:
// a cache must not serve one token's answer to another.
// https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching
// grade A: the tool and its words change only with a deploy or the reader's language, and five
// minutes is the spec's own example (ADR-0067).
export const MCP_LIST_TTL_MS = 5 * 60 * 1000;
const CACHE_HINT = { ttlMs: MCP_LIST_TTL_MS, cacheScope: "private" };

// How many of the newest issues the answer's block lists, for the agent to ask for one.
// grade A: a week of two issues a day, a short line of text (ADR-0067).
export const MCP_RECENT_ISSUES = 14;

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
const SERVER_INFO = { name: "cyris", version: "1.0.0" };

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
const UNAUTHORIZED = () => answer({ error: "unauthorized" }, 401, { "WWW-Authenticate": 'Bearer realm="cyris"' });

// `deps`: `tenantFor(tokenHash)`, the tenant an active token opens or null (the registry's
// `mcpTenant`); `limit(tenant)`, whether the tenant may make another call now; `language(tenant)`,
// the catalog tag the tenant's language reaches; `issue(tenant, {date, windows, recent})`, the
// tenant's object's `digestIssue`; `schedule(tenant)`, the registry's schedule the hourly tick reads,
// `{times, timeZone}` or null (`registrySchedule`); and `log(what, fields)`, a log line that names
// no token.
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
  const token = bearerToken(request);
  if (!isMcpToken(token)) return UNAUTHORIZED();
  const tenant = await deps.tenantFor(await tokenHash(token));
  if (!tenant) return UNAUTHORIZED();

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
  const call = { request, tenant, id, method, params, deps };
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
async function modern({ request, tenant, id, method, params, deps }) {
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
  if (method === "tools/call" && headerValue(request.headers.get("Mcp-Name")) !== params.name) {
    return rpcError(id, HEADER_MISMATCH, "Mcp-Name does not match the tool named", { status: 400 });
  }
  const complete = (result) => rpcResult(id, { resultType: "complete", ...result, _meta: { [META_SERVER]: SERVER_INFO } });
  if (method === "server/discover") {
    const t = translator(await deps.language(tenant));
    return complete({
      ...CACHE_HINT,
      supportedVersions: [...MODERN_VERSIONS, ...LEGACY_VERSIONS],
      capabilities: { tools: {} },
      instructions: t("mcp.instructions"),
    });
  }
  if (method === "ping") return complete({});
  if (method === "tools/list") return complete({ ...CACHE_HINT, tools: [await tool(tenant, deps)] });
  if (method === "tools/call") return toolCall({ tenant, id, params, deps, done: complete });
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
async function initialize({ tenant, id, params, deps }) {
  const asked = params.protocolVersion;
  const t = translator(await deps.language(tenant));
  return rpcResult(id, {
    protocolVersion: LEGACY_VERSIONS.includes(asked) ? asked : LEGACY_VERSIONS[0],
    capabilities: { tools: {} },
    serverInfo: SERVER_INFO,
    instructions: t("mcp.instructions"),
  });
}

// A request after `initialize`: its revision is its MCP-Protocol-Version header. One with no header
// is a 2025-03-26 client's, which this endpoint does not serve, and is refused as 2026-07-28's
// server validation refuses a missing header. A header that names the current revision belongs to
// a request with `_meta`, so one without it is malformed.
async function legacy({ request, tenant, id, method, params, deps }) {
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
  if (method === "tools/list") return rpcResult(id, { tools: [await tool(tenant, deps)] });
  if (method === "tools/call") return toolCall({ tenant, id, params, deps, done: (result) => rpcResult(id, result) });
  return rpcError(id, METHOD_NOT_FOUND, `Method not found: ${method}`);
}

// The one tool, worded in the tenant's language.
async function tool(tenant, deps) {
  const t = translator(await deps.language(tenant));
  return {
    name: TOOL_NAME,
    title: t("mcp.tool_title"),
    description: t("mcp.tool_description"),
    inputSchema: {
      type: "object",
      properties: {
        date: { type: "string", pattern: "^\\d{4}-\\d{2}-\\d{2}$", description: t("mcp.param_date") },
        time: { type: "string", pattern: "^([01]\\d|2[0-3]):[0-5]\\d$", description: t("mcp.param_time") },
      },
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  };
}

// A calendar date written YYYY-MM-DD, which a reader URL's issue may be dated.
function isDate(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const day = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(day.getTime()) && day.toISOString().slice(0, 10) === value;
}

// A time of day written HH:MM, 00:00 to 23:59.
const isTime = (value) => typeof value === "string" && /^([01]\d|2[0-3]):[0-5]\d$/.test(value);

// get_digest: the issue the arguments name, or the latest, as text under the answer's block. An
// argument the tool does not take, or a value it cannot read, is a tool error the agent can correct;
// so is an issue that does not exist, which gives the block as an answer that finds the issue does.
// A tenant whose object cannot be read is told to try again, and the reason is logged with the
// tenant, never the token.
async function toolCall({ tenant, id, params, deps, done }) {
  if (params.name !== TOOL_NAME) return rpcError(id, INVALID_PARAMS, `Unknown tool: ${String(params.name)}`);
  const args = params.arguments ?? {};
  if (args === null || typeof args !== "object" || Array.isArray(args)) return rpcError(id, INVALID_PARAMS, "arguments is an object");
  const t = translator(await deps.language(tenant));
  const failed = (text) => done({ content: [{ type: "text", text }], isError: true });
  const extra = Object.keys(args).find((name) => name !== "date" && name !== "time");
  if (extra !== undefined) return failed(t("mcp.refused_argument", { name: extra }));
  const date = args.date ?? null;
  const time = args.time ?? null;
  if (date !== null && !isDate(date)) return failed(t("mcp.refused_date", { value: String(date) }));
  if (time !== null && !isTime(time)) return failed(t("mcp.refused_time", { value: String(time) }));
  if (time !== null && date === null) return failed(t("mcp.refused_time_alone"));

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
  let found;
  try {
    const windows = time === null ? null : hourWindows(date, time, zone);
    found = await deps.issue(tenant, { date, windows, recent: MCP_RECENT_ISSUES });
  } catch (error) {
    deps.log("mcp get_digest unreadable", { tenant, error: String(error?.message ?? error) });
    return failed(t("mcp.unreadable"));
  }
  const block = (issue) => answerBlock({ issue, recent: found.recent, schedule, unreadable, now: new Date() });
  if (!found.issue) {
    deps.log("mcp get_digest", { tenant, date, time, found: false });
    const asked = [date && `date=${date}`, time && `time=${time}`].filter(Boolean).join(" ");
    return failed([block(null), found.recent.length ? t("mcp.no_issue", { asked }) : t("mcp.no_issue_yet")].join("\n"));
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
  return done({ content: [{ type: "text", text }], isError: false });
}
