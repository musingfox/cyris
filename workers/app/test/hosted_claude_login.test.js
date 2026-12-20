import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import { generateKeyPair, exportJWK, SignJWT } from "jose";
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import worker from "../src/hosted.js";
import { handleLogin } from "../src/hosted_login.js";
import { sharedPagePolicy } from "../src/hosted_shared_settings.js";
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import { CLAUDE_PREVIEW_COOKIE, CLAUDE_PREVIEW_TTL_MS, FORM_TOKEN_HEADER, SESSION_COOKIE, formToken, newToken, tokenHash } from "../src/hosted_session.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { OPERATOR_WEBHOOK, mailAlertThrottle } from "../src/hosted_alerts.js";
import WORDING from "../src/hosted_alerts.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import { namespace, registryNamespace } from "./sql_storage.js";

// A hosted reader's sign-in with Claude, bound to their address through a mailed link (ADR-0105):
// hosted.js over the real registry and tenant databases, Claude itself faked at the three calls the
// Worker makes to it, its discovery document, its key set and its token endpoint, the ID token
// signed with a real ES256 key the fake publishes. No test reaches the network: any other URL throws.

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const CLIENT_ID = "clid_01ABcDeFgHiJkLmNoPqRsTuV";
const CLIENT_SECRET = "claude-client-SECRET";
const CALLBACK = `${ORIGIN}/login/claude/callback`;
const FLOW_COOKIE = "__Host-claude_sign_in";
const LINK_COOKIE = "__Host-claude_link";
const PREVIEW = `${CLAUDE_PREVIEW_COOKIE}=1`;
const AUTHORIZE = "https://auth.claude.com/oauth/authorize";
const TOKEN_URL = "https://auth.claude.com/v1/oauth/token";
const ISSUER = "https://identity.anthropic.com/users";
const DISCOVERY_URL = `${ISSUER}/.well-known/openid-configuration`;
const JWKS_URL = `${ISSUER}/jwks.json`;
const AT = new Date("2026-12-17T06:00:00Z");
const SECONDS = Math.floor(AT.getTime() / 1000);
// What an ID token holds beyond `sub`, which the Worker must never keep or log.
const CLAIMED_EMAIL = "claimed-by-claude@claude.example";
const CLAIMED_NAME = "Claude Person";
const ACCESS_TOKEN = "access-token-SECRET";

let bound;
let ctx;
let claude;
let flags;

const b64url = (bytes) => btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
const text = (value) => b64url(new TextEncoder().encode(typeof value === "string" ? value : JSON.stringify(value)));

// Claude's side: the sign-in a reader makes at its approval page, as the code it sends back, its
// discovery document and key set, and its token endpoint, which answers that code once, for this
// client, its secret, its redirect URI and the verifier whose challenge the authorization carried,
// with an ID token of `claims`, signed by `signer` (the published key unless a test names another),
// under `header`, or exactly `raw` when a test writes the whole token.
function fakeClaude(keyPair, publicJwk) {
  const codes = new Map();
  let issued = 0;
  const fake = {
    exchanges: [],
    calls: [],
    discoveryFails: false,
    signIn(location, claims = {}, options = {}) {
      const asked = new URL(location);
      const code = `code-${(issued += 1)}`;
      codes.set(code, {
        challenge: asked.searchParams.get("code_challenge"),
        nonce: asked.searchParams.get("nonce"),
        claims,
        ...options,
      });
      return { code, state: asked.searchParams.get("state"), iss: ISSUER };
    },
    async fetch(input, init = {}) {
      const url = String(input instanceof Request ? input.url : input);
      fake.calls.push({ url, method: init.method ?? "GET", redirect: init.redirect, timed: init.signal instanceof AbortSignal, headers: init.headers });
      if (url === DISCOVERY_URL) {
        if (fake.discoveryFails) return Response.json({ error: "down" }, { status: 503 });
        return Response.json({ issuer: ISSUER, jwks_uri: JWKS_URL, token_endpoint: TOKEN_URL, id_token_signing_alg_values_supported: ["ES256", "RS256"] });
      }
      if (url === JWKS_URL) return Response.json({ keys: fake.published ?? [publicJwk] });
      if (url !== TOKEN_URL) throw new Error(`no network in a test: ${url}`);
      const body = JSON.parse(init.body);
      fake.exchanges.push({ ...body, contentType: init.headers?.["Content-Type"] });
      const held = codes.get(body.code);
      codes.delete(body.code);
      const challenge = held && b64url(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(body.code_verifier ?? ""))));
      const good =
        held &&
        challenge === held.challenge &&
        body.client_id === CLIENT_ID &&
        body.client_secret === CLIENT_SECRET &&
        body.redirect_uri === CALLBACK &&
        body.grant_type === "authorization_code";
      if (!good) return Response.json({ error: "invalid_grant" }, { status: 400 });
      const claims = {
        iss: ISSUER,
        aud: CLIENT_ID,
        iat: SECONDS,
        nbf: SECONDS,
        exp: SECONDS + 600,
        auth_time: SECONDS,
        nonce: held.nonce,
        email: CLAIMED_EMAIL,
        email_verified: true,
        name: CLAIMED_NAME,
        ...held.claims,
      };
      const idToken =
        held.raw ?? (await new SignJWT(claims).setProtectedHeader({ alg: "ES256", kid: "key-1", ...held.header }).sign(held.signer ?? keyPair.privateKey));
      return Response.json({ access_token: ACCESS_TOKEN, token_type: "Bearer", expires_in: 3600, scope: "openid", id_token: idToken });
    },
  };
  return fake;
}

// Flagship's side (ADR-0109): the binding `env.FLAGS`, with `getBooleanValue(key, fallback, context)`
// as Cloudflare documents it, answering `fallback` for a flag no rule is set for. Each flag's rule is
// a function of the context, as the dashboard's rules are of the one the Worker sends, and `calls`
// keeps what the Worker asked, deep-copied. The dashboard's rule for `claude-login` is the preview one.
function fakeFlags() {
  const fake = {
    calls: [],
    rules: { "claude-login": (context) => context.preview === true },
    failure: null,
    async getBooleanValue(key, fallback, context) {
      fake.calls.push({ key, fallback, context: structuredClone(context) });
      if (fake.failure) throw fake.failure;
      return fake.rules[key] ? fake.rules[key](context) : fallback;
    },
  };
  return fake;
}

// The keys are made once: generating a pair is the slow part of a test. `other` is a key Claude
// never published.
const keys = (async () => {
  const pair = await generateKeyPair("ES256", { extractable: true });
  const other = await generateKeyPair("ES256", { extractable: true });
  const publicJwk = { ...(await exportJWK(pair.publicKey)), kid: "key-1", alg: "ES256", use: "sig" };
  return { pair, other, publicJwk };
})();

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  const { pair, publicJwk } = await keys;
  claude = fakeClaude(pair, publicJwk);
  vi.stubGlobal("fetch", (...args) => claude.fetch(...args));
  flags = fakeFlags();
  bound = { FLAGS: flags, REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL: { sent: [], async send(message) { this.sent.push(message); } } };
  Object.assign(env, bound, {
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
    CYRIS_HOSTED_CLAUDE_CLIENT_ID: CLIENT_ID,
    CYRIS_HOSTED_CLAUDE_CLIENT_SECRET: CLIENT_SECRET,
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  // alpha and bravo are registered; ana reads alpha, bea bravo, and dee is invited with no tenant.
  const registry = tenantRegistry(env);
  for (const tenant of ["alpha", "bravo"]) await registry.register(tenant);
  await registry.invite("alpha", "ana@example.com");
  await registry.invite("bravo", "bea@example.com");
  await registry.inviteAddress("dee@example.com");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

// One request through hosted.js. A form is posted from this origin, as a browser's is.
async function call(path, { method = "GET", form, cookies = [] } = {}) {
  const headers = new Headers();
  if (cookies.length) headers.set("Cookie", cookies.join("; "));
  let body;
  if (form) {
    headers.set("Content-Type", "application/x-www-form-urlencoded");
    headers.set("Origin", ORIGIN);
    body = new URLSearchParams(form).toString();
  }
  const response = await worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers, body }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

const registryRows = (table) => bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();
const registryTables = () =>
  bound.REGISTRY.getByName(REGISTRY_NAME)
    .ctx.storage.sql.exec("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%'")
    .toArray()
    .map((row) => row.name);
const setCookies = (response) => response.headers.getSetCookie();
const cookieNamed = (response, name) => setCookies(response).find((cookie) => cookie.startsWith(`${name}=`));
const valueOf = (cookie) => cookie.split(";")[0];

// A link mailed to `email`, as the registry records it: the raw token, which only the mail carries.
async function link(email, { invitation = false } = {}) {
  const token = newToken();
  await tenantRegistry(env).issueSignIn(email, await tokenHash(token), { invitation });
  return token;
}

const linkUsed = async (token) => {
  const hash = await tokenHash(token);
  return registryRows("invites").find((row) => row.code === hash).used_at !== null;
};

// The reader at Claude: from the response that sent them there, approving as `claims`, back at the
// callback with Claude's answer and the flow's cookie. `answer` replaces Claude's query.
async function viaClaude(started, claims, { answer, ...options } = {}) {
  expect(started.status).toBe(303);
  const { code, state, iss } = claude.signIn(started.headers.get("Location"), claims, options);
  const query = new URLSearchParams(answer ?? { code, state, iss });
  return call(`/login/claude/callback?${query}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] });
}

const sessionOf = async (response) => {
  const cookie = cookieNamed(response, SESSION_COOKIE);
  return cookie ? tenantRegistry(env).session(await tokenHash(valueOf(cookie).split("=")[1])) : null;
};

// The binding a confirm page's form names, which is its sealed cookie's id.
const pendingOf = (shown) => JSON.parse(atob(valueOf(cookieNamed(shown, LINK_COOKIE)).split("=")[1].split(".")[0].replaceAll("-", "+").replaceAll("_", "/")));

// The reader's answer on the confirm page Claude's return from a link's page shows.
const answerLink = (shown, decision = "link") =>
  call("/login/claude/link", { method: "POST", form: { binding: pendingOf(shown).id, decision }, cookies: [valueOf(cookieNamed(shown, LINK_COOKIE))] });

// A link's page through Claude, then the confirm page, linked.
async function linkViaClaude(started, claims) {
  const shown = await viaClaude(started, claims);
  expect(shown.status).toBe(200);
  return answerLink(shown);
}

const fromLink = (token, next) => call("/login/confirm", { method: "POST", form: { token, provider: "claude", ...(next ? { next } : {}) } });
const fromLogin = (next) => call("/login/claude", { method: "POST", form: next ? { next } : {} });

describe("binding a Claude account through a mailed link", () => {
  it("makes the tenant of an invitation's address, binds the account, and sets the tenant up", async () => {
    const token = await link("dee@example.com", { invitation: true });

    const back = await linkViaClaude(await fromLink(token), { sub: "claude-sub-dee" });

    expect(back.status).toBe(303);
    expect(back.headers.get("Location")).toBe("/");
    const session = await sessionOf(back);
    expect(session).toMatchObject({ email: "dee@example.com", status: "active" });
    expect(session.tenant_id).toMatch(/^[a-z2-7]{12}$/);
    expect(registryRows("identities")).toEqual([{ provider: "claude", subject: "claude-sub-dee", email: "dee@example.com", created_at: "2026-12-17T06:00:00+00:00" }]);
    expect(Object.keys(bound.TENANT_DB.getByName(session.tenant_id).tables())).toEqual(expect.arrayContaining(["settings", "sources"]));
    expect(await linkUsed(token)).toBe(true);
  });

  it("binds an existing member's account from an ordinary link, and signs it in from /login from then on, with the one notice mail", async () => {
    const first = await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });
    expect(await sessionOf(first)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });

    const again = await viaClaude(await fromLogin(), { sub: "claude-sub-ana" });

    expect(again.status).toBe(303);
    expect(again.headers.get("Location")).toBe("/");
    expect(await sessionOf(again)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
    expect(registryRows("identities")).toHaveLength(1);
    expect(bound.MAIL.sent.map((mail) => mail.subject)).toEqual([EN["sign_in.claude_mail_subject"]]);
  });

  it("sets the member's last sign-in date at the link's sign-in and at each sign-in from /login", async () => {
    const lastSignIn = () => registryRows("members").find((row) => row.email === "ana@example.com").last_sign_in_on;
    expect(lastSignIn()).toBeNull();
    await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });
    expect(lastSignIn()).toBe("2026-12-17");

    bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec("UPDATE members SET last_sign_in_on = '2026-01-01'");
    await viaClaude(await fromLogin(), { sub: "claude-sub-ana" });

    expect(lastSignIn()).toBe("2026-12-17");
  });

  it("returns to the page that sent the reader to sign in, and to the consent page only while the Worker has OAuth", async () => {
    await linkViaClaude(await fromLink(await link("ana@example.com"), "/settings"), { sub: "claude-sub-ana" });

    expect((await viaClaude(await fromLogin("/settings"), { sub: "claude-sub-ana" })).headers.get("Location")).toBe("/settings");
    expect((await viaClaude(await fromLogin("https://evil.example/"), { sub: "claude-sub-ana" })).headers.get("Location")).toBe("/");
    expect((await viaClaude(await fromLogin("/authorize"), { sub: "claude-sub-ana" })).headers.get("Location")).toBe("/");
  });

  it("gives an account no link bound a 403 that says how to bind it, and no tenant and no session", async () => {
    const tenants = (await tenantRegistry(env).tenants()).length;

    const refused = await viaClaude(await fromLogin(), { sub: "claude-sub-stranger" });

    expect(refused.status).toBe(403);
    const html = await refused.text();
    expect(html).toContain(EN["sign_in.claude_unbound_title"]);
    expect(html).toContain(EN["sign_in.claude_unbound"]);
    expect(cookieNamed(refused, SESSION_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([]);
    expect(registryRows("sessions")).toEqual([]);
    expect((await tenantRegistry(env).tenants()).length).toBe(tenants);
    // An invited address with no tenant yet gets none from an account no link bound.
    expect(registryRows("tenants").map((row) => row.id).sort()).toEqual(["alpha", "bravo"]);
  });

  it("lets a reader hold a Google account and a Claude account, each signing in alone", async () => {
    const registry = tenantRegistry(env);
    const google = { provider: "google", subject: "google-sub-ana" };
    await registry.issueSignIn("ana@example.com", await tokenHash("g".repeat(43)));
    await registry.redeemSignIn(await tokenHash("g".repeat(43)), await tokenHash("s".repeat(43)), { identity: google });

    const linked = await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });

    expect(await sessionOf(linked)).toMatchObject({ email: "ana@example.com" });
    expect(registryRows("identities").map((row) => `${row.provider}:${row.subject}`).sort()).toEqual(["claude:claude-sub-ana", "google:google-sub-ana"]);
    expect(await registry.identitySignIn(google, await tokenHash("t".repeat(43)))).toMatchObject({ tenant: "alpha" });
    expect(await sessionOf(await viaClaude(await fromLogin(), { sub: "claude-sub-ana" }))).toMatchObject({ email: "ana@example.com" });
    // The same subject at Google is another account: a provider's subject is only its own.
    expect(await registry.identitySignIn({ provider: "google", subject: "claude-sub-ana" }, await tokenHash("u".repeat(43)))).toBeNull();
  });

  it("tells a reader whose account is bound to another address so, and leaves the link unspent for Sign in", async () => {
    await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-shared" });
    const bea = await link("bea@example.com");

    const refused = await viaClaude(await fromLink(bea), { sub: "claude-sub-shared" });

    expect(refused.status).toBe(409);
    const html = await refused.text();
    expect(html).toContain(EN["sign_in.claude_bound_elsewhere"]);
    expect(html).not.toContain("ana@example.com");
    expect(cookieNamed(refused, SESSION_COOKIE)).toBeUndefined();
    expect(await linkUsed(bea)).toBe(false);
    expect(await sessionOf(await call("/login/confirm", { method: "POST", form: { token: bea } }))).toMatchObject({ email: "bea@example.com" });
    expect(registryRows("identities").map((row) => row.email)).toEqual(["ana@example.com"]);
  });

  it("refuses a link that was spent while the reader was at Claude, and starts no flow for a link that is spent or unknown", async () => {
    const token = await link("ana@example.com");
    const started = await fromLink(token);
    await call("/login/confirm", { method: "POST", form: { token } });

    const back = await viaClaude(started, { sub: "claude-sub-ana" });

    expect(back.status).toBe(400);
    expect(registryRows("identities")).toEqual([]);
    for (const spent of [token, newToken(), "not-a-token"]) {
      const refused = await fromLink(spent);
      expect(refused.status).toBe(400);
      expect(cookieNamed(refused, FLOW_COOKIE)).toBeUndefined();
    }
  });
});

describe("the confirm step between Claude and the link", () => {
  it("names the link's address and binds and spends nothing until the reader links", async () => {
    const token = await link("ana@example.com");

    const shown = await viaClaude(await fromLink(token), { sub: "claude-sub-clicker" });

    expect(shown.status).toBe(200);
    const html = await shown.text();
    expect(html).toContain("This sign-in link is for ana@example.com.");
    expect(html).toContain(EN["sign_in.claude_link_title"]);
    expect(html).toContain(`<form method="post" action="/login/claude/link"><input type="hidden" name="binding" value="${pendingOf(shown).id}">`);
    expect(html).not.toContain(token);
    expect(cookieNamed(shown, FLOW_COOKIE)).toMatch(/Max-Age=0/);
    expect(cookieNamed(shown, LINK_COOKIE)).toMatch(new RegExp(`^${LINK_COOKIE}=[A-Za-z0-9_-]+\\.[0-9a-f]{64}; Max-Age=600; Path=/; Secure; HttpOnly; SameSite=Lax$`));
    expect(registryRows("identities")).toEqual([]);
    expect(registryRows("sessions")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);

    const linked = await answerLink(shown);

    expect(linked.status).toBe(303);
    expect(await sessionOf(linked)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
    expect(registryRows("identities").map((row) => [row.provider, row.subject, row.email])).toEqual([["claude", "claude-sub-clicker", "ana@example.com"]]);
    expect(await linkUsed(token)).toBe(true);
  });

  it("spends nothing and binds nothing when the reader declines, and the link still signs in", async () => {
    const token = await link("ana@example.com");
    const shown = await viaClaude(await fromLink(token), { sub: "claude-sub-clicker" });

    const declined = await answerLink(shown, "decline");

    expect(declined.status).toBe(200);
    expect(await declined.text()).toContain(EN["sign_in.claude_declined"]);
    expect(cookieNamed(declined, LINK_COOKIE)).toMatch(/Max-Age=0/);
    expect(registryRows("identities")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);
    expect(await sessionOf(await call("/login/confirm", { method: "POST", form: { token } }))).toMatchObject({ email: "ana@example.com" });
  });

  it("links the address of the page the reader answered, and nothing for a page a later one replaced", async () => {
    const first = await viaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-1" });
    const second = await viaClaude(await fromLink(await link("bea@example.com")), { sub: "claude-sub-2" });

    const stale = await call("/login/claude/link", {
      method: "POST",
      form: { binding: pendingOf(first).id, decision: "link" },
      cookies: [valueOf(cookieNamed(second, LINK_COOKIE))],
    });

    expect(stale.status).toBe(409);
    expect(await stale.text()).toContain(EN["sign_in.claude_link_replaced"]);
    expect(registryRows("identities")).toEqual([]);
    expect(await sessionOf(await answerLink(second))).toMatchObject({ email: "bea@example.com" });
  });

  it("refuses a confirm with no cookie, a forged one, one sealed under another secret, one past its ten minutes and one posted again", async () => {
    const token = await link("ana@example.com");
    const shown = await viaClaude(await fromLink(token), { sub: "claude-sub-clicker" });
    const sealed = valueOf(cookieNamed(shown, LINK_COOKIE));
    const [payload, seal] = sealed.split("=")[1].split(".");
    const forged = { ...pendingOf(shown), subject: "claude-sub-forged" };
    const form = { binding: pendingOf(shown).id, decision: "link" };
    const refused = async (cookies) => {
      const back = await call("/login/claude/link", { method: "POST", form, cookies });
      expect(back.status).toBe(400);
      expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
    };

    await refused([]);
    await refused([`${LINK_COOKIE}=${text(forged)}.${seal}`]);
    await refused([`${LINK_COOKIE}=${payload}.${"0".repeat(64)}`]);
    expect(registryRows("identities")).toEqual([]);
    // The same payload sealed with the Google client's label cannot be told from none either: the
    // seal's label is the provider's, so a Google confirm cookie is no Claude one.
    await refused([`__Host-google_link=${payload}.${seal}`]);
    vi.setSystemTime(new Date(AT.getTime() + 11 * 60 * 1000));
    await refused([sealed]);
    vi.setSystemTime(AT);
    expect((await answerLink(shown)).status).toBe(303);
    await refused([sealed]);
    expect(registryRows("identities")).toHaveLength(1);
  });

  it("asks nothing of an account bound to the link's address already: the link signs it in", async () => {
    await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });
    vi.setSystemTime(new Date(AT.getTime() + 2 * 60 * 1000));
    bound.MAIL.sent.length = 0;

    const back = await viaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });

    expect(back.status).toBe(303);
    expect(await sessionOf(back)).toMatchObject({ email: "ana@example.com" });
    expect(bound.MAIL.sent).toEqual([]);
  });

  it("refuses to bind Claude while the tenant's deletion is pending, and spends nothing", async () => {
    const token = await link("ana@example.com");
    const started = await fromLink(token);
    const registry = tenantRegistry(env);
    await registry.issueAccountLink("alpha", "ana@example.com", "delete", await tokenHash("d".repeat(43)));
    expect(await registry.redeemAccountLink(await tokenHash("d".repeat(43)), "delete")).toMatchObject({ tenant: "alpha" });

    const back = await viaClaude(started, { sub: "claude-sub-ana" });

    expect(back.status).toBe(409);
    expect(await back.text()).toContain(EN["sign_in.claude_waits"]);
    expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
    expect(cookieNamed(back, LINK_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);
  });

  it("answers anything but a POST with 405, and 404 with no Claude client", async () => {
    expect((await call("/login/claude/link")).status).toBe(405);
    expect((await call("/login/claude")).status).toBe(405);
    delete env.CYRIS_HOSTED_CLAUDE_CLIENT_SECRET;
    for (const path of ["/login/claude/link", "/login/claude", "/login/claude/callback", "/login/claude/stopped"]) {
      expect((await call(path, { method: path.endsWith("link") || path === "/login/claude" ? "POST" : "GET", form: path === "/login/claude" || path.endsWith("link") ? {} : undefined })).status, path).toBe(404);
    }
  });
});

describe("the flow's start", () => {
  it("sends the reader to Claude with the client, the callback, a state, a nonce, an S256 challenge, and the one scope openid", async () => {
    const started = await fromLogin("/settings");

    expect(started.status).toBe(303);
    const asked = new URL(started.headers.get("Location"));
    expect(asked.origin + asked.pathname).toBe(AUTHORIZE);
    expect(Object.fromEntries(asked.searchParams)).toEqual({
      response_type: "code",
      client_id: CLIENT_ID,
      redirect_uri: CALLBACK,
      scope: "openid",
      state: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/),
      nonce: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/),
      code_challenge: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/),
      code_challenge_method: "S256",
    });
    // No email or profile is asked, and no secret is in the address.
    expect(started.headers.get("Location")).not.toMatch(/email|profile|offline_access|SECRET/);
    expect(claude.calls).toEqual([]);
  });

  it("keeps the flow in a __Host- cookie for ten minutes, HttpOnly, Secure, SameSite=Lax, Path=/ and host-only, with the nonce and no secret", async () => {
    const started = await fromLogin();
    const cookie = cookieNamed(started, FLOW_COOKIE);
    const flow = JSON.parse(atob(valueOf(cookie).split("=")[1].replaceAll("-", "+").replaceAll("_", "/")));

    expect(cookie).toMatch(/; Max-Age=600; Path=\/; Secure; HttpOnly; SameSite=Lax$/);
    expect(cookie).not.toMatch(/Domain=/i);
    const asked = new URL(started.headers.get("Location")).searchParams;
    expect(flow).toEqual({ state: asked.get("state"), verifier: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/), nonce: asked.get("nonce"), next: "/" });
    expect(cookie).not.toContain(CLIENT_SECRET);
  });

  it("carries a link's raw token in the cookie, never its hash, and puts it in no URL", async () => {
    const token = await link("ana@example.com");
    const started = await fromLink(token);

    expect(started.headers.get("Location")).not.toContain(token);
    expect(started.headers.get("Location")).not.toContain(await tokenHash(token));
    const flow = JSON.parse(atob(valueOf(cookieNamed(started, FLOW_COOKIE)).split("=")[1].replaceAll("-", "+").replaceAll("_", "/")));
    expect(flow.token).toBe(token);
  });

  it("refuses a start posted from another site", async () => {
    const response = await worker.fetch(
      new Request(`${ORIGIN}/login/claude`, { method: "POST", headers: { Origin: "https://evil.example", "Content-Type": "application/x-www-form-urlencoded" }, body: "" }),
      env,
      ctx,
    );

    expect(response.status).toBe(403);
    expect(cookieNamed(response, FLOW_COOKIE)).toBeUndefined();
  });
});

describe("the exchange and the ID token", () => {
  it("exchanges the code with a JSON body holding the client's secret, the verifier and the same redirect URI, and follows no redirect", async () => {
    await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });

    const [exchange] = claude.exchanges;
    expect(exchange).toEqual({
      grant_type: "authorization_code",
      code: expect.stringMatching(/^code-/),
      code_verifier: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/),
      redirect_uri: CALLBACK,
      client_id: CLIENT_ID,
      client_secret: CLIENT_SECRET,
      contentType: "application/json",
    });
    // The secret is sent in the body in place of a client assertion, never as HTTP Basic.
    expect(exchange).not.toHaveProperty("client_assertion");
    const call = claude.calls.find((entry) => entry.url === TOKEN_URL);
    expect(call).toMatchObject({ method: "POST", redirect: "manual", timed: true });
    expect(JSON.stringify(call.headers)).not.toMatch(/authorization|basic/i);
    // Its keys come from the discovery document's jwks_uri, read for this sign-in.
    expect(claude.calls.map((entry) => entry.url)).toEqual([TOKEN_URL, DISCOVERY_URL, JWKS_URL]);
    expect(claude.calls.filter((entry) => entry.url !== TOKEN_URL).every((entry) => entry.redirect === "manual" && entry.timed)).toBe(true);
  });

  // ana's account is bound, so every refusal below is the Worker's own, not the registry's.
  describe("refused", () => {
    beforeEach(async () => {
      await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });
      claude.exchanges.length = 0;
      claude.calls.length = 0;
    });

    const refusedWith = async (back) => {
      expect(back.status).toBe(400);
      expect(await back.text()).toContain(EN["sign_in.failed"]);
      expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
      expect(cookieNamed(back, FLOW_COOKIE)).toMatch(/Max-Age=0/);
    };
    const signedAs = (claims, options) => async () => refusedWith(await viaClaude(await fromLogin(), { sub: "claude-sub-ana", ...claims }, options));

    it.each([
      ["another client's audience", { aud: "clid_another" }],
      ["an audience list that lacks this client", { aud: ["clid_another"] }],
      ["another issuer", { iss: "https://identity.example/users" }],
      ["Google's issuer", { iss: "https://accounts.google.com" }],
      ["no issuer", { iss: undefined }],
      ["a token past its expiry", { exp: SECONDS - 1 }],
      ["a token with no expiry", { exp: undefined }],
      ["a token not yet valid", { nbf: SECONDS + 3600 }],
      ["another nonce", { nonce: newToken() }],
      ["no nonce", { nonce: undefined }],
      ["no subject", { sub: undefined }],
      ["an empty subject", { sub: "" }],
      ["a subject that is no string", { sub: 7 }],
      ["a subject longer than 255 characters", { sub: "s".repeat(256) }],
    ])("an ID token with %s", async (_, claims) => {
      await signedAs(claims)();
    });

    it("an ID token signed by a key Claude did not publish", async () => {
      const { other } = await keys;
      await signedAs({}, { signer: other.privateKey })();
    });

    it.each([
      ["a key id Claude does not publish", { kid: "key-2" }],
      ["RS256 in its header", { alg: "RS256" }],
      ["no algorithm", { alg: "none" }],
    ])("an ID token with %s", async (_, header) => {
      if (header.alg === "RS256" || header.alg === "none") {
        // The header is rewritten by hand, since jose will not sign with the wrong algorithm.
        const token = `${text({ ...header, kid: "key-1" })}.${text({ iss: ISSUER, aud: CLIENT_ID, sub: "claude-sub-ana", exp: SECONDS + 600 })}.${b64url(new Uint8Array(64))}`;
        await signedAs({}, { raw: token })();
      } else {
        await signedAs({}, { header })();
      }
    });

    it("an ID token that is not a JWT, a JWT with a payload changed after it was signed, and a key set that has none of the key's algorithm", async () => {
      await signedAs({}, { raw: "not.a.jwt" })();
      const { pair } = await keys;
      const good = await new SignJWT({ iss: ISSUER, aud: CLIENT_ID, sub: "claude-sub-ana", exp: SECONDS + 600, nonce: "x" }).setProtectedHeader({ alg: "ES256", kid: "key-1" }).sign(pair.privateKey);
      const [head, , signature] = good.split(".");
      await signedAs({}, { raw: `${head}.${text({ iss: ISSUER, aud: CLIENT_ID, sub: "claude-sub-other", exp: SECONDS + 600 })}.${signature}` })();
      claude.published = [{ ...(await keys).publicJwk, alg: "RS256" }];
      await signedAs({})();
    });

    it("every token above, with Claude's discovery document down", async () => {
      claude.discoveryFails = true;
      await signedAs({})();
    });

    it("an authorization code Claude's token endpoint refuses, and a token endpoint that cannot be reached", async () => {
      const started = await fromLogin();
      await refusedWith(await call(`/login/claude/callback?${new URLSearchParams({ code: "never-issued", state: new URL(started.headers.get("Location")).searchParams.get("state"), iss: ISSUER })}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] }));
      const unreachable = await fromLogin();
      const { code, state, iss } = claude.signIn(unreachable.headers.get("Location"), { sub: "claude-sub-ana" });
      vi.spyOn(console, "error").mockImplementation(() => {});
      vi.stubGlobal("fetch", async () => {
        throw new TypeError("network down");
      });
      await refusedWith(await call(`/login/claude/callback?${new URLSearchParams({ code, state, iss })}`, { cookies: [valueOf(cookieNamed(unreachable, FLOW_COOKIE))] }));
    });

    it("answers HEAD with 405, exchanging no code and opening no session", async () => {
      const started = await fromLogin();
      const { code, state, iss } = claude.signIn(started.headers.get("Location"), { sub: "claude-sub-ana" });
      const back = await worker.fetch(
        new Request(`${ORIGIN}/login/claude/callback?${new URLSearchParams({ code, state, iss })}`, { method: "HEAD", headers: { Cookie: valueOf(cookieNamed(started, FLOW_COOKIE)) } }),
        env,
        ctx,
      );

      expect(back.status).toBe(405);
      expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
      expect(claude.exchanges).toEqual([]);
    });

    it("accepts a token whose audience is a list with this client, and whose subject is any printable ASCII", async () => {
      const sub = "claude-sub-ana";
      const back = await viaClaude(await fromLogin(), { sub, aud: ["clid_other", CLIENT_ID] });
      expect(await sessionOf(back)).toMatchObject({ email: "ana@example.com" });
    });
  });

  describe("stopped before the code is exchanged", () => {
    const stoppedAt = (back, reason) => {
      expect(back.status).toBe(303);
      expect(back.headers.get("Location")).toBe(reason ? `/login/claude/stopped?reason=${reason}` : "/login/claude/stopped");
      expect(cookieNamed(back, FLOW_COOKIE)).toMatch(/Max-Age=0/);
      expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
      expect(claude.exchanges).toEqual([]);
      expect(claude.calls).toEqual([]);
    };

    it("redirects a state that is not the flow cookie's, or a callback with no flow, to a fixed page, asking Claude nothing", async () => {
      const started = await fromLogin();
      const { code, iss } = claude.signIn(started.headers.get("Location"), { sub: "claude-sub-ana" });
      const cookie = valueOf(cookieNamed(started, FLOW_COOKIE));

      stoppedAt(await call(`/login/claude/callback?${new URLSearchParams({ code, state: newToken(), iss })}`, { cookies: [cookie] }));
      stoppedAt(await call(`/login/claude/callback?${new URLSearchParams({ code, state: new URL(started.headers.get("Location")).searchParams.get("state"), iss })}`));
      stoppedAt(await call(`/login/claude/callback?${new URLSearchParams({ code, iss })}`, { cookies: [cookie] }));
      stoppedAt(await call(`/login/claude/callback?${new URLSearchParams({ code, state: "x", iss })}`, { cookies: [`${FLOW_COOKIE}=not-base64-json`] }));
    });

    it("redirects a callback whose iss is missing or is not Claude's issuer", async () => {
      for (const iss of [undefined, "", "https://accounts.google.com", "https://identity.anthropic.com/users/", "https://auth.claude.com"]) {
        claude.exchanges.length = 0;
        const started = await fromLogin();
        const { code, state } = claude.signIn(started.headers.get("Location"), { sub: "claude-sub-ana" });
        const query = new URLSearchParams({ code, state, ...(iss === undefined ? {} : { iss }) });
        stoppedAt(await call(`/login/claude/callback?${query}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] }));
      }
    });

    it("redirects an error, access_denied included, without calling it a decline", async () => {
      const started = await fromLogin();
      const { state } = claude.signIn(started.headers.get("Location"), {});
      const query = new URLSearchParams({ error: "access_denied", error_description: "the user declined the request", state, iss: ISSUER });

      const back = await call(`/login/claude/callback?${query}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] });

      stoppedAt(back, "incomplete");
      const page = await call(back.headers.get("Location"));
      expect(page.status).toBe(400);
      const html = await page.text();
      expect(html).toContain(EN["sign_in.claude_incomplete"]);
      // It does not say the reader declined: Claude answers access_denied to one who cannot approve too.
      expect(EN["sign_in.claude_incomplete"]).toContain("You may have declined it, or Claude may not let this account approve it");
      expect(EN["sign_in.claude_incomplete"]).not.toMatch(/^You declined|you declined the/);
    });

    it("shows a page that offers the mailed link, for either reason, and answers 404 to a POST or a missing client", async () => {
      for (const path of ["/login/claude/stopped", "/login/claude/stopped?reason=incomplete", "/login/claude/stopped?reason=anything-else"]) {
        const page = await call(path);
        expect(page.status, path).toBe(400);
        expect(await page.text(), path).toContain(EN["sign_in.ask_again"]);
      }
      expect((await call("/login/claude/stopped", { method: "POST", form: {} })).status).toBe(405);
    });
  });
});

describe("what is kept and what is logged", () => {
  const everything = async () => {
    const rows = [];
    for (const table of registryTables()) rows.push(...registryRows(table));
    return JSON.stringify(rows);
  };

  it("keeps the subject, the address and the time, and nothing else of Claude's answer, in the registry", async () => {
    const token = await link("ana@example.com");
    const back = await linkViaClaude(await fromLink(token), { sub: "claude-sub-ana" });
    await viaClaude(await fromLogin(), { sub: "claude-sub-ana" });
    const kept = await everything();

    expect(registryRows("identities")).toEqual([{ provider: "claude", subject: "claude-sub-ana", email: "ana@example.com", created_at: "2026-12-17T06:00:00+00:00" }]);
    for (const secret of [CLAIMED_EMAIL, CLAIMED_NAME, ACCESS_TOKEN, CLIENT_SECRET, token, "code-1", "code-2"]) expect(kept).not.toContain(secret);
    expect(kept).not.toContain(valueOf(cookieNamed(back, SESSION_COOKIE)).split("=")[1]);
    expect(kept).not.toMatch(/eyJ[A-Za-z0-9_-]{10,}\./);
    // Nor is it in the mail that tells the address.
    expect(JSON.stringify(bound.MAIL.sent)).not.toMatch(/claude-sub-ana|claude\.example|Claude Person/);
  });

  it("logs no token, code, secret, subject, name or address, on a success and on every refusal", async () => {
    const spies = ["log", "info", "warn", "error", "debug"].map((level) => vi.spyOn(console, level).mockImplementation(() => {}));
    await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });
    await viaClaude(await fromLogin(), { sub: "claude-sub-ana", aud: "clid_other" });
    await viaClaude(await fromLogin(), { sub: "claude-sub-ana" }, { answer: { error: "access_denied", state: "x", iss: ISSUER } });
    const started = await fromLogin();
    await call(`/login/claude/callback?${new URLSearchParams({ code: "never-issued", state: new URL(started.headers.get("Location")).searchParams.get("state"), iss: ISSUER })}`, {
      cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))],
    });
    claude.discoveryFails = true;
    await viaClaude(await fromLogin(), { sub: "claude-sub-ana" });

    const logged = JSON.stringify(spies.flatMap((spy) => spy.mock.calls));
    for (const secret of [CLIENT_SECRET, ACCESS_TOKEN, CLAIMED_EMAIL, CLAIMED_NAME, "claude-sub-ana", "code-", "never-issued", "ana@example.com", "eyJ"]) expect(logged).not.toContain(secret);
    expect(logged).toContain("claude sign-in");
  });
});

// A signed-in reader of `email`, through a mailed link's Sign in: the session cookie it set, as the
// request's Cookie names it. `invitation` mails the link as the operator's invite does, which no gap
// between asks holds, for a second session of one address.
async function signedIn(email, { invitation = false } = {}) {
  const response = await call("/login/confirm", { method: "POST", form: { token: await link(email, { invitation }) } });
  return valueOf(cookieNamed(response, SESSION_COOKIE));
}

// The settings page's request to `path` from the page served to `session`: its script's fetch, from
// `origin`, with that session's form token, as settings.js `post` makes it. `cookies` are the
// browser's others, a preview cookie among them.
async function fromSettings(path, session, { method = "POST", origin = ORIGIN, form = true, cookies = [] } = {}) {
  const headers = new Headers({ "Content-Type": "application/json" });
  const held = [...(session ? [session] : []), ...cookies];
  if (held.length) headers.set("Cookie", held.join("; "));
  if (method !== "GET") headers.set("Origin", origin);
  if (session && form) headers.set(FORM_TOKEN_HEADER, await formToken(session.split("=")[1]));
  const response = await worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers, body: method === "GET" ? undefined : "{}" }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

const linkFromSettings = (session, options) => fromSettings("/api/account/claude/link", session, options);
const unlinkFromSettings = (session, options) => fromSettings("/api/account/claude/unlink", session, options);
const claudeRow = async (session, options) => (await fromSettings("/api/account/claude", session, { method: "GET", ...options })).json();

// The reader at Claude from the settings page: its script went to the address the link route
// answered; back at the callback with Claude's answer, the flow's cookie and `session`, the session
// cookie the browser holds then, or none.
async function settingsViaClaude(started, claims, session, options = {}) {
  expect(started.status).toBe(200);
  const { url } = await started.json();
  const { code, state, iss } = claude.signIn(url, claims);
  const cookies = [valueOf(cookieNamed(started, FLOW_COOKIE)), ...(session ? [session] : [])];
  return call(`/login/claude/callback?${new URLSearchParams(options.answer ?? { code, state, iss })}`, { cookies });
}

describe("linking and unlinking Claude from the settings page", () => {
  it("binds the account to the session's address with no confirm page, and returns to the settings page, showing the address", async () => {
    const session = await signedIn("ana@example.com");
    expect(await claudeRow(session, { cookies: [PREVIEW] })).toEqual({ ok: true, linked: false, address: "ana@example.com" });

    const started = await linkFromSettings(session);
    expect(cookieNamed(started, FLOW_COOKIE)).toMatch(/; Max-Age=600; Path=\/; Secure; HttpOnly; SameSite=Lax$/);
    const back = await settingsViaClaude(started, { sub: "claude-sub-ana" }, session);

    expect(back.status).toBe(303);
    expect(back.headers.get("Location")).toBe("/settings#claude-linked");
    expect(cookieNamed(back, FLOW_COOKIE)).toMatch(/^__Host-claude_sign_in=; Max-Age=0;/);
    expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([{ provider: "claude", subject: "claude-sub-ana", email: "ana@example.com", created_at: "2026-12-17T06:00:00+00:00" }]);
    expect(await claudeRow(session)).toEqual({ ok: true, linked: true, address: "ana@example.com" });
    expect(await sessionOf(await viaClaude(await fromLogin(), { sub: "claude-sub-ana" }))).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
    expect(bound.MAIL.sent.map((mail) => [mail.to, mail.subject])).toEqual([["ana@example.com", EN["sign_in.claude_mail_subject"]]]);
  });

  it("answers the address at Claude as JSON, for the page's script, and keeps the settings page's policy closed to forms", async () => {
    const started = await linkFromSettings(await signedIn("ana@example.com"));
    const { ok, url } = await started.clone().json();
    const asked = new URL(url);

    expect(ok).toBe(true);
    expect(started.headers.get("Content-Type")).toBe("application/json");
    expect(asked.origin + asked.pathname).toBe(AUTHORIZE);
    expect(asked.searchParams.get("redirect_uri")).toBe(CALLBACK);
    expect(asked.searchParams.get("scope")).toBe("openid");
    for (const page of Object.values(BUILT.pages)) {
      const policy = sharedPagePolicy(ORIGIN, page);
      expect(policy).toContain("form-action 'none'");
      expect(policy).not.toContain("auth.claude.com");
    }
  });

  it("binds nothing for a flow another session started, nor with no session at the return", async () => {
    const ana = await signedIn("ana@example.com");
    const bea = await signedIn("bea@example.com");
    const anaAgain = await signedIn("ana@example.com", { invitation: true });

    for (const [label, session] of [
      ["another address's session", bea],
      ["another session of the same address", anaAgain],
      ["no session", null],
    ]) {
      const back = await settingsViaClaude(await linkFromSettings(ana), { sub: "claude-sub-ana" }, session);
      expect(back.headers.get("Location"), label).toBe("/settings#claude-failed");
    }
    expect(registryRows("identities")).toEqual([]);
  });

  it("binds nothing for an account linked to another address, and says so in its own words", async () => {
    const bea = await signedIn("bea@example.com");
    await settingsViaClaude(await linkFromSettings(bea), { sub: "claude-sub-shared" }, bea);
    const ana = await signedIn("ana@example.com");

    const back = await settingsViaClaude(await linkFromSettings(ana), { sub: "claude-sub-shared" }, ana);

    expect(back.headers.get("Location")).toBe("/settings#claude-elsewhere");
    expect(registryRows("identities")).toEqual([expect.objectContaining({ subject: "claude-sub-shared", email: "bea@example.com" })]);
    expect(EN["account.claude_bound_elsewhere"]).not.toBe(EN["sign_in.claude_bound_elsewhere"]);
  });

  it("goes back with a notice that nothing was linked for an error, a wrong iss and a bad ID token, and with nothing exchanged for the first two", async () => {
    const ana = await signedIn("ana@example.com");
    for (const answer of [{ error: "access_denied", state: "ignored", iss: ISSUER }, { iss: "https://accounts.google.com" }]) {
      const started = await linkFromSettings(ana);
      const { state } = claude.signIn((await started.clone().json()).url, { sub: "claude-sub-ana" });
      const back = await settingsViaClaude(started, {}, ana, { answer: { code: "c", state, ...answer, ...(answer.error ? { state } : {}) } });
      expect(back.headers.get("Location")).toBe("/settings#claude-failed");
    }
    expect(claude.exchanges).toEqual([]);
    const bad = await settingsViaClaude(await linkFromSettings(ana), { sub: "claude-sub-ana", aud: "clid_other" }, ana);
    expect(bad.headers.get("Location")).toBe("/settings#claude-failed");
    expect(registryRows("identities")).toEqual([]);
  });

  it("refuses to bind while the tenant's deletion is pending, and says so", async () => {
    const ana = await signedIn("ana@example.com");
    const started = await linkFromSettings(ana);
    const registry = tenantRegistry(env);
    await registry.issueAccountLink("alpha", "ana@example.com", "delete", await tokenHash("d".repeat(43)));
    await registry.redeemAccountLink(await tokenHash("d".repeat(43)), "delete");

    const back = await settingsViaClaude(started, { sub: "claude-sub-ana" }, ana);

    expect(back.headers.get("Location")).toBe("/settings#claude-pending");
    expect(registryRows("identities")).toEqual([]);
    expect(bound.MAIL.sent.filter((mail) => mail.subject === EN["sign_in.claude_mail_subject"])).toEqual([]);
  });

  it("unlinks every Claude account of the session's address and no Google account, after which Continue with Claude at /login is refused", async () => {
    const ana = await signedIn("ana@example.com");
    for (const sub of ["claude-sub-ana", "claude-sub-ana-2"]) await settingsViaClaude(await linkFromSettings(ana), { sub }, ana);
    const registry = tenantRegistry(env);
    await registry.linkIdentity(await tokenHash(ana.split("=")[1]), { provider: "google", subject: "google-sub-ana" });
    const bea = await signedIn("bea@example.com");
    await settingsViaClaude(await linkFromSettings(bea), { sub: "claude-sub-bea" }, bea);
    expect(registryRows("identities")).toHaveLength(4);

    const unlinked = await unlinkFromSettings(ana);

    expect(unlinked.status).toBe(200);
    expect(await unlinked.json()).toEqual({ ok: true, linked: false, note: EN["account.claude_unlinked"] });
    expect(registryRows("identities").map((row) => `${row.provider}:${row.subject}`).sort()).toEqual(["claude:claude-sub-bea", "google:google-sub-ana"]);
    expect((await viaClaude(await fromLogin(), { sub: "claude-sub-ana" })).status).toBe(403);
    // Unlinking ends no session.
    expect((await fromSettings("/api/account/claude", ana, { method: "GET", cookies: [PREVIEW] })).status).toBe(200);
  });

  it("refuses a link or an unlink posted from another site, without the page's form token, or with no session", async () => {
    const ana = await signedIn("ana@example.com");

    for (const path of ["/api/account/claude/link", "/api/account/claude/unlink"]) {
      expect((await fromSettings(path, ana, { origin: "https://evil.example" })).status, path).toBe(403);
      expect((await fromSettings(path, ana, { form: false })).status, path).toBe(403);
      expect((await fromSettings(path, null)).status, path).not.toBe(200);
    }
    expect(registryRows("identities")).toEqual([]);
  });

  for (const unset of ["CYRIS_HOSTED_CLAUDE_CLIENT_ID", "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET"]) {
    it(`answers 404 on the three settings routes while ${unset} is unset, so the page shows no Claude row`, async () => {
      const session = await signedIn("ana@example.com");
      delete env[unset];

      for (const [path, method] of [["/api/account/claude", "GET"], ["/api/account/claude/link", "POST"], ["/api/account/claude/unlink", "POST"]]) {
        expect((await fromSettings(path, session, { method, cookies: [PREVIEW] })).status, path).toBe(404);
      }
    });
  }
});

describe("who is shown the Claude link on the settings page", () => {
  it("answers 404 to a browser with no preview cookie while no account is linked, and 200 to one that has it", async () => {
    const session = await signedIn("ana@example.com");

    expect((await fromSettings("/api/account/claude", session, { method: "GET" })).status).toBe(404);
    expect(await claudeRow(session, { cookies: [PREVIEW] })).toMatchObject({ ok: true, linked: false });
    expect((await fromSettings("/api/account/claude", session, { method: "GET", cookies: [`${CLAUDE_PREVIEW_COOKIE}=0`] })).status).toBe(404);
  });

  it("answers every browser while the flag is true for everyone, and a reader with Claude linked always, flag or not", async () => {
    const session = await signedIn("ana@example.com");
    await settingsViaClaude(await linkFromSettings(session), { sub: "claude-sub-ana" }, session);

    expect(await claudeRow(session)).toEqual({ ok: true, linked: true, address: "ana@example.com" });
    const other = await signedIn("bea@example.com");
    expect((await fromSettings("/api/account/claude", other, { method: "GET" })).status).toBe(404);
    flags.rules["claude-login"] = () => true;
    expect(await claudeRow(other)).toMatchObject({ ok: true, linked: false });
    flags.rules["claude-login"] = () => false;
    expect(await claudeRow(session)).toEqual({ ok: true, linked: true, address: "ana@example.com" });
  });

  it("asks the flag for the reader's tenant and preview and nothing else, and not at all for a reader with Claude linked", async () => {
    const ana = await signedIn("ana@example.com");
    const bea = await signedIn("bea@example.com");

    await claudeRow(ana, { cookies: [PREVIEW] });
    await claudeRow(bea);

    expect(flags.calls).toEqual([
      { key: "claude-login", fallback: false, context: { preview: true, tenantId: "alpha" } },
      { key: "claude-login", fallback: false, context: { preview: false, tenantId: "bravo" } },
    ]);
    await settingsViaClaude(await linkFromSettings(ana), { sub: "claude-sub-ana" }, ana);
    flags.calls.length = 0;
    expect(await claudeRow(ana)).toMatchObject({ linked: true });
    expect(flags.calls).toEqual([]);
  });

  it("shows the field to the tenants a dashboard rule names, and to no other, preview cookie or not", async () => {
    flags.rules["claude-login"] = (context) => context.tenantId === "alpha";
    const ana = await signedIn("ana@example.com");
    const bea = await signedIn("bea@example.com");

    expect(await claudeRow(ana)).toMatchObject({ ok: true, linked: false });
    expect((await fromSettings("/api/account/claude", bea, { method: "GET", cookies: [PREVIEW] })).status).toBe(404);
  });

  it("answers 404 and breaks no request when the flag cannot be evaluated: no binding, no flag, a throw or a rejection", async () => {
    const session = await signedIn("ana@example.com");
    const failing = [
      () => delete env.FLAGS,
      () => {
        flags.rules = {};
      },
      () => {
        flags.failure = new Error("flagship is down for ana@example.com");
      },
      () => {
        flags.getBooleanValue = () => Promise.reject(new TypeError("rejected"));
      },
    ];
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    for (const [index, fail] of failing.entries()) {
      fail();
      expect((await fromSettings("/api/account/claude", session, { method: "GET", cookies: [PREVIEW] })).status, String(index)).toBe(404);
    }
    expect(errors.mock.calls.flat().join(" ")).not.toMatch(/ana@example\.com|alpha|flagship is down/);
  });

  it("answers the link and unlink routes to anyone who posts to them, shown the field or not: hiding is no access control", async () => {
    const session = await signedIn("ana@example.com");

    expect((await linkFromSettings(session)).status).toBe(200);
    expect((await unlinkFromSettings(session)).status).toBe(200);
  });

  it("takes only a true boolean for the flag being on", async () => {
    const session = await signedIn("ana@example.com");
    for (const value of ["true", "1", 1, "yes", "", null, undefined, {}]) {
      flags.rules["claude-login"] = () => value;
      expect((await fromSettings("/api/account/claude", session, { method: "GET" })).status, String(value)).toBe(404);
    }
  });
});

describe("the mail that tells an address a Claude account was linked to it", () => {
  const SETTINGS = `${ORIGIN}/settings#account`;
  const linkedMails = () => bound.MAIL.sent.filter((mail) => mail.subject === EN["sign_in.claude_mail_subject"]);

  it("is sent once to the address a link's confirm step bound, with when, the settings page and the support address", async () => {
    const token = await link("ana@example.com");
    bound.MAIL.sent.length = 0;

    await linkViaClaude(await fromLink(token), { sub: "claude-sub-ana" });

    expect(bound.MAIL.sent).toHaveLength(1);
    const [mail] = bound.MAIL.sent;
    expect(mail).toMatchObject({ to: "ana@example.com", from: "cyris@mail.example", replyTo: LEGAL.contacts.support, subject: EN["sign_in.claude_mail_subject"] });
    expect(mail.text).toContain("A Claude account was linked to your cyris sign-in at 2026-12-17 06:00 UTC.");
    expect(mail.text).toContain(`If this was not you, unlink it on your settings page, ${SETTINGS}, and write to ${LEGAL.contacts.support}.`);
    expect(mail.html).toContain(`href="${SETTINGS}"`);
  });

  it("is sent for an invitation's binding and for the settings page's, and not for a rebind, a sign-in or an account bound elsewhere", async () => {
    await linkViaClaude(await fromLink(await link("dee@example.com", { invitation: true })), { sub: "claude-sub-dee" });
    expect(linkedMails().map((mail) => mail.to)).toEqual(["dee@example.com"]);
    const ana = await signedIn("ana@example.com");
    await settingsViaClaude(await linkFromSettings(ana), { sub: "claude-sub-ana" }, ana);
    expect(linkedMails().map((mail) => mail.to)).toEqual(["dee@example.com", "ana@example.com"]);

    await settingsViaClaude(await linkFromSettings(ana), { sub: "claude-sub-ana" }, ana);
    await viaClaude(await fromLogin(), { sub: "claude-sub-ana" });
    const bea = await signedIn("bea@example.com");
    await settingsViaClaude(await linkFromSettings(bea), { sub: "claude-sub-ana" }, bea);

    expect(linkedMails()).toHaveLength(2);
  });

  describe("that cannot be sent", () => {
    const WEBHOOK = "https://discord.com/api/webhooks/1/operator-token";
    let posts;

    beforeEach(() => {
      posts = [];
      mailAlertThrottle.reset();
      env[OPERATOR_WEBHOOK] = WEBHOOK;
      vi.stubGlobal("fetch", async (url, init) => {
        if (String(url) !== WEBHOOK) return claude.fetch(url, init);
        posts.push(JSON.parse(init.body).content);
        return new Response(null, { status: 204 });
      });
      vi.spyOn(console, "error").mockImplementation(() => {});
      vi.spyOn(console, "log").mockImplementation(() => {});
      env.MAIL = {
        async send(message) {
          throw Object.assign(new Error(`refused ${message.to}`), { code: "E_RECIPIENT_NOT_ALLOWED" });
        },
      };
    });

    it("still signs the reader in and binds the account, and tells the operator the Claude kind without the address", async () => {
      const back = await linkViaClaude(await fromLink(await link("ana@example.com")), { sub: "claude-sub-ana" });

      expect(back.status).toBe(303);
      expect(await sessionOf(back)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
      expect(registryRows("identities")).toHaveLength(1);
      expect(posts).toHaveLength(1);
      expect(posts[0]).toContain(`[alpha] ${WORDING.mail_failed}`);
      expect(posts[0]).toContain(WORDING.mail_kinds.claude_linked);
      expect(posts[0]).not.toMatch(/ana@example\.com|claude-sub-ana|E_RECIPIENT/);
    });
  });
});

// What a reader's confirmed deletion does to a Claude row, through the Worker (the registry's own
// rows are in tenant_registry.test.js).
describe("a deletion confirmed through the Worker", () => {
  it("deletes the reader's Claude row at once and leaves Google's, and Continue with Claude then signs no one in", async () => {
    const ana = await signedIn("ana@example.com");
    await settingsViaClaude(await linkFromSettings(ana), { sub: "claude-sub-ana" }, ana);
    const registry = tenantRegistry(env);
    await registry.linkIdentity(await tokenHash(ana.split("=")[1]), { provider: "google", subject: "google-sub-ana" });
    const token = newToken();
    await registry.issueAccountLink("alpha", "ana@example.com", "delete", await tokenHash(token));

    const pressed = await worker.fetch(
      new Request(`${ORIGIN}/account/delete`, { method: "POST", headers: { "Content-Type": "application/json", Origin: ORIGIN }, body: JSON.stringify({ token }) }),
      env,
      ctx,
    );
    await Promise.all(ctx.pending.splice(0));

    expect(pressed.status).toBe(200);
    expect(registryRows("identities").map((row) => `${row.provider}:${row.subject}`)).toEqual(["google:google-sub-ana"]);
    expect((await viaClaude(await fromLogin(), { sub: "claude-sub-ana" })).status).toBe(403);
    // The tenant is pending, as the link made it, and cancelling restores no row.
    expect((await tenantRegistry(env).tenant("alpha")).status).toBe("pending_deletion");
    await registry.cancelDeletion("alpha");
    expect(registryRows("identities").map((row) => row.provider)).toEqual(["google"]);
  });
});

// The sign-in pages (ADR-0105): the button is Claude's own, drawn only to whom it is for, and the
// page's policy and peer styling follow the buttons the response draws.
describe("the sign-in pages with Claude", () => {
  const CLAUDE_BUTTON = /<button type="submit" (?:name="provider" value="claude" )?class="claude-button claude-button-dark"><svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="#D97757" d="M11\.376 24L10\.776 23\.544[^"]*L11\.376 24Z"\/><\/svg>Continue with Claude<\/button>/;
  const policyOf = (response) => response.headers.get("Content-Security-Policy");
  const shownTo = (path) => call(path, { cookies: [PREVIEW] });

  it("draws no Claude button to a browser with no preview cookie, while the app is in testing", async () => {
    for (const path of ["/login", "/login/confirm"]) {
      const response = await call(path);
      const html = await response.text();
      expect(html, path).not.toContain("claude-button");
      expect(html, path).not.toContain("Continue with Claude");
      expect(policyOf(response), path).not.toContain("auth.claude.com");
    }
  });

  it("draws the Claude button to a browser with the preview cookie, on /login and beside the link's Sign in", async () => {
    for (const path of ["/login", "/login/confirm"]) {
      const response = await shownTo(path);
      const html = await response.text();
      expect(html, path).toMatch(CLAUDE_BUTTON);
      expect(policyOf(response), path).toContain("form-action 'self' https://auth.claude.com;");
    }
    expect(await (await shownTo("/login")).text()).toContain('<form method="post" action="/login/claude" class="peers">');
    expect(await (await shownTo("/login/confirm")).text()).toContain('name="provider" value="claude"');
  });

  it("draws it to every browser while the flag is true for everyone, and to none for a value that is not true", async () => {
    flags.rules["claude-login"] = () => true;
    for (const path of ["/login", "/login/confirm"]) expect(await (await call(path)).text(), path).toMatch(CLAUDE_BUTTON);
    for (const value of ["0", "true", "yes", "", null, 1]) {
      flags.rules["claude-login"] = () => value;
      expect(await (await call("/login")).text(), String(value)).not.toContain("claude-button");
    }
  });

  it("asks the flag for `preview` alone, on the pages that draw a button, and sends no tenant, address, subject or IP", async () => {
    const headers = { "CF-Connecting-IP": "203.0.113.9" };
    await worker.fetch(new Request(`${ORIGIN}/login`, { headers: { ...headers, Cookie: PREVIEW } }), env, ctx);
    await call("/login");
    await call("/login/confirm");
    await call("/login?claude=preview");
    // A page that draws the buttons again, the 405 a provider's start answers a GET with; a callback
    // with no flow and a method no route takes draw none.
    await call("/login/claude");
    await call("/login/claude/callback", { cookies: [PREVIEW] });
    await call("/login", { method: "PUT" });

    expect(flags.calls.map((each) => each.context)).toEqual([{ preview: true }, { preview: false }, { preview: false }, { preview: true }, { preview: false }]);
    for (const each of flags.calls) {
      expect(each).toMatchObject({ key: "claude-login", fallback: false });
      expect(JSON.stringify(each)).not.toMatch(/example\.com|203\.0\.113|@/);
    }
  });

  it("ignores a rule on tenant ids: a sign-in page has no session, so it is judged by `preview` alone", async () => {
    flags.rules["claude-login"] = (context) => context.tenantId === "alpha";

    for (const path of ["/login", "/login?claude=preview", "/login/confirm"]) {
      expect(await (await call(path, { cookies: [PREVIEW] })).text(), path).not.toContain("claude-button");
    }
    expect(flags.calls.every((each) => !("tenantId" in each.context))).toBe(true);
  });

  it("calls the flag once per page, and on no request that draws no button", async () => {
    await call("/login");
    expect(flags.calls).toHaveLength(1);
    flags.calls.length = 0;

    const session = await signedIn("ana@example.com");
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    await call("/logout", { cookies: [session] });
    await call("/logout", { method: "POST", form: {}, cookies: [session] });
    await call("/login/confirm", { method: "POST", form: { token: "x".repeat(43) } });
    await call("/login/claude", { method: "POST", form: {} });
    await call("/login/claude/stopped");
    await call("/login/google", { method: "POST", form: {} });
    await call("/help");
    await call("/");
    await fromSettings("/api/account/mcp", session, { method: "GET" });

    expect(flags.calls).toEqual([]);
  });

  it("fails closed: no binding, no flag, a throw, a rejection or a value that is not true draws no button and breaks no page", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const failing = [
      () => delete env.FLAGS,
      () => {
        flags.rules = {};
      },
      () => {
        flags.failure = new Error("flagship says alpha ana@example.com");
      },
      () => {
        flags.getBooleanValue = () => Promise.reject(new TypeError("rejected"));
      },
    ];
    for (const [index, fail] of failing.entries()) {
      fail();
      for (const path of ["/login", "/login/confirm", "/login?claude=preview"]) {
        const response = await call(path, { cookies: [PREVIEW] });
        expect(response.status, `${index} ${path}`).toBe(200);
        expect(await response.text(), `${index} ${path}`).not.toContain("claude-button");
      }
      // Google, where it is set, and the mailed link are untouched.
      expect((await call("/login", { method: "POST", form: { email: "ana@example.com" } })).status).toBe(200);
    }
    expect(errors.mock.calls.flat().join(" ")).not.toMatch(/ana@example\.com|alpha|flagship says/);
  });

  describe("/login?claude=preview", () => {
    it("draws the button in that response and sets the cookie that draws it in later ones: Secure, HttpOnly, SameSite=Lax, 30 days", async () => {
      const response = await call("/login?claude=preview");

      expect(await response.text()).toMatch(CLAUDE_BUTTON);
      expect(cookieNamed(response, CLAUDE_PREVIEW_COOKIE)).toBe(`${CLAUDE_PREVIEW_COOKIE}=1; Max-Age=${CLAUDE_PREVIEW_TTL_MS / 1000}; Path=/; Secure; HttpOnly; SameSite=Lax`);
      expect(CLAUDE_PREVIEW_TTL_MS).toBe(30 * 24 * 60 * 60 * 1000);
      expect(cookieNamed(response, CLAUDE_PREVIEW_COOKIE)).not.toMatch(/Domain=/i);
      expect(await (await call("/login", { cookies: [valueOf(cookieNamed(response, CLAUDE_PREVIEW_COOKIE))] })).text()).toMatch(CLAUDE_BUTTON);
    });

    it("sets the cookie whenever the client is configured, even while the flag is true for everyone, and judges the same response with preview true", async () => {
      flags.rules["claude-login"] = () => false;
      const response = await call("/login?claude=preview");
      expect(cookieNamed(response, CLAUDE_PREVIEW_COOKIE)).toBeDefined();
      expect(flags.calls.map((each) => each.context)).toEqual([{ preview: true }]);
      expect(await response.text()).not.toContain("claude-button");

      flags.rules["claude-login"] = () => true;
      const open = await call("/login?claude=preview");
      expect(cookieNamed(open, CLAUDE_PREVIEW_COOKIE)).toBeDefined();
      expect(await open.text()).toMatch(CLAUDE_BUTTON);
    });

    it("sets no cookie, draws no button and asks no flag with no Claude client", async () => {
      delete env.CYRIS_HOSTED_CLAUDE_CLIENT_ID;
      const unset = await call("/login?claude=preview", { cookies: [PREVIEW] });
      expect(cookieNamed(unset, CLAUDE_PREVIEW_COOKIE)).toBeUndefined();
      expect(await unset.text()).not.toContain("claude-button");
      expect(flags.calls).toEqual([]);
    });

    it("is read only as the one value preview, on /login alone, and by GET", async () => {
      for (const path of ["/login?claude=1", "/login?claude=Preview", "/login/confirm?claude=preview", "/logout?claude=preview"]) {
        const response = await call(path);
        expect(cookieNamed(response, CLAUDE_PREVIEW_COOKIE), path).toBeUndefined();
        expect(await response.text(), path).not.toContain("claude-button");
      }
      const posted = await call("/login?claude=preview", { method: "POST", form: { email: "ana@example.com" } });
      expect(cookieNamed(posted, CLAUDE_PREVIEW_COOKIE)).toBeUndefined();
    });
  });

  // Claude's buttons page: its HTML, its CSS and its logo, the Dark variant (the light one under the light palettes), one of its phrases, and
  // only its size changed.
  it("draws the button as the buttons page gives it, Dark, with one of its phrases, and loads nothing from another origin", async () => {
    const allowed = ["Sign in with Claude", "Sign up with Claude", "Continue with Claude", "Log in with Claude", "Link your Claude account", "Link your Claude identity"];
    expect(allowed).toContain(EN["sign_in.claude"]);
    expect(allowed).toContain(EN["account.claude_link"]);
    const css = BUILT.files["/static/claude-button.css"].body;
    for (const rule of [
      "--claude-button-fill: #141413;",
      "--claude-button-fill-hover: #262624;",
      "--claude-button-text: #FAF9F5;",
      "--claude-button-border: #73726C;",
      "min-height: calc(40em / 14);",
      "border-radius: calc(8em / 14);",
      "gap: calc(10em / 14);",
      "fill: #D97757;",
    ]) {
      expect(css).toContain(rule);
    }
    for (const path of ["/login", "/login/confirm"]) {
      const response = await shownTo(path);
      const html = await response.text();
      expect(html, path).toContain(".claude-button-dark {");
      expect(html, path).toContain(".claude-button:focus-visible {");
      // The light palettes put the light button's values back on the dark-marked button.
      const light = "--claude-button-fill: #FFFFFF; --claude-button-fill-hover: #F5F4ED; --claude-button-text: #141413; --claude-button-border: #87867F; }";
      expect(html, path).toContain(`:root[data-theme="light-1"] .claude-button-dark, :root[data-theme="light-2"] .claude-button-dark { ${light}`);
      expect(html, path).toContain(`@media (prefers-color-scheme: light) { :root:not([data-theme]) .claude-button-dark { ${light} }`);
      expect(html, path).toContain(".claude-button-dark { --claude-button-fill: #141413; --claude-button-fill-hover: #262624; --claude-button-text: #FAF9F5; --claude-button-border: #73726C; }");
      expect(html, path).not.toMatch(/(?:src|href)=["']https?:/);
      expect(html, path).not.toMatch(/url\(/);
      expect(policyOf(response), path).not.toMatch(/font-src|img-src/);
      expect(policyOf(response).replace("form-action 'self' https://auth.claude.com;", ""), path).not.toMatch(/claude|anthropic/i);
    }
  });

  it("does not let the page's own button rule restyle the Claude button", async () => {
    const html = await (await shownTo("/login")).text();

    // The generic rule skips it, at zero specificity, so every other rule of the page ranks as it did,
    // and only a page that draws the button has that rule.
    expect(html).toContain("button:where(:not(.claude-button)){height:46px;");
    expect(html).not.toContain("button{height:46px;");
    expect(await (await call("/login")).text()).toContain("button{height:46px;");
    expect(html).not.toMatch(/\.claude-button\s*\{[^}]*(?:border-radius:var|--r-tag|glow)/);
  });

  // The link's page shows its buttons only once its script has written the link's address above them
  // (ADR-0116): every one of them, the providers' too, is in the form it draws hidden.
  it("draws every button of the link's page, Google's and Claude's too, inside its hidden form", async () => {
    env.CYRIS_HOSTED_GOOGLE_CLIENT_ID = "google-client";
    env.CYRIS_HOSTED_GOOGLE_CLIENT_SECRET = "google-secret";
    const html = await (await shownTo("/login/confirm")).text();
    const body = html.slice(html.indexOf("<body>"));
    const opened = body.indexOf('<form id="confirm" method="post" action="/login/confirm" class="peers" hidden>');
    const closed = body.indexOf("</form>", opened);

    expect(opened).toBeGreaterThan(-1);
    expect(body.match(/<form\b/g)).toHaveLength(1);
    expect(body.slice(0, opened)).not.toContain("<button");
    expect(body.slice(closed)).not.toContain("<button");
    const inside = body.slice(opened, closed);
    expect(inside.indexOf('id="address"')).toBeLessThan(inside.indexOf("<button"));
    expect(inside.match(/<button\b/g)).toHaveLength(3);
    for (const drawn of ['class="peer"', 'value="google"', 'value="claude"']) expect(inside, drawn).toContain(drawn);
  });

  it("stacks the buttons, Google's then Claude's, each the card's width and 12px apart, with this site's as their peer", async () => {
    env.CYRIS_HOSTED_GOOGLE_CLIENT_ID = "google-client";
    env.CYRIS_HOSTED_GOOGLE_CLIENT_SECRET = "google-secret";
    const login = await shownTo("/login");
    const html = await login.text();
    const body = html.slice(html.indexOf("<body>"));

    expect(body.indexOf('class="peer"')).toBeLessThan(body.indexOf('class="google-button"'));
    expect(body.indexOf('class="google-button"')).toBeLessThan(body.indexOf("claude-button-dark"));
    expect(html).toContain('<form method="post" action="/login/google" class="peers">');
    expect(html).toContain(".peers .claude-button{display:flex;width:100%}");
    expect(html).toContain(".peers .peer+.claude-button,.peers .google-button+.claude-button{margin-top:12px}");
    expect(html).toContain("form+form.peers{margin-top:12px}");
    expect(policyOf(login)).toContain("form-action 'self' https://accounts.google.com https://auth.claude.com;");
    const confirm = await (await shownTo("/login/confirm")).text();
    expect(confirm.indexOf('class="google-button"', confirm.indexOf("<body>"))).toBeLessThan(confirm.indexOf('value="claude"'));
    expect(confirm).toContain(EN["sign_in.agree"]);
    expect(confirm).toContain(EN["sign_in.claude_bind"]);
  });

  it("gives this site's button the peer styling when only Claude is drawn, and names only Claude's origin", async () => {
    const login = await shownTo("/login");
    const html = await login.text();

    expect(html).toMatch(new RegExp(`<button type="submit" class="peer"><svg class="peer-mark"[^>]*>.*?</svg>${EN["sign_in.send"]}</button>`));
    expect(html).toMatch(/button\.peer\{[^}]*width:100%;height:40px;background:#131314/);
    expect(html).not.toContain('class="google-button"');
    expect(html).not.toContain("Google Sans");
    expect(policyOf(login)).toContain("form-action 'self' https://auth.claude.com;");
    const confirm = await (await shownTo("/login/confirm")).text();
    expect(confirm).toMatch(new RegExp(`<button type="submit" class="peer"><svg class="peer-mark"[^>]*>.*?</svg>${EN["sign_in.confirm_peer"]}</button>`));
  });

  it("is exactly the page it was when Claude is configured but hidden and Google is not", async () => {
    const hidden = [];
    for (const path of ["/login", "/login/confirm", "/logout"]) {
      const response = await call(path);
      hidden.push([path, await response.text(), policyOf(response)]);
    }
    delete env.CYRIS_HOSTED_CLAUDE_CLIENT_ID;
    delete env.CYRIS_HOSTED_CLAUDE_CLIENT_SECRET;

    for (const [path, html, policy] of hidden) {
      const plain = await call(path);
      expect(html, path).toBe(await plain.text());
      expect(policy, path).toBe(policyOf(plain));
      expect(policy, path).toContain("form-action 'self';");
    }
  });

  it("leaves Google's pages as they are when Claude is configured but hidden, and none carries Claude's rules", async () => {
    env.CYRIS_HOSTED_GOOGLE_CLIENT_ID = "google-client";
    env.CYRIS_HOSTED_GOOGLE_CLIENT_SECRET = "google-secret";
    const withClaude = [];
    for (const path of ["/login", "/login/confirm"]) {
      const response = await call(path);
      withClaude.push([path, await response.text(), policyOf(response)]);
    }
    delete env.CYRIS_HOSTED_CLAUDE_CLIENT_ID;

    for (const [path, html, policy] of withClaude) {
      const plain = await call(path);
      expect(html, path).toBe(await plain.text());
      expect(policy, path).toBe(policyOf(plain));
      expect(policy, path).toContain("form-action 'self' https://accounts.google.com;");
    }
  });

  it("lets every other sign-in page post only to this site, with Claude shown", async () => {
    const refused = await viaClaude(await fromLogin(), { sub: "claude-sub-stranger" });
    for (const response of [await call("/logout", { cookies: [PREVIEW] }), refused]) {
      expect(policyOf(response)).toContain("form-action 'self';");
      expect(await response.clone().text()).not.toContain("claude-button");
    }
  });
});

describe("the sign-in pages without Claude", () => {
  for (const unset of ["CYRIS_HOSTED_CLAUDE_CLIENT_ID", "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET"]) {
    it(`show no Claude button and answer 404 on the four Claude paths while ${unset} is unset`, async () => {
      delete env[unset];
      flags.rules["claude-login"] = () => true;

      for (const path of ["/login", "/login/confirm"]) expect(await (await call(path, { cookies: [PREVIEW] })).text(), path).not.toContain("claude");
      expect(flags.calls).toEqual([]);
      for (const [path, method] of [["/login/claude", "POST"], ["/login/claude/callback", "GET"], ["/login/claude/link", "POST"], ["/login/claude/stopped", "GET"]]) {
        expect((await call(path, { method, ...(method === "POST" ? { form: {} } : {}) })).status, path).toBe(404);
      }
    });
  }
});

describe("handleLogin's Claude, with its deps", () => {
  const deps = (extra = {}) => ({
    redeem: async () => null,
    identitySignIn: async (identity) => (identity.provider === "claude" && identity.subject === "claude-sub-ana" ? { tenant: "alpha", expires_at: "later" } : null),
    claude: { id: CLIENT_ID, secret: CLIENT_SECRET, redirectUri: CALLBACK, fetch: (...args) => claude.fetch(...args), flag: async () => false },
    ...extra,
  });
  const post = (path, form) =>
    new Request(`${ORIGIN}${path}`, { method: "POST", headers: { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(form).toString() });

  it("signs a bound account in from a client the Worker named for it, returning to the consent page only while the Worker has OAuth", async () => {
    for (const [authorize, location] of [
      [true, "/authorize"],
      [false, "/"],
    ]) {
      const started = await handleLogin(post("/login/claude", { next: "/authorize" }), deps({ authorize }));
      const { code, state, iss } = claude.signIn(started.headers.get("Location"), { sub: "claude-sub-ana" });
      const back = await handleLogin(
        new Request(`${CALLBACK}?${new URLSearchParams({ code, state, iss })}`, { headers: { Cookie: valueOf(cookieNamed(started, FLOW_COOKIE)) } }),
        deps({ authorize }),
        { now: AT },
      );
      expect(back.headers.get("Location"), String(authorize)).toBe(location);
    }
  });

  it("answers null, the fixed 404, on every Claude path with no client", async () => {
    for (const path of ["/login/claude", "/login/claude/callback", "/login/claude/link", "/login/claude/stopped"]) {
      expect(await handleLogin(new Request(`${ORIGIN}${path}`), deps({ claude: null })), path).toBeNull();
    }
  });
});
