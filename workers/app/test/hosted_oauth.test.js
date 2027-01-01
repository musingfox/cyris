import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import worker from "../src/hosted.js";
import { seedTenant } from "../src/hosted_seed.js";
import { translator } from "../src/hosted_settings.js";
import { CONSENT_TTL_MS, FORM_TOKEN_HEADER, SESSION_COOKIE, SESSION_TTL_MS, formToken, tokenHash } from "../src/hosted_session.js";
import { RESUME_MAX_CHARS, oauthServer } from "../src/hosted_oauth.js";
import { MCP_FORWARDING_FLAG } from "../src/hosted_flags.js";
import { FORWARDING_TOOL } from "../src/hosted_mcp_forwarding.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { EMPTY_FEED, answer as served } from "./feed_server.js";
import { FakeHTMLRewriter } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// OAuth for /mcp (ADR-0084, ADR-0085, ADR-0088), over the hosted Worker's real routes, the real registry and the real
// tenant objects, with the library itself. Only the KV namespace, the client's metadata document
// (its one fetch), the Access certs and the runtime's waitUntil are stand-ins.
const DOMAIN = "app.cyris.example";
const ORIGIN = "https://" + DOMAIN;
const RESOURCE = ORIGIN + "/mcp";
const MODERN = "2026-07-28";
const CLIENT_ID = "https://agent.example/oauth/client.json";
const CALLBACK = "https://agent.example/callback";
// A native client's callback, whose URL has no origin, only a scheme.
const APP_CALLBACK = "agentapp://oauth/callback";
// The callback grok.com registers with (ADR-0085).
const GROK_CALLBACK = "https://grok.com/connectors-oauth-exchange-code/";
// A CIMD client whose callback is on another host than its document, as Gemini's web app's is.
const GEMINI_ID = "https://accountlinking.google.com/clientidmetadata/user_bound_provider/example";
const GEMINI_CALLBACK = "https://oauth-redirect.googleusercontent.com/r/example";
const t = translator("en");
// A line as the page writes it, escaped.
const html = (text) => text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// Workers KV as the library uses it: values by key, each with its metadata and expiry, and a list
// by prefix.
function memoryKv() {
  const held = new Map();
  const live = (key) => {
    const entry = held.get(key);
    if (entry && entry.expires !== null && entry.expires <= Date.now()) held.delete(key);
    return held.get(key);
  };
  return {
    held,
    async get(key, options) {
      const entry = live(key);
      if (!entry) return null;
      const type = typeof options === "string" ? options : options?.type;
      return type === "json" ? JSON.parse(entry.value) : entry.value;
    },
    async put(key, value, { expirationTtl, expiration, metadata } = {}) {
      const expires = expirationTtl ? Date.now() + expirationTtl * 1000 : expiration ? expiration * 1000 : null;
      held.set(key, { value: String(value), metadata: metadata ?? null, expires });
    },
    async delete(key) {
      held.delete(key);
    },
    async list({ prefix = "", limit = 1000 } = {}) {
      const keys = [...held.keys()].filter((key) => key.startsWith(prefix) && live(key)).sort().slice(0, limit);
      return { keys: keys.map((name) => ({ name, metadata: held.get(name).metadata })), list_complete: true, cursor: "" };
    },
  };
}

// The client's Client ID Metadata Document, served at its own URL, as a public client.
const CLIENT_DOCUMENT = {
  client_id: CLIENT_ID,
  client_name: "Example Agent",
  redirect_uris: [CALLBACK, APP_CALLBACK],
  grant_types: ["authorization_code", "refresh_token"],
  response_types: ["code"],
  token_endpoint_auth_method: "none",
};
const DOCUMENTS = new Map([
  [CLIENT_ID, CLIENT_DOCUMENT],
  [GEMINI_ID, { ...CLIENT_DOCUMENT, client_id: GEMINI_ID, client_name: "Gemini", redirect_uris: [GEMINI_CALLBACK] }],
]);

let bound;
let ctx;
let logged;
let fetched;

beforeEach(async () => {
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
  // The compatibility flag wrangler.hosted.toml sets, which the library reads before it fetches a
  // client's document.
  vi.stubGlobal("Cloudflare", { compatibilityFlags: { global_fetch_strictly_public: true } });
  fetched = [];
  vi.stubGlobal("fetch", async (input) => {
    const url = String(input instanceof Request ? input.url : input);
    fetched.push(url);
    if (DOCUMENTS.has(url)) return Response.json(DOCUMENTS.get(url));
    // A feed add_sources adds is fetched once before it is saved (ADR-0113): each answers a feed.
    if (/^https:\/\/[a-z]+\.example\.org\/feed$/.test(url)) return served(EMPTY_FEED)();
    return new Response("not found", { status: 404 });
  });
  logged = [];
  for (const level of ["log", "info", "warn", "error", "debug"]) {
    vi.spyOn(console, level).mockImplementation((...args) => {
      logged.push(args);
    });
  }
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: "m" + this.sent.length };
    },
  };
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL, OAUTH_KV: memoryKv() };
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: crypto.randomUUID() + ".team.example",
    CYRIS_ACCESS_AUD: "AUD-OAUTH",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  const registry = tenantRegistry(env);
  for (const tenant of ["alpha", "bravo"]) {
    await registry.register(tenant);
    await seedTenant({
      db: bound.TENANT_DB.getByName(tenant),
      tenant,
      schemaSql: SCHEMA_SQL,
      hostedSchemaSql: HOSTED_SCHEMA_SQL,
      startingValues: STARTING_VALUES,
      seed: SEED,
      catalog: FEED_CATALOG,
      schedule: { times: ["08:00"], timeZone: "UTC" },
    });
  }
  await registry.invite("alpha", "ana@example.com");
  await registry.invite("bravo", "bea@example.com");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

const db = (tenant) => bound.TENANT_DB.getByName(tenant);
const urls = async (tenant) => (await db(tenant).query("SELECT url FROM sources WHERE url IS NOT NULL ORDER BY url", [])).rows.map((row) => row.url);

async function fetchWorker(request) {
  const response = await worker.fetch(request, env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

// The `name=value` of each cookie a response sets, keyed by name.
const setCookies = (response) =>
  Object.fromEntries(response.headers.getSetCookie().map((cookie) => cookie.split(";")[0].split(/=(.*)/s).slice(0, 2)));
const cookieHeader = (jar) =>
  Object.entries(jar)
    .filter(([, value]) => value !== "")
    .map(([name, value]) => `${name}=${value}`)
    .join("; ");

const FORM = { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" };

// The reader signs in at /login with `next`, opens the mailed link and presses it: answers the
// session cookie, the mail, and where the press sent them.
async function signIn(email, { next, jar = {} } = {}) {
  const asked = new URLSearchParams({ email });
  if (next) asked.set("next", next);
  await fetchWorker(new Request(ORIGIN + "/login", { method: "POST", headers: FORM, body: asked.toString() }));
  const mail = bound.MAIL.sent.at(-1);
  const [, query, token] = /\/login\/confirm(\?[^#\s]*)?#([A-Za-z0-9_-]{43})/.exec(mail.text);
  const back = new URLSearchParams(query ?? "").get("next");
  const form = new URLSearchParams({ token });
  if (back) form.set("next", back);
  const confirmed = await fetchWorker(
    new Request(ORIGIN + "/login/confirm", { method: "POST", headers: { ...FORM, Cookie: cookieHeader(jar) }, body: form.toString() }),
  );
  return { session: setCookies(confirmed)[SESSION_COOKIE], mail, location: confirmed.headers.get("Location") };
}

const base64url = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");

// A PKCE pair, and the authorization request a client opens in the reader's browser.
async function pkce() {
  const verifier = base64url(crypto.getRandomValues(new Uint8Array(32)));
  const challenge = base64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
  return { verifier, challenge };
}
const authorizeQuery = (challenge, state = "state-1", { clientId = CLIENT_ID, redirectUri = CALLBACK } = {}) =>
  new URLSearchParams({
    response_type: "code",
    client_id: clientId,
    redirect_uri: redirectUri,
    state,
    code_challenge: challenge,
    code_challenge_method: "S256",
    resource: RESOURCE,
    scope: "mcp",
  }).toString();

const get = (path, jar = {}) => fetchWorker(new Request(ORIGIN + path, { headers: { Cookie: cookieHeader(jar) } }));

// The consent card for `query`, shown to `session`: the page, the handle and form token its form
// carries, and the cookie jar it binds the handle to.
async function consent(session, query) {
  const jar = { [SESSION_COOKIE]: session };
  const shown = await get("/authorize?" + query, jar);
  const html = await shown.text();
  Object.assign(jar, setCookies(shown));
  const field = (name) => new RegExp(`name="${name}" value="([^"]*)"`).exec(html)?.[1];
  return { shown, html, jar, handle: field("handle"), form: field("form") };
}

function answer({ jar, handle, form }, decision = "approve") {
  const body = new URLSearchParams({ handle, form, decision }).toString();
  return fetchWorker(new Request(ORIGIN + "/authorize", { method: "POST", headers: { ...FORM, Cookie: cookieHeader(jar) }, body }));
}

function exchange(code, verifier, { clientId = CLIENT_ID, redirectUri = CALLBACK } = {}) {
  const body = new URLSearchParams({ grant_type: "authorization_code", code, redirect_uri: redirectUri, client_id: clientId, code_verifier: verifier, resource: RESOURCE });
  return fetchWorker(new Request(ORIGIN + "/oauth/token", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: body.toString() }));
}

// A signed-in reader's whole grant: consent, approval and the code exchanged with PKCE. Answers the
// access and refresh tokens and the session it was approved in.
async function grant(email) {
  const { session } = await signIn(email);
  const { verifier, challenge } = await pkce();
  const card = await consent(session, authorizeQuery(challenge));
  const approved = await answer(card);
  const code = new URL(approved.headers.get("Location")).searchParams.get("code");
  const tokens = await (await exchange(code, verifier)).json();
  return { token: tokens.access_token, refresh: tokens.refresh_token, session };
}

function refresh(token, clientId = CLIENT_ID) {
  const body = new URLSearchParams({ grant_type: "refresh_token", refresh_token: token, client_id: clientId });
  return fetchWorker(new Request(ORIGIN + "/oauth/token", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: body.toString() }));
}

const DAY_MS = 24 * 60 * 60 * 1000;
// Moves the clock on to `days` after the test began it.
function clock() {
  const from = Date.now();
  vi.useFakeTimers({ toFake: ["Date"], now: from });
  return (days) => vi.setSystemTime(from + days * DAY_MS);
}

const registrySql = () => bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql;
const stampOf = (tenant) => registrySql().exec("SELECT stamp FROM connection_stamps WHERE tenant_id = ?", tenant).one().stamp;
const grantKeys = () => [...bound.OAUTH_KV.held.keys()].filter((key) => key.startsWith("grant:"));

const signOut = (session) => fetchWorker(new Request(ORIGIN + "/logout", { method: "POST", headers: { ...FORM, Cookie: `${SESSION_COOKIE}=${session}` } }));
// The settings page's own writes.
async function settingsWrite(path, session) {
  const headers = { Origin: ORIGIN, "Content-Type": "application/json", Cookie: `${SESSION_COOKIE}=${session}`, [FORM_TOKEN_HEADER]: await formToken(session) };
  const answered = await fetchWorker(new Request(ORIGIN + path, { method: "POST", headers, body: "{}" }));
  expect(answered.status).toBe(200);
}
const signOutEverywhere = (session) => settingsWrite("/api/account/sign-out", session);
const disconnectTools = (session) => settingsWrite("/api/account/disconnect-tools", session);
const settingsOpens = async (session) =>
  (await fetchWorker(new Request(ORIGIN + "/api/settings", { headers: { Cookie: `${SESSION_COOKIE}=${session}` } }))).status;
async function bearer(tenant) {
  const token = "cyris_mcp_" + base64url(crypto.getRandomValues(new Uint8Array(32)));
  tenantRegistry(env).issueMcpToken(tenant, await tokenHash(token));
  return token;
}
const status = async (token) => (await rpc("tools/list", {}, token)).status;
const refusedGrant = async (answered) => {
  expect(answered.status).toBe(400);
  expect((await answered.json()).error).toBe("invalid_grant");
};

// One issue of `tenant` its site shows, its `digests` row and its page, as the run stores them.
async function publish(tenant) {
  const content = {
    date: "2026-12-01",
    period: "morning",
    sources_processed: 1,
    articles_received: 1,
    articles_included: 1,
    featured_articles: [{ heading: "top", items: [{ title: `${tenant} story`, summary: "A summary.", sources: ["Wire"], urls: [`https://${tenant}.example/story`] }] }],
    output_language: "en",
  };
  await db(tenant).query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES (?, ?, ?, ?, ?)", ["2026-12-01", "morning", JSON.stringify(content), 1, "2026-12-01T08:05:00+00:00"]);
  await db(tenant).query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, ?)", ["/2026-12-01-morning.html", "<html></html>", "text/html; charset=utf-8", "2026-12-01T08:05:00+00:00"]);
}

function rpc(method, params, token) {
  const headers = new Headers({ "Content-Type": "application/json", "MCP-Protocol-Version": MODERN, "Mcp-Method": method });
  if (method === "tools/call") headers.set("Mcp-Name", params.name);
  if (token) headers.set("Authorization", "Bearer " + token);
  const meta = { "io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {} };
  return fetchWorker(new Request(RESOURCE, { method: "POST", headers, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params: { ...params, _meta: meta } }) }));
}
const toolNames = async (token) => (await (await rpc("tools/list", {}, token)).json()).result.tools.map((tool) => tool.name);
const addFeed = (token, url) => rpc("tools/call", { name: "add_sources", arguments: { feeds: [{ url }] } }, token);

describe("a CIMD client's grant", () => {
  it("is discovered from the 401, approved on the consent page, exchanged with PKCE, and adds a source to its reader's tenant alone", async () => {
    const challenged = await rpc("tools/list", {});
    expect(challenged.status).toBe(401);
    const header = challenged.headers.get("WWW-Authenticate");
    const metadataUrl = /resource_metadata="([^"]+)"/.exec(header)[1];
    expect(metadataUrl).toBe(ORIGIN + "/.well-known/oauth-protected-resource/mcp");
    expect(header).toContain('scope="mcp"');

    const resource = await (await fetchWorker(new Request(metadataUrl))).json();
    expect(resource).toMatchObject({ resource: RESOURCE, authorization_servers: [ORIGIN], scopes_supported: ["mcp"] });
    // The same document at the root, where ChatGPT's docs look.
    expect(await (await fetchWorker(new Request(ORIGIN + "/.well-known/oauth-protected-resource"))).json()).toEqual(resource);
    const server = await (await fetchWorker(new Request(ORIGIN + "/.well-known/oauth-authorization-server"))).json();
    expect(server).toMatchObject({
      issuer: ORIGIN,
      authorization_endpoint: ORIGIN + "/authorize",
      token_endpoint: ORIGIN + "/oauth/token",
      code_challenge_methods_supported: ["S256"],
      client_id_metadata_document_supported: true,
      scopes_supported: ["mcp"],
    });
    expect(server.registration_endpoint).toBe(ORIGIN + "/oauth/register");

    const { session } = await signIn("ana@example.com");
    const { verifier, challenge } = await pkce();
    const card = await consent(session, authorizeQuery(challenge, "s-42"));
    expect(card.shown.status).toBe(200);
    // As long as the privacy policy says (hosted_legal.js).
    expect(card.shown.headers.get("Set-Cookie")).toContain(`Max-Age=${CONSENT_TTL_MS / 1000}`);
    expect(card.shown.headers.get("Content-Security-Policy")).toContain("form-action 'self' https://agent.example");
    expect(card.shown.headers.get("Content-Security-Policy")).toContain("frame-ancestors 'none'");
    for (const line of [
      t("oauth.title", { client: "Example Agent" }),
      t("oauth.published", { client: "Example Agent", domain: "agent.example" }),
      t("oauth.redirect", { host: "agent.example" }),
      t("oauth.can"),
      t("oauth.cannot"),
      t("oauth.account", { email: "ana@example.com" }),
      t("oauth.lasts", { days: "90" }),
    ]) {
      expect(card.html).toContain(html(line));
    }
    // Only the client's own document was fetched: under Node there is no Cache API to keep it.
    expect(new Set(fetched)).toEqual(new Set([CLIENT_ID]));

    const approved = await answer(card);
    expect(approved.status).toBe(302);
    const callback = new URL(approved.headers.get("Location"));
    expect(callback.origin + callback.pathname).toBe(CALLBACK);
    expect(callback.searchParams.get("state")).toBe("s-42");
    expect(callback.searchParams.get("iss")).toBe(ORIGIN);

    // A wrong verifier is refused, and the right one is what PKCE takes.
    const code = callback.searchParams.get("code");
    expect((await exchange(code, (await pkce()).verifier)).status).toBe(400);
    const { verifier: other, challenge: second } = await pkce();
    const again = await answer(await consent(session, authorizeQuery(second)));
    const exchanged = await exchange(new URL(again.headers.get("Location")).searchParams.get("code"), other);
    expect(exchanged.status).toBe(200);
    const tokens = await exchanged.json();
    expect(tokens).toMatchObject({ token_type: "bearer", scope: "mcp", resource: RESOURCE });
    expect(verifier).not.toBe(other);

    expect(await toolNames(tokens.access_token)).toEqual(["get_digest", "search_articles", "list_sources", "add_sources", "remove_sources"]);
    const bravoBefore = await urls("bravo");
    const added = await (await addFeed(tokens.access_token, "https://new.example.org/feed")).json();
    expect(added.result.isError).toBe(false);
    expect(await urls("alpha")).toContain("https://new.example.org/feed");
    expect(await urls("bravo")).toEqual(bravoBefore);

    const removeFeed = async (args) => (await (await rpc("tools/call", { name: "remove_sources", arguments: args }, tokens.access_token)).json()).result;
    const asked = await removeFeed({ names: ["new.example.org"] });
    expect(await urls("alpha")).toContain("https://new.example.org/feed");
    const removed = await removeFeed({ names: ["new.example.org"], code: /\b[0-9a-f]{12}\b/.exec(asked.content[0].text)[0] });
    expect(removed.isError).toBe(false);
    expect(await urls("alpha")).not.toContain("https://new.example.org/feed");
    expect(await urls("bravo")).toEqual(bravoBefore);
  });

  it("is told what a token that manages sources is told, the untrusted-content wording included", async () => {
    const { token } = await grant("ana@example.com");
    const discovered = await (await rpc("server/discover", {}, token)).json();
    expect(discovered.result.instructions).toBe(`${t("mcp.instructions")} ${t("mcp.instructions_sources")}`);
  });

  it("reads its tenant's issue with get_digest, which leaves the reading row a token's call leaves", async () => {
    await publish("alpha");
    await publish("bravo");
    const { token } = await grant("ana@example.com");
    const asked = await (await rpc("tools/call", { name: "get_digest", arguments: {} }, token)).json();

    expect(asked.result.isError).toBe(false);
    expect(asked.result.content[0].text).toContain("alpha story");
    expect(asked.result.content[0].text).toContain(t("mcp.untrusted"));
    expect(asked.result.content[0].text).not.toContain("bravo");
    const views = await db("alpha").query("SELECT channel, issue_date, issue_period FROM reading_views", []);
    expect(views.rows).toEqual([{ channel: "mcp", issue_date: "2026-12-01", issue_period: "morning" }]);
    expect((await db("bravo").query("SELECT count(*) AS n FROM reading_views", [])).rows[0].n).toBe(0);
  });

  it("searches its tenant's issues with search_articles, which leaves no reading row", async () => {
    await publish("alpha");
    await publish("bravo");
    const { token } = await grant("ana@example.com");
    const asked = await (await rpc("tools/call", { name: "search_articles", arguments: { query: "STORY" } }, token)).json();

    expect(asked.result.isError).toBe(false);
    expect(asked.result.content[0].text).toContain("- title: alpha story");
    expect(asked.result.content[0].text).toContain(t("mcp.search_untrusted"));
    expect(asked.result.content[0].text).not.toContain("bravo");
    expect((await db("alpha").query("SELECT count(*) AS n FROM reading_views", [])).rows[0].n).toBe(0);
  });

  it("reaches only the tenant whose stamp it carries, whatever the grant says", async () => {
    const ana = await grant("ana@example.com");
    const bea = await grant("bea@example.com");
    await addFeed(bea.token, "https://bea.example.org/feed");
    expect(await urls("bravo")).toContain("https://bea.example.org/feed");
    expect(await urls("alpha")).not.toContain("https://bea.example.org/feed");

    // A grant that names bravo but carries alpha's stamp opens nothing.
    const api = oauthServer(env).authorization.getOAuthApi(env);
    const { verifier, challenge } = await pkce();
    const asked = await api.parseAuthRequest(new Request(ORIGIN + "/authorize?" + authorizeQuery(challenge)));
    const { redirectTo } = await api.completeAuthorization({
      request: asked,
      userId: "forged",
      metadata: {},
      scope: ["mcp"],
      props: { tenant: "bravo", stamp: stampOf("alpha") },
    });
    // Its code is refused at the token endpoint, and its grant revoked there.
    const forged = await exchange(new URL(redirectTo).searchParams.get("code"), verifier);
    expect(forged.status).toBe(400);
    expect((await forged.json()).error).toBe("invalid_grant");
    expect([...bound.OAUTH_KV.held.keys()].filter((key) => key.startsWith("grant:forged:"))).toEqual([]);
    // So is one from before ADR-0088, which names the session that approved it, live as it is.
    const older = await pkce();
    const before = await api.completeAuthorization({
      request: await api.parseAuthRequest(new Request(ORIGIN + "/authorize?" + authorizeQuery(older.challenge))),
      userId: "older",
      metadata: {},
      scope: ["mcp"],
      props: { tenant: "alpha", session: await tokenHash(ana.session) },
    });
    await refusedGrant(await exchange(new URL(before.redirectTo).searchParams.get("code"), older.verifier));
    expect(grantKeys().filter((key) => key.startsWith("grant:older:"))).toEqual([]);
    // ana's own grant still reaches alpha.
    expect((await rpc("tools/list", {}, ana.token)).status).toBe(200);
  });

  it("outlives the session that approved it, signed out or expired", async () => {
    const ana = await grant("ana@example.com");
    const bea = await grant("bea@example.com");
    await signOut(ana.session);
    expect((await get("/api/settings", { [SESSION_COOKIE]: ana.session })).status).not.toBe(200);
    expect(await status(ana.token)).toBe(200);
    const refreshed = await refresh(ana.refresh);
    expect(refreshed.status).toBe(200);
    expect(await status((await refreshed.json()).access_token)).toBe(200);

    clock()(SESSION_TTL_MS / DAY_MS + 1);
    const later = await refresh(bea.refresh);
    expect(later.status).toBe(200);
    expect(await status((await later.json()).access_token)).toBe(200);
  });

  it("lasts 90 days from its approval, and from each refresh", async () => {
    const used = await grant("ana@example.com");
    const unused = await grant("bea@example.com");
    const toDay = clock();
    toDay(89);
    const first = await refresh(used.refresh);
    expect(first.status).toBe(200);
    toDay(91);
    await refusedGrant(await refresh(unused.refresh));
    toDay(178);
    const second = await refresh((await first.json()).refresh_token);
    expect(second.status).toBe(200);
    toDay(178 + 91);
    await refusedGrant(await refresh((await second.json()).refresh_token));
  });

  it("outlasts its reader's sign-out of all devices, as the MCP token does", async () => {
    const ana = await grant("ana@example.com");
    const anaKey = await bearer("alpha");

    await signOutEverywhere(ana.session);

    expect(await settingsOpens(ana.session)).not.toBe(200);
    for (const token of [ana.token, anaKey]) expect(await status(token)).toBe(200);
    const refreshed = await refresh(ana.refresh);
    expect(refreshed.status).toBe(200);
    expect(await status((await refreshed.json()).access_token)).toBe(200);
  });

  it("ends when its reader disconnects all AI tools, with the MCP token and an unexchanged code, and no session or other tenant's grant does", async () => {
    const ana = await grant("ana@example.com");
    const bea = await grant("bea@example.com");
    const [anaKey, beaKey] = [await bearer("alpha"), await bearer("bravo")];
    const { verifier, challenge } = await pkce();
    const waiting = await answer(await consent(ana.session, authorizeQuery(challenge)));
    const code = new URL(waiting.headers.get("Location")).searchParams.get("code");
    for (const token of [ana.token, anaKey, bea.token, beaKey]) expect(await status(token)).toBe(200);

    await disconnectTools(ana.session);

    expect(await settingsOpens(ana.session)).toBe(200);
    expect(await status(ana.token)).toBe(401);
    expect((await addFeed(ana.token, "https://late.example.org/feed")).status).toBe(401);
    expect(await urls("alpha")).not.toContain("https://late.example.org/feed");
    expect(await status(anaKey)).toBe(401);
    const unexchanged = await exchange(code, verifier);
    await refusedGrant(unexchanged);
    await refusedGrant(await refresh(ana.refresh));
    // Both of ana's grants are revoked: bea's alone is left.
    expect(grantKeys()).toEqual([expect.stringContaining(bea.token.split(":")[0])]);
    for (const token of [bea.token, beaKey]) expect(await status(token)).toBe(200);
    expect((await refresh(bea.refresh)).status).toBe(200);

    // The reader connects again, which revives nothing.
    vi.setSystemTime(Date.now() + 2 * 60 * 1000);
    const again = await grant("ana@example.com");
    expect(await status(again.token)).toBe(200);
    expect(await status(ana.token)).toBe(401);
  });

  it("is not made by an Allow whose session signed out of all devices after the card was shown", async () => {
    const { session } = await signIn("ana@example.com");
    const card = await consent(session, authorizeQuery((await pkce()).challenge));
    await signOutEverywhere(session);
    expect((await answer(card)).status).toBe(401);
    expect(grantKeys()).toEqual([]);
  });

  it("opens nothing when its reader signs out of all devices, or disconnects all AI tools, while Allow is being answered", async () => {
    // Before the stamp is read, as the library spends the handle: no grant is made.
    const early = await signIn("ana@example.com");
    const first = await consent(early.session, authorizeQuery((await pkce()).challenge));
    const spend = vi.spyOn(bound.OAUTH_KV, "delete").mockImplementationOnce(async (key) => {
      bound.OAUTH_KV.held.delete(key);
      await signOutEverywhere(early.session);
    });
    const refused = await answer(first);
    expect(spend).toHaveBeenCalled();
    expect(refused.status).toBe(400);
    expect(await refused.text()).toContain(html(t("oauth.expired")));
    expect(grantKeys()).toEqual([]);
    spend.mockRestore();

    // A disconnect after it, as the grant is written: the grant is made, and its code opens nothing.
    const late = await signIn("bea@example.com");
    const { verifier, challenge } = await pkce();
    const second = await consent(late.session, authorizeQuery(challenge));
    const put = bound.OAUTH_KV.put;
    let ended = false;
    vi.spyOn(bound.OAUTH_KV, "put").mockImplementation(async (key, ...rest) => {
      if (key.startsWith("grant:") && !ended) {
        ended = true;
        await disconnectTools(late.session);
      }
      return put(key, ...rest);
    });
    const approved = await answer(second);
    expect(ended).toBe(true);
    await refusedGrant(await exchange(new URL(approved.headers.get("Location")).searchParams.get("code"), verifier));
  });

  it("that its reader approved does not open for the reader invited after them", async () => {
    const ana = await grant("ana@example.com");
    await tenantRegistry(env).revoke("alpha", "ana@example.com");
    await tenantRegistry(env).invite("alpha", "cleo@example.com");
    const cleo = await grant("cleo@example.com");
    expect(await status(cleo.token)).toBe(200);
    expect(await status(ana.token)).toBe(401);
    await refusedGrant(await refresh(ana.refresh));
  });

  it("is not refreshed while its tenant is paused, and is kept for when it is active", async () => {
    const { refresh: token } = await grant("ana@example.com");
    await tenantRegistry(env).register("alpha", { status: "paused" });
    const paused = await refresh(token);
    expect(paused.status).toBe(400);
    expect((await paused.json()).error).toBe("temporarily_unavailable");
    await tenantRegistry(env).register("alpha", { status: "active" });
    expect((await refresh(token)).status).toBe(200);
  });

  it("is refused while its reader's deletion is pending, and opens and refreshes again once that is cancelled", async () => {
    const { token, refresh: refreshToken } = await grant("ana@example.com");
    const setStatus = (status) => registrySql().exec("UPDATE tenants SET status = ? WHERE id = 'alpha'", status);
    setStatus("pending_deletion");
    expect(await status(token)).toBe(401);
    const refused = await refresh(refreshToken);
    expect(refused.status).toBe(400);
    expect((await refused.json()).error).toBe("temporarily_unavailable");
    setStatus("active");
    expect(await status(token)).toBe(200);
    expect((await refresh(refreshToken)).status).toBe(200);
  });

  it("is refused once the tenant is paused, and opens again when it is active", async () => {
    const { token } = await grant("ana@example.com");
    await tenantRegistry(env).register("alpha", { status: "paused" });
    expect((await rpc("tools/list", {}, token)).status).toBe(401);
    await tenantRegistry(env).register("alpha", { status: "active" });
    expect((await rpc("tools/list", {}, token)).status).toBe(200);
  });

  it("is refused for a reader whose address was taken off the list, and after the tenant's deletion", async () => {
    const ana = await grant("ana@example.com");
    await tenantRegistry(env).revoke("alpha", "ana@example.com");
    expect((await rpc("tools/list", {}, ana.token)).status).toBe(401);

    const bea = await grant("bea@example.com");
    await tenantRegistry(env).deleteTenant("bravo");
    expect((await rpc("tools/list", {}, bea.token)).status).toBe(401);
  });

  it("keeps no client's document in KV, even for a token request no one signed in for", async () => {
    await grant("ana@example.com");
    const stranger = new URLSearchParams({ grant_type: "authorization_code", code: "made-up", redirect_uri: CALLBACK, client_id: "https://agent.example/other.json", code_verifier: "v".repeat(43) });
    const answered = await fetchWorker(new Request(ORIGIN + "/oauth/token", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: stranger.toString() }));
    expect(answered.status).toBe(401);
    expect(fetched).toContain("https://agent.example/other.json");
    expect([...bound.OAUTH_KV.held.keys()].filter((key) => key.startsWith("cimd:"))).toEqual([]);
  });

  it("keeps no address in KV, and a user id that is neither the tenant nor the session", async () => {
    const { token, session } = await grant("ana@example.com");
    const stored = JSON.stringify([...bound.OAUTH_KV.held.entries()]);
    expect(stored).not.toContain("ana@example.com");
    expect(stored).not.toContain("alpha");
    expect(stored).not.toContain(await tokenHash(session));
    expect(stored).not.toContain(stampOf("alpha"));
    const [userId] = token.split(":");
    expect(userId).not.toMatch(/alpha|ana/);
    expect(JSON.stringify(logged)).not.toContain(token);
    expect(JSON.stringify(logged)).not.toContain(stampOf("alpha"));
  });

  it("is not made when the reader denies, and the client is told", async () => {
    const { session } = await signIn("ana@example.com");
    const card = await consent(session, authorizeQuery((await pkce()).challenge, "s-9"));
    const denied = await answer(card, "deny");
    const location = new URL(denied.headers.get("Location"));
    expect(location.searchParams.get("error")).toBe("access_denied");
    expect(location.searchParams.get("state")).toBe("s-9");
    expect([...bound.OAUTH_KV.held.keys()].filter((key) => key.startsWith("grant:"))).toEqual([]);
  });

  it("takes an answer only from the session and browser its card was shown to", async () => {
    const { session } = await signIn("ana@example.com");
    const card = await consent(session, authorizeQuery((await pkce()).challenge));
    const grants = () => [...bound.OAUTH_KV.held.keys()].filter((key) => key.startsWith("grant:"));

    const wrongForm = await answer({ ...card, form: "x".repeat(64) });
    expect(wrongForm.status).toBe(400);
    expect(await wrongForm.text()).toContain(html(t("oauth.expired")));
    const otherBrowser = await answer({ ...card, jar: { [SESSION_COOKIE]: session } });
    expect(otherBrowser.status).toBe(400);
    const fromElsewhere = await fetchWorker(
      new Request(ORIGIN + "/authorize", {
        method: "POST",
        headers: { ...FORM, Origin: "https://evil.example", Cookie: cookieHeader(card.jar) },
        body: new URLSearchParams({ handle: card.handle, form: card.form, decision: "approve" }).toString(),
      }),
    );
    expect(fromElsewhere.status).toBe(403);
    expect(grants()).toEqual([]);
    // The card still answers once, in its own browser.
    expect((await answer(card)).status).toBe(302);
    expect((await answer(card)).status).toBe(400);
  });

  it("shows a reader whose deletion is pending the page that cancels it, and no card", async () => {
    const { session } = await signIn("ana@example.com");
    bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec("UPDATE tenants SET status = 'pending_deletion' WHERE id = 'alpha'");
    const card = await consent(session, authorizeQuery((await pkce()).challenge));
    expect(card.html).toContain('action="/account/cancel"');
    expect(card.handle).toBeUndefined();
    expect(fetched).toEqual([]);
  });

  it("refuses at /mcp a grant whose props name another tenant than its stamp's, or a session and no stamp", async () => {
    // The token endpoint already refuses such a grant, so here the library's check of the token
    // answers the props as a grant that got past it would; the registry and /mcp are the real ones.
    await grant("ana@example.com");
    const { session } = await grant("bea@example.com");
    const stamp = stampOf("alpha");
    const opened = (props) =>
      vi.spyOn(oauthServer(env).authorization, "validateToken").mockResolvedValue({
        props,
        audience: RESOURCE,
        expiresAt: Math.floor(Date.now() / 1000) + 3600,
        scope: ["mcp"],
        userId: "u",
        clientId: CLIENT_ID,
      });
    const before = await urls("bravo");

    opened({ tenant: "bravo", stamp });
    const refused = await rpc("tools/list", {}, "u:g:secret");
    expect(refused.status).toBe(401);
    expect((await addFeed("u:g:secret", "https://mismatch.example.org/feed")).status).toBe(401);
    expect(await urls("bravo")).toEqual(before);

    // One from before ADR-0088 names the session that approved it and no stamp, live as it is.
    opened({ tenant: "bravo", session: await tokenHash(session) });
    expect(await status("u:g:secret")).toBe(401);

    // The same grant naming the stamp's own tenant opens it.
    opened({ tenant: "alpha", stamp });
    expect(await status("u:g:secret")).toBe(200);
  });

  it("answers HEAD with no card, no lookup and nothing in KV", async () => {
    const { session } = await signIn("ana@example.com");
    const before = [...bound.OAUTH_KV.held.keys()];
    const headed = await fetchWorker(new Request(ORIGIN + "/authorize?" + authorizeQuery((await pkce()).challenge), { method: "HEAD", headers: { Cookie: `${SESSION_COOKIE}=${session}` } }));
    expect(headed.status).toBe(200);
    expect(headed.headers.get("Content-Type")).toContain("text/html");
    expect(headed.headers.getSetCookie()).toEqual([]);
    expect(await headed.text()).toBe("");
    expect([...bound.OAUTH_KV.held.keys()]).toEqual(before);
    expect(fetched).toEqual([]);
  });

  it("answers HEAD with the status its GET would, and clears a stale cookie as GET does", async () => {
    const head = (path, cookie) => fetchWorker(new Request(ORIGIN + path, { method: "HEAD", headers: cookie ? { Cookie: cookie } : {} }));
    const query = "/authorize?" + authorizeQuery((await pkce()).challenge);
    const { session } = await signIn("ana@example.com");

    const signedOut = await head(query);
    expect(signedOut.status).toBe(302);
    expect(signedOut.headers.getSetCookie()).toEqual([]);
    const stale = await head(query, `${SESSION_COOKIE}=${"x".repeat(43)}`);
    expect(stale.status).toBe(302);
    expect(stale.headers.getSetCookie()).toEqual([`${SESSION_COOKIE}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax`]);
    expect((await head("/authorize", `${SESSION_COOKIE}=${session}`)).status).toBe(400);

    await tenantRegistry(env).register("alpha", { status: "paused" });
    const paused = await head(query, `${SESSION_COOKIE}=${session}`);
    expect(paused.status).toBe(409);
    expect((await get(query, { [SESSION_COOKIE]: session })).status).toBe(409);
    expect(fetched).toEqual([]);
  });

  it("is refused for a paused tenant's reader before any card", async () => {
    const { session } = await signIn("ana@example.com");
    await tenantRegistry(env).register("alpha", { status: "paused" });
    const card = await consent(session, authorizeQuery((await pkce()).challenge));
    expect(card.shown.status).toBe(409);
    expect(card.html).toContain(html(t("oauth.inactive")));
    expect(card.handle).toBeUndefined();
  });

  // The library refuses a private-use scheme unless allowPrivateUseRedirectUris is set. The card's
  // form-action names the callback's origin, which such a URL lacks, so turning that option on
  // needs a scheme source there too.
  it("refuses a native client's private-use callback before any card", async () => {
    const { session } = await signIn("ana@example.com");
    const { challenge } = await pkce();
    const query = new URLSearchParams(authorizeQuery(challenge));
    query.set("redirect_uri", APP_CALLBACK);
    const card = await consent(session, query.toString());
    expect(card.shown.status).toBe(400);
    expect(card.handle).toBeUndefined();
  });

  it("tells the reader when the client's document cannot be read, and never redirects to an unchecked callback", async () => {
    const { session } = await signIn("ana@example.com");
    const query = authorizeQuery((await pkce()).challenge).replace(encodeURIComponent(CLIENT_ID), encodeURIComponent("https://agent.example/missing.json"));
    const card = await consent(session, query);
    expect(card.shown.status).toBe(400);
    expect(card.shown.headers.get("Location")).toBeNull();
    expect(card.html).toContain(html(t("oauth.invalid")));
  });
});

describe("a client that registers itself", () => {
  const register = (metadata, headers = {}) =>
    fetchWorker(new Request(ORIGIN + "/oauth/register", { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(metadata) }));
  const clients = () => [...bound.OAUTH_KV.held.keys()].filter((key) => key.startsWith("client:"));
  // The words the card puts between a client's name and the domain that publishes it.
  const publishedBy = t("oauth.published", { client: "\u0000", domain: "\u0001" }).split("\u0000")[1].split("\u0001")[0];
  const GROK = { client_name: "Grok", redirect_uris: [GROK_CALLBACK], grant_types: ["authorization_code", "refresh_token"], response_types: ["code"], token_endpoint_auth_method: "none" };

  it("registers as a public client, is approved on a card that calls its name unverified, and reaches its reader's tenant alone", async () => {
    await publish("alpha");
    await publish("bravo");
    const registered = await register(GROK);
    expect(registered.status).toBe(201);
    const client = await registered.json();
    expect(client).toMatchObject({ redirect_uris: [GROK_CALLBACK], token_endpoint_auth_method: "none", client_name: "Grok" });
    expect(client.client_secret).toBeUndefined();
    const ids = { clientId: client.client_id, redirectUri: GROK_CALLBACK };

    const { session } = await signIn("ana@example.com");
    const { verifier, challenge } = await pkce();
    const card = await consent(session, authorizeQuery(challenge, "s-grok", ids));
    expect(card.shown.status).toBe(200);
    expect(card.html).toContain(html(t("oauth.title", { client: "Grok" })));
    expect(card.html).toContain(html(t("oauth.unverified", { client: "Grok" })));
    expect(card.html).toContain(html(t("oauth.redirect", { host: "grok.com" })));
    expect(card.html).not.toContain(html(publishedBy));
    expect(card.shown.headers.get("Content-Security-Policy")).toContain("form-action 'self' https://grok.com");
    expect(fetched).toEqual([]);

    const approved = await answer(card);
    const callback = new URL(approved.headers.get("Location"));
    expect(callback.origin + callback.pathname).toBe(GROK_CALLBACK);
    expect(callback.searchParams.get("state")).toBe("s-grok");
    const exchanged = await exchange(callback.searchParams.get("code"), verifier, ids);
    expect(exchanged.status).toBe(200);
    const { access_token: token } = await exchanged.json();

    const asked = await (await rpc("tools/call", { name: "get_digest", arguments: {} }, token)).json();
    expect(asked.result.content[0].text).toContain("alpha story");
    expect(asked.result.content[0].text).not.toContain("bravo");
    const bravoBefore = await urls("bravo");
    expect((await (await addFeed(token, "https://grok.example.org/feed")).json()).result.isError).toBe(false);
    expect(await urls("alpha")).toContain("https://grok.example.org/feed");
    expect(await urls("bravo")).toEqual(bravoBefore);

    // Its record names no reader, and expires unless a token request renews it (ADR-0088).
    const record = bound.OAUTH_KV.held.get("client:" + client.client_id);
    for (const reader of ["ana@example.com", "alpha", await tokenHash(session)]) expect(record.value).not.toContain(reader);
    const days = (record.expires - Date.now()) / 86400000;
    expect(days).toBeGreaterThan(179);
    expect(days).toBeLessThanOrEqual(180);
  });

  // 44 is just short of half of a 90-day registration and 89 of the 180-day one: from there the
  // library has renewed nothing, so the registration is all that is left to outlast the idle time.
  it.each([44, 89])("last used on day %i, still refreshes 89 idle days later", async (used) => {
    const client = await (await register(GROK)).json();
    const ids = { clientId: client.client_id, redirectUri: GROK_CALLBACK };
    const { session } = await signIn("ana@example.com");
    const { verifier, challenge } = await pkce();
    const approved = await answer(await consent(session, authorizeQuery(challenge, "s", ids)));
    const tokens = await (await exchange(new URL(approved.headers.get("Location")).searchParams.get("code"), verifier, ids)).json();

    const toDay = clock();
    toDay(used);
    const refreshed = await refresh(tokens.refresh_token, client.client_id);
    expect(refreshed.status).toBe(200);
    toDay(used + 89);
    expect((await refresh((await refreshed.json()).refresh_token, client.client_id)).status).toBe(200);
  });

  it("leaves a CIMD client whose callback is on another host published by its document's host", async () => {
    const { session } = await signIn("ana@example.com");
    const card = await consent(session, authorizeQuery((await pkce()).challenge, "s-gemini", { clientId: GEMINI_ID, redirectUri: GEMINI_CALLBACK }));
    expect(card.shown.status).toBe(200);
    expect(card.html).toContain(html(t("oauth.published", { client: "Gemini", domain: "accountlinking.google.com" })));
    expect(card.html).toContain(html(t("oauth.redirect", { host: "oauth-redirect.googleusercontent.com" })));
    expect(card.shown.headers.get("Content-Security-Policy")).toContain("form-action 'self' https://oauth-redirect.googleusercontent.com");
    expect(clients()).toEqual([]);
  });

  it("is refused when no callback it lists is https or loopback, or when one is a script", async () => {
    const remote = await register({ ...GROK, redirect_uris: ["http://grok.example/callback"] });
    expect(remote.status).toBe(400);
    expect((await remote.json()).error).toBe("invalid_client_metadata");
    const script = await register({ ...GROK, redirect_uris: [GROK_CALLBACK, "javascript:alert(1)"] });
    expect(script.status).toBe(400);
    expect((await script.json()).error).toBe("invalid_client_metadata");
    expect(clients()).toEqual([]);
  });

  it("keeps a remote-http or private-use callback listed beside an https one, and refuses a request that uses it before any card", async () => {
    const listed = [GROK_CALLBACK, "http://grok.example/callback", APP_CALLBACK];
    const registered = await register({ ...GROK, redirect_uris: listed });
    expect(registered.status).toBe(201);
    const { client_id: clientId } = await registered.json();
    expect(JSON.parse(bound.OAUTH_KV.held.get("client:" + clientId).value).redirectUris).toEqual(listed);

    const { session } = await signIn("ana@example.com");
    for (const redirectUri of listed.slice(1)) {
      const card = await consent(session, authorizeQuery((await pkce()).challenge, "s-1", { clientId, redirectUri }));
      expect(card.shown.status).toBe(400);
      expect(card.shown.headers.get("Location")).toBeNull();
      expect(card.html).toContain(html(t("oauth.invalid")));
      expect(card.handle).toBeUndefined();
    }
    expect((await consent(session, authorizeQuery((await pkce()).challenge, "s-1", { clientId, redirectUri: GROK_CALLBACK }))).shown.status).toBe(200);
  });
});

describe("a sign-in that starts at /authorize", () => {
  it("keeps the request in this browser, mails a link that names /authorize alone, and comes back to the card", async () => {
    const { challenge } = await pkce();
    const query = authorizeQuery(challenge, "s-resume");
    const asked = await get("/authorize?" + query);
    expect(asked.status).toBe(302);
    expect(asked.headers.get("Location")).toBe("/login?next=%2Fauthorize");
    const jar = setCookies(asked);
    expect(Object.keys(jar)).toEqual(["__Host-cyris_authorize"]);
    expect(asked.headers.getSetCookie()[0]).toMatch(/; Path=\/; Secure; HttpOnly; SameSite=Lax$/);
    // Nothing of the client was fetched for a visitor with no session.
    expect(fetched).toEqual([]);

    const { session, mail, location } = await signIn("ana@example.com", { next: "/authorize", jar });
    expect(mail.text).toContain("/login/confirm?next=%2Fauthorize#");
    for (const part of ["state", "client_id", "agent.example", "s-resume", challenge]) expect(mail.text + mail.html).not.toContain(part);
    expect(location).toBe("/authorize");

    jar[SESSION_COOKIE] = session;
    const resumed = await get("/authorize", jar);
    expect(resumed.status).toBe(302);
    expect(resumed.headers.get("Location")).toBe("/authorize?" + query);
    expect(setCookies(resumed)["__Host-cyris_authorize"]).toBe("");

    const card = await consent(session, new URL(resumed.headers.get("Location"), ORIGIN).search.slice(1));
    expect(card.html).toContain(html(t("oauth.title", { client: "Example Agent" })));
  });

  it("words the consent card in the tenant's interface language, else its output language, and the sign-in in English", async () => {
    const zh = translator("zh-Hant");
    await db("alpha").saveSettings([["digest.output_language", "en"], ["interface.language", "zh-Hant"]]);
    const { session, mail } = await signIn("ana@example.com");
    const { challenge } = await pkce();
    const query = authorizeQuery(challenge);

    const interfaced = await consent(session, query);

    expect(interfaced.html).toContain('<html lang="zh-Hant">');
    expect(interfaced.html).toContain(html(zh("oauth.title", { client: "Example Agent" })));
    // The sign-in mail is ADR-0033's: English, whatever the tenant sets.
    expect(mail.text).not.toContain(zh("oauth.allow"));
    expect(mail.subject).toBe(t("sign_in.mail_subject"));

    await db("alpha").saveSettings([["digest.output_language", "zh-Hant"], ["interface.language", ""]]);

    expect((await consent(session, query)).html).toContain(html(zh("oauth.title", { client: "Example Agent" })));

    await db("alpha").saveSettings([["interface.language", "en"]]);

    expect((await consent(session, query)).html).toContain(html(t("oauth.title", { client: "Example Agent" })));
  });

  it("adds the line that the tool can get the newsletter address only while the forwarding flag is on for the reader's tenant (ADR-0124)", async () => {
    const { session } = await signIn("ana@example.com");
    const lines = (card) => [...card.html.matchAll(/<p>(.*?)<\/p>/gs)].map((m) => m[1]);
    const before = lines(await consent(session, authorizeQuery((await pkce()).challenge)));
    const asked = [];
    let flagged = "bravo";
    env.FLAGS = { getBooleanValue: async (key, fallback, context) => (asked.push([key, context]), key === MCP_FORWARDING_FLAG && context.tenantId === flagged) };

    const off = lines(await consent(session, authorizeQuery((await pkce()).challenge)));
    flagged = "alpha";
    const on = lines(await consent(session, authorizeQuery((await pkce()).challenge)));

    expect(before).not.toContain(html(t("oauth.can_forwarding")));
    expect(off).toEqual(before);
    expect(asked).toContainEqual([MCP_FORWARDING_FLAG, { tenantId: "alpha" }]);
    expect(on.indexOf(html(t("oauth.can_forwarding")))).toBe(on.indexOf(html(t("oauth.can"))) + 1);
    expect(on.filter((line) => line !== html(t("oauth.can_forwarding")))).toEqual(before);
  });

  it("opens the forwarding tool, and the tenant's address through it, to a grant's token while the flag is on for its tenant, and not while it is off", async () => {
    let on = true;
    env.FLAGS = { getBooleanValue: async (key, fallback, context) => key === MCP_FORWARDING_FLAG && context.tenantId === "alpha" && on };
    env.CYRIS_HOSTED_INBOUND_DOMAIN = "in.cyris.example";
    await tenantRegistry(env).rotateInboundAddress("alpha", { address: "a".repeat(26) });
    const { token } = await grant("ana@example.com");

    expect(await toolNames(token)).toContain(FORWARDING_TOOL);
    const called = (await (await rpc("tools/call", { name: FORWARDING_TOOL, arguments: {} }, token)).json()).result;
    expect(called.isError).toBe(false);
    expect(called.content[0].text).toContain(t("mcp.forwarding_address", { address: `${"a".repeat(26)}@in.cyris.example` }));
    on = false;
    expect(await toolNames(token)).not.toContain(FORWARDING_TOOL);
  });

  it("keeps no request whose encoded query would pass the cookie's bound, though the query itself is under it", async () => {
    // Each escape in the query grows to three characters once the cookie encodes it.
    const state = "%2F".repeat(500);
    expect(state.length).toBeLessThan(RESUME_MAX_CHARS);
    const asked = await get("/authorize?state=" + state);
    expect(asked.status).toBe(302);
    expect(setCookies(asked)).toEqual({});
  });

  it("is a page that says nothing waits when no request was kept", async () => {
    const { session } = await signIn("ana@example.com");
    const shown = await get("/authorize", { [SESSION_COOKIE]: session });
    expect(shown.status).toBe(400);
    expect(await shown.text()).toContain(html(t("oauth.nothing")));
  });

  it("never sends the sign-in anywhere but a page of the site", async () => {
    for (const next of ["//evil.example/authorize", "https://evil.example/authorize", "/authorize?client_id=https://evil.example/x"]) {
      const { location } = await signIn("ana@example.com", { next });
      expect(location === "/" || location === "/authorize").toBe(true);
    }
  });
});

describe("the bearer path while OAuth is on", () => {
  it("opens get_digest and the source tools for the tenant's MCP token, as before", async () => {
    const token = "cyris_mcp_" + base64url(crypto.getRandomValues(new Uint8Array(32)));
    tenantRegistry(env).issueMcpToken("alpha", await tokenHash(token));
    expect(await toolNames(token)).toEqual(["get_digest", "search_articles", "list_sources", "add_sources", "remove_sources"]);
  });

  it("answers every refusal with one 401 that names the metadata", async () => {
    const answers = await Promise.all([
      rpc("tools/list", {}),
      rpc("tools/list", {}, "cyris_mcp_" + "a".repeat(43)),
      rpc("tools/list", {}, "someone:else:token"),
      rpc("tools/list", {}, "not-a-token"),
    ]);
    const shapes = await Promise.all(answers.map(async (r) => [r.status, r.headers.get("WWW-Authenticate"), await r.text()]));
    expect(new Set(shapes.map((shape) => JSON.stringify(shape))).size).toBe(1);
    expect(shapes[0][0]).toBe(401);
    expect(shapes[0][1]).toBe(`Bearer realm="cyris", resource_metadata="${ORIGIN}/.well-known/oauth-protected-resource/mcp", scope="mcp"`);
  });
});

describe("the limit on /oauth/token, /oauth/register and /authorize", () => {
  it("answers 429 past it, counted per path and client address", async () => {
    const counts = new Map();
    env.OAUTH_LIMIT = {
      async limit({ key }) {
        counts.set(key, (counts.get(key) ?? 0) + 1);
        return { success: counts.get(key) <= 2 };
      },
    };
    const token = () =>
      fetchWorker(new Request(ORIGIN + "/oauth/token", { method: "POST", headers: { "CF-Connecting-IP": "203.0.113.9", "Content-Type": "application/x-www-form-urlencoded" }, body: "grant_type=refresh_token&refresh_token=x" }));
    expect((await token()).status).toBe(401);
    expect((await token()).status).toBe(401);
    const limited = await token();
    expect(limited.status).toBe(429);
    expect(limited.headers.get("Retry-After")).toBe("60");
    // The token endpoint's client reads an OAuth error body.
    expect(limited.headers.get("Content-Type")).toBe("application/json");
    expect(await limited.json()).toEqual({ error: "temporarily_unavailable", error_description: "too many requests; try again in a minute" });
    // Another address, and another path from the same one, are counted apart.
    const authorize = (language) =>
      fetchWorker(new Request(ORIGIN + "/authorize", { headers: { "CF-Connecting-IP": "203.0.113.9", "Accept-Language": language } }));
    expect((await authorize("en")).status).toBe(302);
    expect([...counts.keys()]).toEqual(["/oauth/token 203.0.113.9", "/authorize 203.0.113.9"]);
    // The consent page's browser reads a page, in the catalog its Accept-Language reaches.
    expect((await authorize("en")).status).toBe(302);
    const page = await authorize("zh-TW,zh;q=0.9");
    expect(page.status).toBe(429);
    expect(page.headers.get("Retry-After")).toBe("60");
    expect(page.headers.get("Content-Type")).toContain("text/html");
    const zh = translator("zh-Hant");
    const text = await page.text();
    expect(text).toContain('<html lang="zh-Hant">');
    expect(text).toContain(html(zh("oauth.limited")));
    expect(text).toContain(html(zh("oauth.failed_title")));
    // The metadata and /mcp are not counted.
    await fetchWorker(new Request(ORIGIN + "/.well-known/oauth-authorization-server", { headers: { "CF-Connecting-IP": "203.0.113.9" } }));
    expect(counts.size).toBe(2);
  });

  it("counts /oauth/register too, per path and client address, and answers it as /oauth/token", async () => {
    const counts = new Map();
    env.OAUTH_LIMIT = {
      async limit({ key }) {
        counts.set(key, (counts.get(key) ?? 0) + 1);
        return { success: counts.get(key) <= 1 };
      },
    };
    const register = (address) =>
      fetchWorker(
        new Request(ORIGIN + "/oauth/register", {
          method: "POST",
          headers: { "CF-Connecting-IP": address, "Content-Type": "application/json" },
          body: JSON.stringify({ client_name: "Grok", redirect_uris: [GROK_CALLBACK], token_endpoint_auth_method: "none" }),
        }),
      );
    expect((await register("203.0.113.9")).status).toBe(201);
    const limited = await register("203.0.113.9");
    expect(limited.status).toBe(429);
    expect(limited.headers.get("Retry-After")).toBe("60");
    expect(limited.headers.get("Content-Type")).toBe("application/json");
    expect(await limited.json()).toEqual({ error: "temporarily_unavailable", error_description: "too many requests; try again in a minute" });
    expect((await register("198.51.100.7")).status).toBe(201);
    expect([...counts.keys()]).toEqual(["/oauth/register 203.0.113.9", "/oauth/register 198.51.100.7"]);
    expect([...bound.OAUTH_KV.held.keys()].filter((key) => key.startsWith("client:"))).toHaveLength(2);
  });
});

describe("a Worker with no OAUTH_KV", () => {
  beforeEach(() => {
    delete env.OAUTH_KV;
  });

  it("serves no OAuth route, and /mcp's 401 is the bearer's alone", async () => {
    expect(oauthServer(env)).toBeNull();
    const { session } = await signIn("ana@example.com");
    for (const path of ["/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server", "/authorize?" + authorizeQuery("c")]) {
      const answered = await get(path, { [SESSION_COOKIE]: session });
      expect(answered.status).toBe(404);
      expect(await answered.json()).toEqual({ error: "not found" });
    }
    const token = await fetchWorker(new Request(ORIGIN + "/oauth/token", { method: "POST", body: "grant_type=authorization_code" }));
    expect(token.status).toBe(404);
    const refused = await rpc("tools/list", {}, "someone:else:token");
    expect(refused.status).toBe(401);
    expect(refused.headers.get("WWW-Authenticate")).toBe('Bearer realm="cyris"');
    expect(fetched).toEqual([]);
  });

  it("answers /oauth/register with the fixed 404", async () => {
    const registered = await fetchWorker(
      new Request(ORIGIN + "/oauth/register", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ redirect_uris: [GROK_CALLBACK] }) }),
    );
    expect(registered.status).toBe(404);
    expect(await registered.json()).toEqual({ error: "not found" });
  });

  it("sends a sign-in for /authorize back to /, as before", async () => {
    const { location, mail } = await signIn("ana@example.com", { next: "/authorize" });
    expect(location).toBe("/");
    expect(mail.text).not.toContain("next=");
  });
});
