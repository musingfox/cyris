import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import worker from "../src/hosted.js";
import { handleLogin } from "../src/hosted_login.js";
import { sharedPagePolicy } from "../src/hosted_shared_settings.js";
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import { FORM_TOKEN_HEADER, SESSION_COOKIE, formToken, newToken, tokenHash } from "../src/hosted_session.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { OPERATOR_WEBHOOK, mailAlertThrottle } from "../src/hosted_alerts.js";
import WORDING from "../src/hosted_alerts.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import { namespace, registryNamespace } from "./sql_storage.js";

// A hosted reader's sign-in with Google, bound to their address through a mailed link (ADR-0103):
// hosted.js over the real registry and tenant databases, Google itself faked at the one fetch the
// Worker makes, its token endpoint. No test reaches the network: any other URL throws.

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const CLIENT_ID = "client-1.apps.googleusercontent.example";
const CLIENT_SECRET = "google-client-SECRET";
const CALLBACK = `${ORIGIN}/login/google/callback`;
const FLOW_COOKIE = "__Host-google_sign_in";
const LINK_COOKIE = "__Host-google_link";
const AT = new Date("2026-12-17T06:00:00Z");
const SECONDS = Math.floor(AT.getTime() / 1000);

let bound;
let ctx;
let google;

// Google's side: the sign-in a reader makes at its consent page, as the code it sends back, and
// its token endpoint, which answers that code once, for this client, its secret, its redirect URI
// and the verifier whose challenge the authorization carried, with an ID token of `claims`.
function fakeGoogle() {
  const codes = new Map();
  let issued = 0;
  const google = {
    exchanges: [],
    // The reader at Google's page the Worker sent them to, signing in as `claims`.
    signIn(location, claims = {}) {
      const asked = new URL(location);
      const code = `code-${(issued += 1)}`;
      codes.set(code, { challenge: asked.searchParams.get("code_challenge"), claims: { iss: "https://accounts.google.com", aud: CLIENT_ID, exp: SECONDS + 3600, ...claims } });
      return { code, state: asked.searchParams.get("state") };
    },
    async fetch(input, init = {}) {
      const url = String(input instanceof Request ? input.url : input);
      if (url !== "https://oauth2.googleapis.com/token") throw new Error(`no network in a test: ${url}`);
      const form = new URLSearchParams(init.body);
      google.exchanges.push(Object.fromEntries(form));
      const held = codes.get(form.get("code"));
      codes.delete(form.get("code"));
      const challenge = held && b64url(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(form.get("code_verifier") ?? ""))));
      const good =
        held &&
        challenge === held.challenge &&
        form.get("client_id") === CLIENT_ID &&
        form.get("client_secret") === CLIENT_SECRET &&
        form.get("redirect_uri") === CALLBACK &&
        form.get("grant_type") === "authorization_code";
      if (!good) return Response.json({ error: "invalid_grant" }, { status: 400 });
      const part = (value) => b64url(new TextEncoder().encode(JSON.stringify(value)));
      return Response.json({ access_token: "at", id_token: `${part({ alg: "RS256" })}.${part(held.claims)}.sig`, token_type: "Bearer" });
    },
  };
  return google;
}

const b64url = (bytes) => btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  google = fakeGoogle();
  vi.stubGlobal("fetch", (...args) => google.fetch(...args));
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL: { sent: [], async send(message) { this.sent.push(message); } } };
  Object.assign(env, bound, {
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
    CYRIS_HOSTED_GOOGLE_CLIENT_ID: CLIENT_ID,
    CYRIS_HOSTED_GOOGLE_CLIENT_SECRET: CLIENT_SECRET,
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

// The reader at Google: from the response that sent them there, signed in as `claims`, back at the
// callback with Google's answer and the flow's cookie. `answer` replaces Google's query.
async function viaGoogle(started, claims, { answer } = {}) {
  expect(started.status).toBe(303);
  const { code, state } = google.signIn(started.headers.get("Location"), claims);
  const query = new URLSearchParams(answer ?? { code, state });
  return call(`/login/google/callback?${query}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] });
}

const sessionOf = async (response) => {
  const cookie = cookieNamed(response, SESSION_COOKIE);
  return cookie ? tenantRegistry(env).session(await tokenHash(valueOf(cookie).split("=")[1])) : null;
};

// The binding a confirm page's form names, which is its sealed cookie's id.
const pendingOf = (shown) => JSON.parse(atob(valueOf(cookieNamed(shown, LINK_COOKIE)).split("=")[1].split(".")[0].replaceAll("-", "+").replaceAll("_", "/")));

// The reader's answer on the confirm page Google's return from a link's page shows.
const answerLink = (shown, decision = "link") =>
  call("/login/google/link", { method: "POST", form: { binding: pendingOf(shown).id, decision }, cookies: [valueOf(cookieNamed(shown, LINK_COOKIE))] });

// A link's page through Google, then the confirm page, linked.
async function linkViaGoogle(started, claims) {
  const shown = await viaGoogle(started, claims);
  expect(shown.status).toBe(200);
  return answerLink(shown);
}

const fromLink = (token, next) => call("/login/confirm", { method: "POST", form: { token, provider: "google", ...(next ? { next } : {}) } });
const fromLogin = (next) => call("/login/google", { method: "POST", form: next ? { next } : {} });

describe("binding a Google account through a mailed link", () => {
  it("makes the tenant of an invitation's address, binds the account, and sets the tenant up", async () => {
    const token = await link("dee@example.com", { invitation: true });

    const back = await linkViaGoogle(await fromLink(token), { sub: "sub-dee", email: "someone-else@gmail.example" });

    expect(back.status).toBe(303);
    expect(back.headers.get("Location")).toBe("/");
    const session = await sessionOf(back);
    expect(session).toMatchObject({ email: "dee@example.com", status: "active" });
    const made = session.tenant_id;
    expect(made).toMatch(/^[a-z2-7]{12}$/);
    expect(registryRows("identities")).toEqual([{ provider: "google", subject: "sub-dee", email: "dee@example.com", created_at: "2026-12-17T06:00:00+00:00" }]);
    // setUpTenant ran: the tenant's database is provisioned and the registry holds its schedule.
    expect(Object.keys(bound.TENANT_DB.getByName(made).tables())).toEqual(expect.arrayContaining(["settings", "sources"]));
    expect((await tenantRegistry(env).tenant(made)).digest_times).not.toBeNull();
    expect(await linkUsed(token)).toBe(true);
  });

  it("binds an existing member's account from an ordinary link, and signs it in from /login from then on", async () => {
    const token = await link("ana@example.com");
    const first = await linkViaGoogle(await fromLink(token), { sub: "sub-ana" });
    expect(await sessionOf(first)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });

    const again = await viaGoogle(await fromLogin(), { sub: "sub-ana" });

    expect(again.status).toBe(303);
    expect(again.headers.get("Location")).toBe("/");
    expect(await sessionOf(again)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
    expect(registryRows("sessions")).toHaveLength(2);
    expect(registryRows("identities")).toHaveLength(1);
    // No sign-in mail: the one mail is the notice that the account was linked, at the first binding.
    expect(bound.MAIL.sent.map((mail) => mail.subject)).toEqual([EN["sign_in.google_mail_subject"]]);
  });

  it("sets the member's last sign-in date at the link's sign-in and at each sign-in from /login", async () => {
    const lastSignIn = () => registryRows("members").find((row) => row.email === "ana@example.com").last_sign_in_on;
    expect(lastSignIn()).toBeNull();
    await linkViaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-ana" });
    expect(lastSignIn()).toBe("2026-12-17");

    bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec("UPDATE members SET last_sign_in_on = '2026-01-01'");
    await viaGoogle(await fromLogin(), { sub: "sub-ana" });

    expect(lastSignIn()).toBe("2026-12-17");
  });

  it("returns to the page that sent the reader to sign in, and to the consent page only while the Worker has OAuth", async () => {
    const token = await link("ana@example.com");
    expect((await linkViaGoogle(await fromLink(token, "/settings"), { sub: "sub-ana" })).headers.get("Location")).toBe("/settings");
    expect((await viaGoogle(await fromLogin("/settings"), { sub: "sub-ana" })).headers.get("Location")).toBe("/settings");
    expect((await viaGoogle(await fromLogin("https://evil.example/"), { sub: "sub-ana" })).headers.get("Location")).toBe("/");
    expect((await viaGoogle(await fromLogin("/authorize"), { sub: "sub-ana" })).headers.get("Location")).toBe("/");
  });

  it("tells a reader whose account is bound to another address so, and leaves the link unspent for Sign in", async () => {
    await linkViaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-shared" });
    const bea = await link("bea@example.com");

    const refused = await viaGoogle(await fromLink(bea), { sub: "sub-shared" });

    expect(refused.status).toBe(409);
    const html = await refused.text();
    expect(html).toContain(EN["sign_in.google_bound_elsewhere"]);
    expect(html).not.toContain(EN["sign_in.failed"]);
    expect(html).not.toContain("ana@example.com");
    expect(cookieNamed(refused, SESSION_COOKIE)).toBeUndefined();
    expect(await linkUsed(bea)).toBe(false);
    const plain = await call("/login/confirm", { method: "POST", form: { token: bea } });
    expect(plain.status).toBe(303);
    expect(await sessionOf(plain)).toMatchObject({ tenant_id: "bravo", email: "bea@example.com" });
    expect(registryRows("identities").map((row) => row.email)).toEqual(["ana@example.com"]);
  });

  it("refuses a link that was spent or expired while the reader was at Google", async () => {
    const token = await link("ana@example.com");
    const started = await fromLink(token);
    await call("/login/confirm", { method: "POST", form: { token } });

    const back = await viaGoogle(started, { sub: "sub-ana" });

    expect(back.status).toBe(400);
    expect(await back.text()).toContain(EN["sign_in.ask_again"]);
    expect(registryRows("identities")).toEqual([]);
  });

  it("sends no reader to Google for a link that is spent, expired or unknown", async () => {
    const spent = await link("ana@example.com");
    await call("/login/confirm", { method: "POST", form: { token: spent } });
    const expired = await link("bea@example.com");
    vi.setSystemTime(new Date(AT.getTime() + 16 * 60 * 1000));

    for (const token of [spent, expired, newToken()]) {
      const started = await fromLink(token);
      expect(started.status).toBe(400);
      expect(await started.text()).toContain(EN["sign_in.failed"]);
      expect(cookieNamed(started, FLOW_COOKIE)).toBeUndefined();
    }
  });

  it("starts no flow for a link's page posted with a token of the wrong shape", async () => {
    const started = await call("/login/confirm", { method: "POST", form: { token: "not-a-token", provider: "google" } });

    expect(started.status).toBe(400);
    expect(cookieNamed(started, FLOW_COOKIE)).toBeUndefined();
  });
});

describe("the confirm step between Google and the link", () => {
  // The forwarded-link case: ana's link, opened by someone signed in at Google as another person.
  it("names the link's address and binds and spends nothing until the reader links", async () => {
    const token = await link("ana@example.com");

    const shown = await viaGoogle(await fromLink(token), { sub: "sub-clicker" });

    expect(shown.status).toBe(200);
    const html = await shown.text();
    expect(html).toContain("This sign-in link is for ana@example.com.");
    expect(html).toContain(`<form method="post" action="/login/google/link"><input type="hidden" name="binding" value="${pendingOf(shown).id}">`);
    expect(html).toContain(EN["sign_in.google_link_confirm"]);
    expect(html).toContain(`value="decline" class="secondary">${EN["sign_in.google_link_decline"].replace("'", "&#39;")}</button>`);
    expect(html).not.toContain(token);
    expect(shown.headers.get("Content-Security-Policy")).toContain("form-action 'self';");
    expect(cookieNamed(shown, FLOW_COOKIE)).toMatch(/Max-Age=0/);
    expect(cookieNamed(shown, LINK_COOKIE)).toMatch(new RegExp(`^${LINK_COOKIE}=[A-Za-z0-9_-]+\\.[0-9a-f]{64}; Max-Age=600; Path=/; Secure; HttpOnly; SameSite=Lax$`));
    expect(cookieNamed(shown, SESSION_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([]);
    expect(registryRows("sessions")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);

    const linked = await answerLink(shown);

    expect(linked.status).toBe(303);
    expect(await sessionOf(linked)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
    expect(registryRows("identities").map((row) => [row.subject, row.email])).toEqual([["sub-clicker", "ana@example.com"]]);
    expect(await linkUsed(token)).toBe(true);
    expect(cookieNamed(linked, LINK_COOKIE)).toMatch(/Max-Age=0/);
  });

  it("spends nothing and binds nothing when the reader declines, and the link still signs in", async () => {
    const token = await link("ana@example.com");
    const shown = await viaGoogle(await fromLink(token), { sub: "sub-clicker" });

    const declined = await answerLink(shown, "decline");

    expect(declined.status).toBe(200);
    expect(await declined.text()).toContain(EN["sign_in.google_declined"]);
    expect(cookieNamed(declined, LINK_COOKIE)).toMatch(/Max-Age=0/);
    expect(cookieNamed(declined, SESSION_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([]);
    expect(registryRows("sessions")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);
    expect((await viaGoogle(await fromLogin(), { sub: "sub-clicker" })).status).toBe(403);
    expect(await sessionOf(await call("/login/confirm", { method: "POST", form: { token } }))).toMatchObject({ tenant_id: "alpha" });
  });

  it("clears a declined binding, so the browser that declined it can no longer link it", async () => {
    const token = await link("ana@example.com");
    const shown = await viaGoogle(await fromLink(token), { sub: "sub-clicker" });
    const binding = pendingOf(shown).id;

    const declined = await answerLink(shown, "decline");
    expect(cookieNamed(declined, LINK_COOKIE)).toBe(`${LINK_COOKIE}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax`);

    // The browser, having dropped the cookie, answers Link from the same page, by Back or a second press.
    const later = await call("/login/google/link", { method: "POST", form: { binding, decision: "link" } });

    expect(later.status).toBe(400);
    expect(cookieNamed(later, SESSION_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);
  });

  it("leaves a later page's binding alone when a page it replaced is declined", async () => {
    const tab1 = await viaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-x" });
    const tab2 = await viaGoogle(await fromLink(await link("bea@example.com")), { sub: "sub-x" });

    const declined = await call("/login/google/link", {
      method: "POST",
      form: { binding: pendingOf(tab1).id, decision: "decline" },
      cookies: [valueOf(cookieNamed(tab2, LINK_COOKIE))],
    });

    expect(declined.status).toBe(200);
    expect(cookieNamed(declined, LINK_COOKIE)).toBeUndefined();
    expect(await sessionOf(await answerLink(tab2))).toMatchObject({ tenant_id: "bravo" });
  });

  it("refuses a confirm posted again once it linked", async () => {
    const shown = await viaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-ana" });
    expect((await answerLink(shown)).status).toBe(303);

    const replayed = await answerLink(shown);

    expect(replayed.status).toBe(400);
    expect(await replayed.text()).toContain(EN["sign_in.failed"]);
    expect(cookieNamed(replayed, SESSION_COOKIE)).toBeUndefined();
    expect(registryRows("sessions")).toHaveLength(1);
  });

  it("refuses a confirm with no cookie, a forged one, one sealed under another secret and one past its ten minutes", async () => {
    const token = await link("ana@example.com");
    const shown = await viaGoogle(await fromLink(token), { sub: "sub-ana" });
    const [payload, seal] = valueOf(cookieNamed(shown, LINK_COOKIE)).split("=")[1].split(".");
    const pending = JSON.parse(atob(payload.replaceAll("-", "+").replaceAll("_", "/")));
    const encode = (value) => b64url(new TextEncoder().encode(JSON.stringify(value)));
    const sealed = async (value, secret) => {
      const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
      const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`google link\u0000${value}`));
      return `${value}.${[...new Uint8Array(mac)].map((byte) => byte.toString(16).padStart(2, "0")).join("")}`;
    };
    const confirm = (cookies) => call("/login/google/link", { method: "POST", form: { binding: pending.id, decision: "link" }, cookies });

    for (const cookies of [
      [],
      [`${LINK_COOKIE}=${encode({ ...pending, subject: "sub-attacker" })}.${seal}`],
      [`${LINK_COOKIE}=${await sealed(encode({ ...pending, subject: "sub-attacker" }), "another-secret")}`],
      [`${LINK_COOKIE}=${payload}.${"0".repeat(64)}`],
      [`${LINK_COOKIE}=${payload}`],
      // Sealed with the Worker's own secret, yet not what the callback writes: not JSON, and a link's
      // hash where its token goes.
      [`${LINK_COOKIE}=${await sealed("bm90LWpzb24", CLIENT_SECRET)}`],
      [`${LINK_COOKIE}=${await sealed(encode({ ...pending, token: await tokenHash(token) }), CLIENT_SECRET)}`],
    ]) {
      const refused = await confirm(cookies);
      expect(refused.status, cookies[0]).toBe(400);
      expect(cookieNamed(refused, SESSION_COOKIE)).toBeUndefined();
    }
    vi.setSystemTime(new Date(pending.expires));
    expect((await answerLink(shown)).status).toBe(400);
    expect(registryRows("identities")).toEqual([]);
    expect(registryRows("sessions")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);
  });

  // Two links' confirm pages in one browser, which holds one confirm cookie: the second's.
  it("binds the account to the address the page the reader answered named, or to none", async () => {
    const ana = await link("ana@example.com");
    const bea = await link("bea@example.com");
    const tab1 = await viaGoogle(await fromLink(ana), { sub: "sub-x" });
    const html1 = await tab1.text();
    expect(html1).toContain("ana@example.com");
    const tab2 = await viaGoogle(await fromLink(bea), { sub: "sub-x" });
    const fields = Object.fromEntries([...html1.matchAll(/<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"/g)].map((m) => [m[1], m[2]]));

    const answered = await call("/login/google/link", { method: "POST", form: { ...fields, decision: "link" }, cookies: [valueOf(cookieNamed(tab2, LINK_COOKIE))] });

    expect(answered.status).toBe(409);
    expect(await answered.text()).toContain(EN["sign_in.google_link_replaced"]);
    expect(cookieNamed(answered, SESSION_COOKIE)).toBeUndefined();
    expect(cookieNamed(answered, LINK_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([]);
    expect(await linkUsed(ana)).toBe(false);
    expect(await linkUsed(bea)).toBe(false);
    // The later page, whose cookie the browser still holds, links its own address.
    expect(await sessionOf(await answerLink(tab2))).toMatchObject({ tenant_id: "bravo", email: "bea@example.com" });
    expect(registryRows("identities").map((row) => row.email)).toEqual(["bea@example.com"]);
  });

  it("links nothing for an answer that names no binding, or one of another shape", async () => {
    const token = await link("ana@example.com");
    const shown = await viaGoogle(await fromLink(token), { sub: "sub-ana" });
    const cookies = [valueOf(cookieNamed(shown, LINK_COOKIE))];

    for (const form of [{ decision: "link" }, { decision: "link", binding: "" }, { decision: "link", binding: newToken() }]) {
      expect((await call("/login/google/link", { method: "POST", form, cookies })).status).toBe(409);
    }
    expect(registryRows("identities")).toEqual([]);
    expect(await linkUsed(token)).toBe(false);
  });

  it("asks nothing of an account bound to the link's address already: the link signs it in", async () => {
    await linkViaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-ana" });
    vi.setSystemTime(new Date(AT.getTime() + 2 * 60 * 1000));

    const back = await viaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-ana" });

    expect(back.status).toBe(303);
    expect(cookieNamed(back, LINK_COOKIE)).toBeUndefined();
    expect(await sessionOf(back)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
  });

  it("refuses a link spent between the confirm page and the answer", async () => {
    const token = await link("ana@example.com");
    const shown = await viaGoogle(await fromLink(token), { sub: "sub-ana" });
    await call("/login/confirm", { method: "POST", form: { token } });

    const refused = await answerLink(shown);

    expect(refused.status).toBe(400);
    expect(registryRows("identities")).toEqual([]);
  });

  it("answers anything but a POST with 405, and 404 with no Google client", async () => {
    expect((await call("/login/google/link")).status).toBe(405);
    delete env.CYRIS_HOSTED_GOOGLE_CLIENT_SECRET;
    expect((await call("/login/google/link", { method: "POST", form: { decision: "link" } })).status).toBe(404);
  });
});

describe("signing in with Google alone", () => {
  it("gives an account no link bound a 403 that says how to bind it, and no tenant and no session", async () => {
    const tenants = (await tenantRegistry(env).tenants()).map((row) => row.id);

    const back = await viaGoogle(await fromLogin(), { sub: "sub-stranger", email: "dee@example.com" });

    expect(back.status).toBe(403);
    const html = await back.text();
    expect(html).toContain(EN["sign_in.google_unbound"]);
    expect(html).toContain('action="/login"');
    expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
    expect(registryRows("sessions")).toEqual([]);
    expect((await tenantRegistry(env).tenants()).map((row) => row.id)).toEqual(tenants);
    expect(registryRows("identities")).toEqual([]);
  });

  it("sets up the reader's tenant as a link's sign-in does, so a setup that failed is tried again", async () => {
    // dee's tenant, made and bound by the registry alone: no setup has run for it.
    const registry = bound.REGISTRY.getByName(REGISTRY_NAME);
    registry.issueSignIn("dee@example.com", "h-dee", { now: AT, invitation: true });
    const { tenant } = registry.redeemSignIn("h-dee", "s-dee", { now: AT, newId: () => "k7q2mxw4ab3c", identity: { provider: "google", subject: "sub-dee" } });
    expect(registry.tenant(tenant).digest_times).toBeNull();
    expect(bound.TENANT_DB.objects.has(tenant)).toBe(false);

    const back = await viaGoogle(await fromLogin(), { sub: "sub-dee" });

    expect(back.status).toBe(303);
    expect(await sessionOf(back)).toMatchObject({ tenant_id: tenant, email: "dee@example.com" });
    expect(Object.keys(bound.TENANT_DB.getByName(tenant).tables())).toEqual(expect.arrayContaining(["settings", "sources"]));
    expect(registry.tenant(tenant).digest_times).not.toBeNull();
  });

  it("signs nobody in once the account's address is revoked: its identities went with it", async () => {
    await linkViaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-ana" });

    await tenantRegistry(env).revoke("alpha", "ana@example.com");

    expect(registryRows("identities")).toEqual([]);
    expect((await viaGoogle(await fromLogin(), { sub: "sub-ana" })).status).toBe(403);
  });
});

describe("what the callback refuses", () => {
  // ana's account is bound, so every refusal below is the callback's own, not the registry's.
  beforeEach(async () => {
    await linkViaGoogle(await fromLink(await link("ana@example.com")), { sub: "sub-ana" });
    google.exchanges.length = 0;
  });

  const refusedWith = async (back) => {
    expect(back.status).toBe(400);
    expect(await back.text()).toContain(EN["sign_in.failed"]);
    expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
    expect(cookieNamed(back, FLOW_COOKIE)).toMatch(/Max-Age=0/);
  };

  it("refuses a state that is not the flow cookie's, and asks Google nothing", async () => {
    const started = await fromLogin();
    const { code } = google.signIn(started.headers.get("Location"), { sub: "sub-ana" });

    await refusedWith(await call(`/login/google/callback?code=${code}&state=${newToken()}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] }));
    await refusedWith(await call(`/login/google/callback?code=${code}&state=${new URL(started.headers.get("Location")).searchParams.get("state")}`));
    expect(google.exchanges).toEqual([]);
  });

  it("refuses a flow cookie that is not one the start made", async () => {
    const started = await fromLogin();
    const state = new URL(started.headers.get("Location")).searchParams.get("state");
    const forged = (flow) => `${FLOW_COOKIE}=${b64url(new TextEncoder().encode(JSON.stringify(flow)))}`;

    await refusedWith(await call(`/login/google/callback?code=c&state=${state}`, { cookies: [`${FLOW_COOKIE}=not-base64-json`] }));
    await refusedWith(await call(`/login/google/callback?code=c&state=${state}`, { cookies: [forged({ state, verifier: "short", next: "/" })] }));
    await refusedWith(await call(`/login/google/callback?code=c&state=${state}`, { cookies: [forged({ state, verifier: newToken(), next: "/", token: "ab".repeat(32) })] }));
    expect(google.exchanges).toEqual([]);
  });

  it("refuses an ID token for another client", async () => {
    await refusedWith(await viaGoogle(await fromLogin(), { sub: "sub-ana", aud: "another-client.apps.googleusercontent.example" }));
  });

  it("refuses an ID token from another issuer", async () => {
    await refusedWith(await viaGoogle(await fromLogin(), { sub: "sub-ana", iss: "https://accounts.evil.example" }));
  });

  it("takes either of Google's two issuer spellings", async () => {
    expect((await viaGoogle(await fromLogin(), { sub: "sub-ana", iss: "accounts.google.com" })).status).toBe(303);
  });

  it("refuses an expired ID token", async () => {
    await refusedWith(await viaGoogle(await fromLogin(), { sub: "sub-ana", exp: SECONDS - 1 }));
  });

  it("refuses a code Google's token endpoint refuses, and a token endpoint that cannot be reached", async () => {
    const started = await fromLogin();
    google.signIn(started.headers.get("Location"), { sub: "sub-ana" });
    await refusedWith(await call(`/login/google/callback?code=forged&state=${new URL(started.headers.get("Location")).searchParams.get("state")}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] }));

    vi.stubGlobal("fetch", async () => {
      throw new TypeError("network down");
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    await refusedWith(await viaGoogle(await fromLogin(), { sub: "sub-ana" }));
  });

  it("gives up on a token endpoint that does not answer, within ten seconds", async () => {
    const started = await fromLogin();
    google.signIn(started.headers.get("Location"), { sub: "sub-ana" });
    const state = new URL(started.headers.get("Location")).searchParams.get("state");
    const seen = [];
    vi.stubGlobal("fetch", (url, init) => {
      seen.push(init);
      return new Promise((_, reject) => {
        if (init?.signal?.aborted) reject(init.signal.reason);
        init?.signal?.addEventListener("abort", () => reject(init.signal.reason));
      });
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    const limits = [];
    const timeout = vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
      limits.push(ms);
      return AbortSignal.abort(new DOMException("timed out", "TimeoutError"));
    });
    try {
      await refusedWith(await call(`/login/google/callback?code=c&state=${state}`, { cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] }));
    } finally {
      timeout.mockRestore();
    }

    expect(seen).toHaveLength(1);
    expect(seen[0].signal).toBeInstanceOf(AbortSignal);
    expect(limits).toEqual([10000]);
  });

  it("exchanges the code with the client's secret in the body, the verifier and the same redirect URI", async () => {
    await viaGoogle(await fromLogin(), { sub: "sub-ana" });

    expect(google.exchanges).toEqual([
      { code: "code-2", client_id: CLIENT_ID, client_secret: CLIENT_SECRET, redirect_uri: CALLBACK, grant_type: "authorization_code", code_verifier: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/) },
    ]);
  });

  it("answers HEAD with 405, exchanging no code and opening no session", async () => {
    const started = await fromLogin();
    const { code, state } = google.signIn(started.headers.get("Location"), { sub: "sub-ana" });

    const head = await call(`/login/google/callback?code=${code}&state=${state}`, { method: "HEAD", cookies: [valueOf(cookieNamed(started, FLOW_COOKIE))] });

    expect(head.status).toBe(405);
    expect(cookieNamed(head, SESSION_COOKIE)).toBeUndefined();
    expect(google.exchanges).toEqual([]);
  });

  it("shows the sign-in page again to a reader who declined at Google, and clears the flow", async () => {
    const started = await fromLogin();
    const state = new URL(started.headers.get("Location")).searchParams.get("state");

    const back = await viaGoogle(started, {}, { answer: { error: "access_denied", state } });

    expect(back.status).toBe(200);
    expect(await back.text()).toContain(EN["sign_in.intro"]);
    expect(cookieNamed(back, FLOW_COOKIE)).toMatch(/Max-Age=0/);
    expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
    expect(google.exchanges).toEqual([]);
  });
});

describe("the flow's start", () => {
  it("sends the reader to Google with the client, the callback, a state and an S256 challenge", async () => {
    const started = await fromLogin();

    expect(started.status).toBe(303);
    const location = new URL(started.headers.get("Location"));
    expect(`${location.origin}${location.pathname}`).toBe("https://accounts.google.com/o/oauth2/v2/auth");
    expect(Object.fromEntries(location.searchParams)).toEqual({
      client_id: CLIENT_ID,
      redirect_uri: CALLBACK,
      response_type: "code",
      scope: "openid email",
      state: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/),
      code_challenge: expect.stringMatching(/^[A-Za-z0-9_-]{43}$/),
      code_challenge_method: "S256",
      prompt: "select_account",
    });
  });

  it("keeps the flow in a __Host- cookie for ten minutes, HttpOnly, Secure, SameSite=Lax, Path=/ and host-only", async () => {
    const cookie = cookieNamed(await fromLogin(), FLOW_COOKIE);

    expect(cookie).toMatch(new RegExp(`^${FLOW_COOKIE}=[A-Za-z0-9_-]+; Max-Age=600; `));
    for (const attribute of ["Path=/", "Secure", "HttpOnly", "SameSite=Lax"]) expect(cookie).toContain(`; ${attribute}`);
    expect(cookie).not.toMatch(/Domain=/i);
  });

  it("carries a link's raw token in the cookie, never its hash, and puts it in no URL", async () => {
    const token = await link("ana@example.com");
    const started = await fromLink(token);
    const value = valueOf(cookieNamed(started, FLOW_COOKIE)).split("=")[1];
    const flow = JSON.parse(atob(value.replaceAll("-", "+").replaceAll("_", "/")));

    expect(flow.token).toBe(token);
    expect(JSON.stringify(flow)).not.toContain(await tokenHash(token));
    expect(started.headers.get("Location")).not.toContain(token);
    expect(await linkUsed(token)).toBe(false);
  });

  it("refuses a start posted from another site", async () => {
    const response = await worker.fetch(
      new Request(`${ORIGIN}/login/google`, { method: "POST", headers: { Origin: "https://evil.example", "Content-Type": "application/x-www-form-urlencoded" }, body: "" }),
      env,
      ctx,
    );

    expect(response.status).toBe(403);
    expect(cookieNamed(response, FLOW_COOKIE)).toBeUndefined();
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
// `origin`, with that session's form token, as settings.js `post` makes it.
async function fromSettings(path, session, { method = "POST", origin = ORIGIN, form = true } = {}) {
  const headers = new Headers({ "Content-Type": "application/json" });
  if (session) headers.set("Cookie", session);
  if (method !== "GET") headers.set("Origin", origin);
  if (session && form) headers.set(FORM_TOKEN_HEADER, await formToken(session.split("=")[1]));
  const response = await worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers, body: method === "GET" ? undefined : "{}" }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

const linkFromSettings = (session) => fromSettings("/api/account/google/link", session);
const unlinkFromSettings = (session) => fromSettings("/api/account/google/unlink", session);
const googleRow = async (session) => (await fromSettings("/api/account/google", session, { method: "GET" })).json();

// The reader at Google from the settings page: its script went to the address the link route
// answered; back at the callback with Google's answer, the flow's cookie and `session`, the session
// cookie the browser holds then, or none.
async function settingsViaGoogle(started, claims, session) {
  expect(started.status).toBe(200);
  const { url } = await started.json();
  const { code, state } = google.signIn(url, claims);
  const cookies = [valueOf(cookieNamed(started, FLOW_COOKIE)), ...(session ? [session] : [])];
  return call(`/login/google/callback?${new URLSearchParams({ code, state })}`, { cookies });
}

describe("linking and unlinking Google from the settings page", () => {
  it("binds the account to the session's address with no confirm page, and returns to the settings page", async () => {
    const session = await signedIn("ana@example.com");
    expect(await googleRow(session)).toEqual({ ok: true, linked: false });

    const started = await linkFromSettings(session);
    const flow = cookieNamed(started, FLOW_COOKIE);
    expect(flow).toMatch(/; Max-Age=600; Path=\/; Secure; HttpOnly; SameSite=Lax$/);
    const back = await settingsViaGoogle(started, { sub: "sub-ana", email: "ana.elsewhere@gmail.example" }, session);

    expect(back.status).toBe(303);
    expect(back.headers.get("Location")).toBe("/settings#google-linked");
    expect(cookieNamed(back, FLOW_COOKIE)).toMatch(/^__Host-google_sign_in=; Max-Age=0;/);
    expect(cookieNamed(back, SESSION_COOKIE)).toBeUndefined();
    expect(cookieNamed(back, LINK_COOKIE)).toBeUndefined();
    expect(registryRows("identities")).toEqual([{ provider: "google", subject: "sub-ana", email: "ana@example.com", created_at: "2026-12-17T06:00:00+00:00" }]);
    expect(await googleRow(session)).toEqual({ ok: true, linked: true });
    // From then on Continue with Google at /login signs the reader in.
    expect(await sessionOf(await viaGoogle(await fromLogin(), { sub: "sub-ana" }))).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
  });

  it("answers the address at Google as JSON, for the page's script, and keeps the settings page's policy closed to forms", async () => {
    const session = await signedIn("ana@example.com");
    const started = await linkFromSettings(session);
    const { ok, url } = await started.clone().json();
    const asked = new URL(url);

    expect(ok).toBe(true);
    expect(started.headers.get("Content-Type")).toBe("application/json");
    expect(asked.origin + asked.pathname).toBe("https://accounts.google.com/o/oauth2/v2/auth");
    expect(asked.searchParams.get("redirect_uri")).toBe(CALLBACK);
    for (const page of Object.values(BUILT.pages)) {
      const policy = sharedPagePolicy(ORIGIN, page);
      expect(policy).toContain("form-action 'none'");
      expect(policy).not.toContain("accounts.google.com");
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
      const back = await settingsViaGoogle(await linkFromSettings(ana), { sub: "sub-ana" }, session);
      expect(back.headers.get("Location"), label).toBe("/settings#google-failed");
      expect(cookieNamed(back, SESSION_COOKIE), label).toBeUndefined();
    }
    expect(registryRows("identities")).toEqual([]);
  });

  it("binds nothing for an account linked to another address, and says so in its own words", async () => {
    const bea = await signedIn("bea@example.com");
    await settingsViaGoogle(await linkFromSettings(bea), { sub: "sub-shared" }, bea);
    const ana = await signedIn("ana@example.com");

    const back = await settingsViaGoogle(await linkFromSettings(ana), { sub: "sub-shared" }, ana);

    expect(back.headers.get("Location")).toBe("/settings#google-elsewhere");
    expect(registryRows("identities")).toEqual([expect.objectContaining({ subject: "sub-shared", email: "bea@example.com" })]);
    expect(await googleRow(ana)).toEqual({ ok: true, linked: false });
    expect(EN["account.google_bound_elsewhere"]).toBe(
      "This Google account is already linked to a different cyris address. Unlink it there first, or choose another Google account.",
    );
    expect(EN["account.google_bound_elsewhere"]).not.toBe(EN["sign_in.google_bound_elsewhere"]);
  });

  it("unlinks every Google account of the session's address, after which Continue with Google at /login is refused", async () => {
    const ana = await signedIn("ana@example.com");
    for (const sub of ["sub-ana", "sub-ana-2"]) await settingsViaGoogle(await linkFromSettings(ana), { sub }, ana);
    const bea = await signedIn("bea@example.com");
    await settingsViaGoogle(await linkFromSettings(bea), { sub: "sub-bea" }, bea);
    expect(registryRows("identities")).toHaveLength(3);

    const unlinked = await unlinkFromSettings(ana);

    expect(unlinked.status).toBe(200);
    expect(await unlinked.json()).toEqual({ ok: true, linked: false, note: EN["account.google_unlinked"] });
    expect(registryRows("identities")).toEqual([expect.objectContaining({ subject: "sub-bea", email: "bea@example.com" })]);
    expect(await googleRow(ana)).toEqual({ ok: true, linked: false });
    const refused = await viaGoogle(await fromLogin(), { sub: "sub-ana" });
    expect(refused.status).toBe(403);
    expect(cookieNamed(refused, SESSION_COOKIE)).toBeUndefined();
    // Unlinking is no sign-out: the session that asked is still live.
    expect(await tenantRegistry(env).session(await tokenHash(ana.split("=")[1]))).toMatchObject({ email: "ana@example.com" });
  });

  it("refuses a link or an unlink posted from another site, without the page's form token, or with no session", async () => {
    const ana = await signedIn("ana@example.com");
    await settingsViaGoogle(await linkFromSettings(ana), { sub: "sub-ana" }, ana);

    for (const path of ["/api/account/google/link", "/api/account/google/unlink"]) {
      const crossSite = await fromSettings(path, ana, { origin: "https://evil.example" });
      expect(crossSite.status, path).toBe(403);
      expect((await crossSite.json()).reason, path).toBe("cross_origin");
      const noForm = await fromSettings(path, ana, { form: false });
      expect(noForm.status, path).toBe(403);
      expect((await noForm.json()).reason, path).toBe("form_token");
      const signedOut = await fromSettings(path, null);
      expect(signedOut.status, path).toBe(401);
      for (const response of [crossSite, noForm, signedOut]) expect(cookieNamed(response, FLOW_COOKIE), path).toBeUndefined();
    }
    expect(registryRows("identities")).toHaveLength(1);
  });

  for (const unset of ["CYRIS_HOSTED_GOOGLE_CLIENT_ID", "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET"]) {
    it(`answers 404 on the three settings routes while ${unset} is unset, so the page shows no Google row`, async () => {
      const ana = await signedIn("ana@example.com");
      delete env[unset];

      expect((await fromSettings("/api/account/google", ana, { method: "GET" })).status).toBe(404);
      for (const response of [await linkFromSettings(ana), await unlinkFromSettings(ana)]) {
        expect(response.status).toBe(404);
        expect(cookieNamed(response, FLOW_COOKIE)).toBeUndefined();
      }
      // The row is in each built page, hidden; settings.js shows it only once the route answers.
      for (const page of Object.values(BUILT.pages)) expect(page.html).toContain('<div class="field" id="google-field" hidden>');
    });
  }
});

// Each new binding is mailed to the address it was bound to (ADR-0103), after the answer.
describe("the mail that tells an address a Google account was linked to it", () => {
  const SETTINGS = `${ORIGIN}/settings#account`;
  const linkedMails = () => bound.MAIL.sent.filter((mail) => mail.subject === EN["sign_in.google_mail_subject"]);

  it("is sent once to the address a link's confirm step bound, with when, the settings page and the support address", async () => {
    const token = await link("ana@example.com");
    bound.MAIL.sent.length = 0;

    const back = await linkViaGoogle(await fromLink(token), { sub: "sub-ana", email: "ana.elsewhere@gmail.example" });

    expect(back.status).toBe(303);
    expect(bound.MAIL.sent).toHaveLength(1);
    const [mail] = bound.MAIL.sent;
    expect(mail).toMatchObject({ to: "ana@example.com", from: "cyris@mail.example", replyTo: LEGAL.contacts.support, subject: EN["sign_in.google_mail_subject"] });
    expect(mail.text).toContain("at 2026-12-17 06:00 UTC");
    expect(mail.text).toContain(`If this was not you, unlink it on your settings page, ${SETTINGS}, and write to ${LEGAL.contacts.support}.`);
    expect(mail.html).toContain(`href="${SETTINGS}"`);
    expect(mail.html).toContain(`href="mailto:${LEGAL.contacts.support}"`);
    // Nothing of Google's answer is in it: not its address, not the account's subject.
    expect(`${mail.text}${mail.html}`).not.toMatch(/gmail\.example|sub-ana/);
  });

  it("is sent once to the session's address for a binding from the settings page", async () => {
    const session = await signedIn("ana@example.com");
    bound.MAIL.sent.length = 0;

    const back = await settingsViaGoogle(await linkFromSettings(session), { sub: "sub-ana" }, session);

    expect(back.headers.get("Location")).toBe("/settings#google-linked");
    expect(bound.MAIL.sent.map((mail) => [mail.to, mail.subject])).toEqual([["ana@example.com", EN["sign_in.google_mail_subject"]]]);
    expect(bound.MAIL.sent[0].text).toContain(SETTINGS);
  });

  it("is sent for an invitation's binding, to the address the tenant was made for", async () => {
    const token = await link("dee@example.com", { invitation: true });
    bound.MAIL.sent.length = 0;

    await linkViaGoogle(await fromLink(token), { sub: "sub-dee" });

    expect(linkedMails().map((mail) => mail.to)).toEqual(["dee@example.com"]);
  });

  it("is not sent for an account the address held already, nor for a sign-in, nor for an account bound elsewhere", async () => {
    const session = await signedIn("ana@example.com");
    await settingsViaGoogle(await linkFromSettings(session), { sub: "sub-ana" }, session);
    expect(linkedMails()).toHaveLength(1);
    bound.MAIL.sent.length = 0;

    // Bound again from the settings page, through a link's page, and used at /login.
    expect((await settingsViaGoogle(await linkFromSettings(session), { sub: "sub-ana" }, session)).headers.get("Location")).toBe("/settings#google-linked");
    const again = await viaGoogle(await fromLink(await link("ana@example.com", { invitation: true })), { sub: "sub-ana" });
    expect(await sessionOf(again)).toMatchObject({ email: "ana@example.com" });
    await viaGoogle(await fromLogin(), { sub: "sub-ana" });
    // Refused as bound to ana, from bea's settings page and bea's link.
    const bea = await signedIn("bea@example.com");
    bound.MAIL.sent.length = 0;
    await settingsViaGoogle(await linkFromSettings(bea), { sub: "sub-ana" }, bea);
    await viaGoogle(await fromLink(await link("bea@example.com", { invitation: true })), { sub: "sub-ana" });

    expect(bound.MAIL.sent).toEqual([]);
    expect(registryRows("identities")).toHaveLength(1);
  });

  describe("that cannot be sent", () => {
    const WEBHOOK = "https://discord.com/api/webhooks/1/operator-token";
    let posts;

    beforeEach(() => {
      posts = [];
      mailAlertThrottle.reset();
      env[OPERATOR_WEBHOOK] = WEBHOOK;
      vi.stubGlobal("fetch", async (url, init) => {
        if (String(url) !== WEBHOOK) return google.fetch(url, init);
        posts.push(JSON.parse(init.body).content);
        return new Response(null, { status: 204 });
      });
      vi.spyOn(console, "error").mockImplementation(() => {});
      vi.spyOn(console, "log").mockImplementation(() => {});
    });

    afterEach(() => vi.restoreAllMocks());

    const refuseMail = () => {
      env.MAIL = {
        async send(message) {
          throw Object.assign(new Error(`refused ${message.to}`), { code: "E_RECIPIENT_NOT_ALLOWED" });
        },
      };
    };

    it("still signs the reader in and binds the account, and tells the operator without the address", async () => {
      const token = await link("ana@example.com");
      refuseMail();

      const back = await linkViaGoogle(await fromLink(token), { sub: "sub-ana" });

      expect(back.status).toBe(303);
      expect(back.headers.get("Location")).toBe("/");
      expect(await sessionOf(back)).toMatchObject({ tenant_id: "alpha", email: "ana@example.com" });
      expect(registryRows("identities")).toHaveLength(1);
      expect(posts).toHaveLength(1);
      expect(posts[0]).toContain(`[alpha] ${WORDING.mail_failed}`);
      expect(posts[0]).toContain(WORDING.mail_kinds.google_linked);
      expect(posts[0]).not.toMatch(/ana@example\.com|sub-ana|E_RECIPIENT/);
    });

    it("still links from the settings page and returns there as linked", async () => {
      const session = await signedIn("ana@example.com");
      refuseMail();

      const back = await settingsViaGoogle(await linkFromSettings(session), { sub: "sub-ana" }, session);

      expect(back.headers.get("Location")).toBe("/settings#google-linked");
      expect(registryRows("identities")).toHaveLength(1);
      expect(posts).toHaveLength(1);
      expect(posts[0]).toContain(WORDING.mail_kinds.google_linked);
    });

    it("still signs the reader in on a Worker with no mail binding, and says the config is missing", async () => {
      const token = await link("ana@example.com");
      delete env.MAIL;

      const back = await linkViaGoogle(await fromLink(token), { sub: "sub-ana" });

      expect(await sessionOf(back)).toMatchObject({ email: "ana@example.com" });
      expect(posts).toHaveLength(1);
      expect(posts[0]).toContain(WORDING.mail_causes.unset);
    });
  });
});

describe("the sign-in pages with Google", () => {
  it("show Continue with Google under /login's form and beside the link's Sign in, and let those forms reach Google", async () => {
    for (const path of ["/login", "/login/confirm"]) {
      const response = await call(path);
      const html = await response.text();
      expect(html, path).toContain(EN["sign_in.google"]);
      expect(response.headers.get("Content-Security-Policy"), path).toContain("form-action 'self' https://accounts.google.com;");
    }
    expect(await (await call("/login")).text()).toContain('<form method="post" action="/login/google" class="peers">');
    expect(await (await call("/login/confirm")).text()).toContain('name="provider" value="google"');
  });

  // Google's branding guidelines (https://developers.google.com/identity/branding-guidelines): one of
  // three phrases, the standard G, Google Sans. The G and the font are this site's own files, so the
  // page asks no other origin for them and its policy gains no Google host but the form's.
  it("draw each Google button as Google's, with its allowed phrase, and load nothing from another origin", async () => {
    const allowed = ["Sign in with Google", "Sign up with Google", "Continue with Google"];
    expect(allowed).toContain(EN["sign_in.google"]);
    const css = BUILT.files["/static/google-button.css"].body;
    expect(css).toContain("url(/static/google-g.png)");
    expect(css).toContain("url(/static/fonts/GoogleSans-Medium-Latin.woff2)");
    for (const [path, button] of [
      ["/login", `<button type="submit" class="google-button">${EN["sign_in.google"]}</button>`],
      ["/login/confirm", `<button type="submit" name="provider" value="google" class="google-button">${EN["sign_in.google"]}</button>`],
    ]) {
      const response = await call(path);
      const html = await response.text();
      const policy = response.headers.get("Content-Security-Policy");
      expect(html, path).toContain(button);
      expect(html, path).toContain("@font-face { font-family: 'Google Sans';");
      expect(html, path).toContain(".google-button::before {");
      expect(html, path).not.toMatch(/(?:src|href)=["']https?:/);
      expect(html, path).not.toMatch(/url\((?!\/static\/)/);
      expect(policy, path).toContain("font-src 'self';");
      expect(policy, path).toContain("img-src 'self';");
      expect(policy.replace("form-action 'self' https://accounts.google.com;", ""), path).not.toMatch(/google|gstatic/i);
    }
    for (const [path, type] of [["/static/google-g.png", "image/png"], ["/static/google-g-light.png", "image/png"], ["/static/fonts/GoogleSans-Medium-Latin.woff2", "font/woff2"]]) {
      const served = await call(path);
      expect(served.status, path).toBe(200);
      expect(served.headers.get("Content-Type"), path).toBe(type);
      expect((await served.arrayBuffer()).byteLength, path).toBeGreaterThan(1000);
    }
  });

  it("draw this site's sign-in button as the Google button's peer", async () => {
    for (const [path, key] of [["/login", "sign_in.send"], ["/login/confirm", "sign_in.confirm_peer"]]) {
      const html = await (await call(path)).text();
      expect(html, path).toMatch(new RegExp(`<button type="submit" class="peer"><svg class="peer-mark"[^>]*>.*?</svg>${EN[key]}</button>`));
      expect(html, path).toMatch(/button\.peer\{[^}]*width:100%;height:40px;background:#131314/);
      expect(html, path).toMatch(/button\.peer\{display:flex;align-items:center;justify-content:center;gap:10px;[^}]*border-radius:8px/);
    }
  });

  // The guidelines' Light style (fill #FFFFFF, a 1px #747775 stroke, #1F1F1F text) under the light
  // palettes, as paletteRules selects them; the dark ones keep the Dark style the rules above hold.
  it("draw the Google button and its peer in the guidelines' Light style under the light palettes", async () => {
    const light = "{background:#ffffff;color:#1f1f1f;border-color:#747775}";
    for (const path of ["/login", "/login/confirm"]) {
      const html = await (await call(path)).text();
      expect(html, path).toContain(`:root[data-theme="light-1"] button.peer,:root[data-theme="light-2"] button.peer${light}`);
      expect(html, path).toContain(`@media (prefers-color-scheme: light){:root:not([data-theme]) button.peer${light}}`);
      expect(html, path).toContain(':root[data-theme="light-1"] .google-button, :root[data-theme="light-2"] .google-button { background: #ffffff; color: #1f1f1f; border-color: #747775; }');
      expect(html, path).toContain("@media (prefers-color-scheme: light) { :root:not([data-theme]) .google-button { background: #ffffff; color: #1f1f1f; border-color: #747775; }");
      expect(html, path).toContain(':root[data-theme="light-1"] .google-button::before, :root[data-theme="light-2"] .google-button::before { background-image: url(/static/google-g-light.png); }');
      expect(html, path).toContain(":root:not([data-theme]) .google-button::before { background-image: url(/static/google-g-light.png); }");
      // The Light values are in those four rules alone, so the dark palettes keep the Dark style.
      expect(html.split("background: #ffffff").length - 1, path).toBe(2);
      expect(html.split("background:#ffffff").length - 1, path).toBe(2);
    }
  });

  it("carry the Google button's face and G on the pages with the button alone", async () => {
    const response = await call("/logout");
    const policy = response.headers.get("Content-Security-Policy");
    expect(policy).not.toContain("font-src");
    expect(policy).not.toContain("img-src");
    expect(await response.text()).not.toContain("Google Sans");
  });

  it("let every other sign-in page post only to this site", async () => {
    const refused = await viaGoogle(await fromLogin(), { sub: "sub-stranger" });
    for (const response of [await call("/logout"), refused]) {
      expect(response.headers.get("Content-Security-Policy")).toContain("form-action 'self';");
    }
  });
});

describe("the sign-in pages without Google", () => {
  for (const unset of ["CYRIS_HOSTED_GOOGLE_CLIENT_ID", "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET"]) {
    it(`show no Google button and answer 404 on both Google paths while ${unset} is unset`, async () => {
      delete env[unset];

      for (const path of ["/login", "/login/confirm"]) {
        const response = await call(path);
        expect(await response.text(), path).not.toContain(EN["sign_in.google"]);
        expect(response.headers.get("Content-Security-Policy"), path).toContain("form-action 'self';");
      }
      expect((await fromLogin()).status).toBe(404);
      expect((await call("/login/google/callback?code=c&state=s")).status).toBe(404);
      // A link's page posted with provider=google spends the link as Sign in does.
      const token = await link("ana@example.com");
      const signedIn = await fromLink(token);
      expect(signedIn.headers.get("Location")).toBe("/");
      expect(await sessionOf(signedIn)).toMatchObject({ tenant_id: "alpha" });
      expect(registryRows("identities")).toEqual([]);
    });
  }
});

describe("handleLogin's Google, with its deps", () => {
  // The routes alone, with the registry's two calls and Google's token endpoint handed in as deps.
  const deps = (authorize) => ({
    authorize,
    redeem: async () => null,
    identitySignIn: async (identity) => (identity.subject === "sub-ana" ? { tenant: "alpha", expires_at: "later" } : null),
    google: { id: CLIENT_ID, secret: CLIENT_SECRET, redirectUri: CALLBACK, fetch: (...args) => google.fetch(...args) },
  });
  const post = (path, form) =>
    new Request(`${ORIGIN}${path}`, { method: "POST", headers: { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(form).toString() });

  it("returns to the consent page while the Worker has OAuth, and to / while it has none", async () => {
    for (const [authorize, location] of [
      [true, "/authorize"],
      [false, "/"],
    ]) {
      const started = await handleLogin(post("/login/google", { next: "/authorize" }), deps(authorize));
      const { code, state } = google.signIn(started.headers.get("Location"), { sub: "sub-ana" });
      const back = await handleLogin(
        new Request(`${CALLBACK}?code=${code}&state=${state}`, { headers: { Cookie: valueOf(cookieNamed(started, FLOW_COOKIE)) } }),
        deps(authorize),
      );
      expect(back.headers.get("Location"), String(authorize)).toBe(location);
    }
  });

  it("answers null, the fixed 404, on both Google paths with no client", async () => {
    const none = { ...deps(false), google: null };

    expect(await handleLogin(post("/login/google", {}), none)).toBeNull();
    expect(await handleLogin(new Request(`${CALLBACK}?code=c&state=s`), none)).toBeNull();
  });
});
