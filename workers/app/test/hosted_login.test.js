import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import { generateKeyPair, exportJWK, SignJWT } from "jose";
import { runInNewContext } from "node:vm";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import worker from "../src/hosted.js";
import { MAIL_ALERT_WINDOW_MS, OPERATOR_WEBHOOK, mailAlertThrottle } from "../src/hosted_alerts.js";
import WORDING from "../src/hosted_alerts.json" with { type: "json" };
import { createSignIn, returnTo, signInMail } from "../src/hosted_login.js";
import { signInMessage } from "../src/hosted_sign_in_mail.js";
import { SITE_POLICY, votePolicy } from "../src/hosted_pages.js";
import { seedSchedule, seedTenant, startSettings } from "../src/hosted_seed.js";
import { HOURS_A_RUN_MAY_START } from "../src/hosted.js";
import { MIGRATIONS } from "../src/tenant_migrations.js";
import {
  SESSION_COOKIE,
  SESSION_TTL_MS,
  SIGN_IN_ADDRESS_CAP,
  SIGN_IN_DAY_MS,
  SIGN_IN_GAP_MS,
  SIGN_IN_HOUR_MS,
  SIGN_IN_TENANT_DAILY_CAP,
  INVITE_TTL_MS,
  SIGN_IN_TTL_MS,
  isEmail,
  tokenHash,
} from "../src/hosted_session.js";
import { TEST_ACCOUNT_DOMAIN, TenantRegistry, tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// The interest map's switch (INTEREST_MAP_ENABLED in hosted_pages.js), which each interest map test
// sets for itself; every other test sees it as the module sets it.
const interestSwitch = vi.hoisted(() => ({ enabled: undefined }));
vi.mock("../src/hosted_pages.js", async (importOriginal) => {
  const real = await importOriginal();
  return {
    ...real,
    get INTEREST_MAP_ENABLED() {
      return interestSwitch.enabled ?? real.INTEREST_MAP_ENABLED;
    },
  };
});

// The schedule the seed writes a tenant the registry has none for: one hour, in UTC.
const SEEDED_SCHEDULE = { times: ["08:00"], timeZone: "UTC" };

// The hosted Worker's entry itself, hosted.js, over the real registry and tenant databases; only
// the Email Service binding, the Access certs and the runtime's waitUntil are stand-ins.
// The hosted Worker's reader host, and its operator host, which serves only the operator's routes.
const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
// Where a request for `path` goes: an operator's /hosted/ route to the operator host, any other to
// the reader host.
const originOf = (path) => `https://${path.startsWith("/hosted/") ? OPERATOR_DOMAIN : DOMAIN}`;
const SENDER = "cyris@mail.example";
const AUD = "AUD-LOGIN";
// The service token the operator signs in with: its Client ID, which Access signs in as `common_name`.
const OPERATOR = "operator-token.access";
const HTML = "text/html; charset=utf-8";
const AT = new Date("2026-11-20T06:00:00Z");

const page = (tenant, slug) =>
  `<!doctype html><html><head><meta name="cyris-issue" content="${slug}"><title>${tenant}</title></head>` +
  `<body>${tenant}'s ${slug}</body></html>`;

// A page served to a session carries its vote token in a <meta> (hosted_vote.test.js); the page
// itself is what a test compares.
// So does the reading record's id, <meta name="cyris-view"> (hosted_vote.test.js).
const withoutSessionMarks = (html) =>
  html.replace(/<meta name="cyris-(?:vote-token|view)" content="[^"]+">/g, "").replace(/ data-theme-saved="[^"]+"/, "");

const UPSERT =
  "INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, ?) " +
  "ON CONFLICT(path) DO UPDATE SET body = excluded.body, content_type = excluded.content_type";

// One issue of `tenant`, its digest page and its raw page, as the run's HostedPages stores them.
async function publish(db, tenant, slug, savedAt) {
  const [date, period] = [slug.slice(0, 10), slug.slice(11)];
  await db.query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES (?, ?, ?, ?, ?)", [
    date,
    period,
    "{}",
    1,
    savedAt,
  ]);
  await db.query(UPSERT, [`/${slug}-raw.html`, `<html><head></head><body>raw ${tenant}</body></html>`, HTML, savedAt]);
  await db.query(UPSERT, [`/${slug}.html`, page(tenant, slug), HTML, savedAt]);
}

let bound;
let privateKey;
let ctx;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  // A page served to a session carries its vote token, which workerd's HTMLRewriter puts in <head>.
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
  const keys = await generateKeyPair("RS256");
  privateKey = keys.privateKey;
  const jwk = { ...(await exportJWK(keys.publicKey)), kid: "k1", alg: "RS256", use: "sig" };
  vi.stubGlobal("fetch", async () => Response.json({ keys: [jwk] }));
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL };
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.team.example`,
    CYRIS_ACCESS_AUD: AUD,
    CYRIS_HOSTED_OPERATORS: OPERATOR,
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN,
    CYRIS_HOSTED_MAIL_FROM: SENDER,
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };

  // alpha and bravo each have an issue; charlie is registered with none. ana reads alpha, bea bravo.
  const registry = tenantRegistry(env);
  for (const tenant of ["alpha", "bravo", "charlie"]) await registry.register(tenant);
  for (const [tenant, slug, savedAt] of [
    ["alpha", "2026-11-19-evening", "2026-11-19T20:05:00+00:00"],
    ["alpha", "2026-11-20-morning", "2026-11-20T05:05:00+00:00"],
    ["bravo", "2026-11-20-morning", "2026-11-20T05:10:00+00:00"],
  ]) {
    const db = bound.TENANT_DB.getByName(tenant);
    if (!(await db.query("SELECT name FROM sqlite_master WHERE name = 'hosted_pages'", [])).rows.length) {
      await seedTenant({
        db,
        tenant,
        schemaSql: SCHEMA_SQL,
        hostedSchemaSql: HOSTED_SCHEMA_SQL,
        startingValues: STARTING_VALUES,
        seed: SEED,
        catalog: FEED_CATALOG,
        schedule: SEEDED_SCHEDULE,
      });
    }
    await publish(db, tenant, slug, savedAt);
  }
  await registry.invite("alpha", "ana@example.com");
  await registry.invite("bravo", "bea@example.com");
  bound.TENANT_DB.gets.length = 0;
});

afterEach(() => {
  interestSwitch.enabled = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

const accessJwt = () =>
  new SignJWT({ common_name: OPERATOR })
    .setProtectedHeader({ alg: "RS256", kid: "k1" })
    .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
    .setAudience(AUD)
    .setIssuedAt()
    .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
    .sign(privateKey);

// One request through hosted.js, and whatever it left to waitUntil. A browser's POST carries its
// Origin, so `form` sets it; `session` is a cookie, `operator` an Access JWT, and `text` a body
// sent as text/plain, which a page on any site may post without asking.
async function call(path, { method = "GET", session, operator = false, form, body, text, headers = {} } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  if (operator) sent.set("Cf-Access-Jwt-Assertion", await accessJwt());
  let payload;
  if (form) {
    sent.set("Content-Type", "application/x-www-form-urlencoded");
    sent.set("Origin", sent.get("Origin") ?? ORIGIN);
    payload = new URLSearchParams(form).toString();
  }
  if (body) {
    sent.set("Content-Type", "application/json");
    payload = JSON.stringify(body);
  }
  if (text !== undefined) {
    sent.set("Content-Type", "text/plain");
    payload = text;
  }
  const response = await worker.fetch(new Request(`${originOf(path)}${path}`, { method, headers: sent, body: payload }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

const linkToken = (mail) => /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(mail.text)?.[1];
const cookieOf = (response) => new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(response.headers.get("Set-Cookie") ?? "")?.[1];

// Asks for a link for `email`, opens it, and answers the session cookie and what it took.
async function signIn(email) {
  const asked = await call("/login", { method: "POST", form: { email } });
  const mail = bound.MAIL.sent.at(-1);
  const token = linkToken(mail);
  const confirmed = await call("/login/confirm", { method: "POST", form: { token } });
  return { asked, mail, token, confirmed, session: cookieOf(confirmed) };
}

// The confirm page's look-up of the link `token`, which names its address and spends nothing.
const lookUp = (token, headers = {}) => call("/login/confirm", { method: "POST", form: { token, lookup: "1" }, headers });
const addressLine = (address) => EN["sign_in.confirm_address"].replace("{$address}", address);

// The script a sign-in page carries in its body, after the head's theme script.
const confirmScriptOf = (html) => [...html.slice(html.indexOf("<body>")).matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
const sha256Base64 = async (text) =>
  btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))));

// Opens /login/confirm with `token` in its fragment and runs its script against stand-ins for the
// page's elements, each as hidden as its tag draws it. Its one request goes to the Worker as a
// same-origin fetch would, or to `answer` when given. Answers the elements as the script left them
// and as they were before its request was answered, the requests, and what it put in the history.
async function runConfirmScript(token, answer) {
  const html = await (await call("/login/confirm")).text();
  const elements = {};
  for (const [tag, id] of html.matchAll(/<[a-z]+\b[^>]*\bid="([^"]+)"[^>]*>/g)) {
    elements[id] = { hidden: /\shidden(?=[\s>])/.test(tag), value: "", textContent: "" };
  }
  const requests = [];
  const pending = [];
  const replaced = [];
  const fetch = (url, init) => {
    const form = Object.fromEntries(new URLSearchParams(init.body));
    requests.push({ url, method: init.method, form });
    const answered = answer ? answer() : call(url, { method: init.method, form });
    pending.push(answered.catch(() => {}));
    return answered;
  };
  runInNewContext(confirmScriptOf(html), {
    location: { hash: token ? `#${token}` : "", pathname: "/login/confirm" },
    history: { replaceState: (...args) => replaced.push(...args) },
    document: { getElementById: (id) => elements[id] ?? null },
    fetch,
    URLSearchParams,
  });
  const before = structuredClone(elements);
  await Promise.all(pending);
  for (let tick = 0; tick < 5; tick++) await new Promise((resolve) => setTimeout(resolve, 0));
  return { before, elements, requests, replaced };
}

const rows = (table) => bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();

describe("signing in to a hosted tenant", () => {
  it("mails a link to an address on the list and none to one off it, with the same answer", async () => {
    const listed = await call("/login", { method: "POST", form: { email: "Ana@Example.com" } });
    const unlisted = await call("/login", { method: "POST", form: { email: "stranger@example.com" } });

    expect([listed.status, unlisted.status]).toEqual([200, 200]);
    expect(await listed.text()).toBe(await unlisted.text());
    expect(bound.MAIL.sent).toHaveLength(1);
    const [mail] = bound.MAIL.sent;
    expect(mail).toMatchObject({ to: "ana@example.com", from: SENDER, replyTo: LEGAL.contacts.support, subject: "Your cyris sign-in link" });
    expect(mail.text).toContain(`https://${DOMAIN}/login/confirm#`);
    expect(mail.text).toContain(`https://${DOMAIN}/login`);
    expect(rows("invites").map((row) => row.email)).toEqual(["ana@example.com"]);
  });

  it("opens the tenant the registry lists the address for, whatever tenant the request names", async () => {
    await call("/login", { method: "POST", form: { email: "ana@example.com", tenant: "bravo" } });
    const token = linkToken(bound.MAIL.sent.at(-1));

    const confirmed = await call("/login/confirm", { method: "POST", form: { token, tenant: "bravo" } });

    expect(confirmed.headers.get("Location")).toBe("/");
    expect(rows("sessions").map((row) => [row.email, row.tenant_id])).toEqual([["ana@example.com", "alpha"]]);
    const latest = await call("/", { session: cookieOf(confirmed) });
    expect(withoutSessionMarks(await latest.text())).toBe(page("alpha", "2026-11-20-morning"));
  });

  it("opens the link into the reader's own latest digest, through a URL with no token", async () => {
    const { token, confirmed, session } = await signIn("ana@example.com");

    expect(confirmed.status).toBe(303);
    expect(confirmed.headers.get("Location")).toBe("/");
    expect(confirmed.headers.get("Location")).not.toContain(token);
    const latest = await call("/", { session });
    expect(latest.status).toBe(200);
    expect(withoutSessionMarks(await latest.text())).toBe(page("alpha", "2026-11-20-morning"));
    expect((await call("/20261119-2", { session })).status).toBe(200);
    expect((await call("/20261120-1-raw", { session })).status).toBe(200);
  });

  it("sets the session cookie HttpOnly, Secure, SameSite=Lax and host-only, with its expiry", async () => {
    const { confirmed } = await signIn("ana@example.com");
    const cookie = confirmed.headers.get("Set-Cookie");

    expect(cookie).toMatch(new RegExp(`^__Host-reader_session=[A-Za-z0-9_-]{43}; Max-Age=${SESSION_TTL_MS / 1000}; `));
    for (const attribute of ["Path=/", "Secure", "HttpOnly", "SameSite=Lax"]) expect(cookie).toContain(`; ${attribute}`);
    expect(cookie).not.toMatch(/Domain=/i);
  });

  it("keeps no token in the registry, and logs none", async () => {
    const lines = [];
    for (const level of ["log", "warn", "error"]) {
      vi.spyOn(console, level).mockImplementation((...args) => lines.push(args.map(String).join(" ")));
    }

    const { token, session } = await signIn("ana@example.com");
    await call("/", { session });
    await call("/logout", { method: "POST", session, form: {} });

    const [link] = rows("invites");
    expect(link.code).toBe(await tokenHash(token));
    const stored = JSON.stringify([rows("invites"), rows("sessions"), rows("members")]);
    expect(stored).not.toContain(token);
    expect(stored).not.toContain(session);
    expect(lines.join("\n")).not.toContain(token);
    expect(lines.join("\n")).not.toContain(session);
  });

  // Under the response's `Referrer-Policy: no-referrer` a browser posts a form with `Origin: null`
  // (Fetch, "append a request `Origin` header"), which crossSite refuses: the page must declare a
  // policy of its own that sends this origin to itself, and still nothing elsewhere.
  it("lets each of its forms post this Origin, and still sends no referrer to another site", async () => {
    const pages = [
      await call("/login"),
      await call("/login/confirm"),
      await call("/logout"),
    ];

    for (const served of pages) {
      const html = await served.text();
      expect(html).toContain("<form");
      expect(html).toContain('<meta name="referrer" content="same-origin">');
      expect(served.headers.get("Referrer-Policy")).toBe("no-referrer");
    }
  });

  it("asks for a press before it spends the link, and keeps the token out of every URL it serves", async () => {
    const opened = await call("/login/confirm");
    const html = await opened.text();

    expect(opened.status).toBe(200);
    // Every button is in the form, which is drawn hidden: the script shows it once it has the address.
    expect(html).toContain('<form id="confirm" method="post" action="/login/confirm" hidden><p id="address"></p>');
    expect(html.indexOf('id="address"')).toBeLessThan(html.indexOf("<button"));
    expect(html.slice(html.indexOf("<body>")).match(/<button/g)).toHaveLength(1);
    expect(html).toContain("history.replaceState(null, '', location.pathname)");
    expect(opened.headers.get("Referrer-Policy")).toBe("no-referrer");
    expect(opened.headers.get("Cache-Control")).toBe("no-store");
    // The one script is allowed by its hash; nothing else may run there, and it may reach this
    // origin alone, for the link's address.
    const policy = opened.headers.get("Content-Security-Policy");
    expect(policy).toContain(`'sha256-${await sha256Base64(confirmScriptOf(html))}'`);
    expect(policy.split("; ")).toContain("connect-src 'self'");
    expect(rows("sessions")).toEqual([]);
  });

  it("names the link's address to the page and spends nothing, so the link still signs in once", async () => {
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    const token = linkToken(bound.MAIL.sent.at(-1));

    const looked = await lookUp(token);

    expect(looked.status).toBe(200);
    expect(looked.headers.get("Content-Type")).toBe("application/json");
    expect(looked.headers.get("Cache-Control")).toBe("no-store");
    expect(looked.headers.get("Set-Cookie")).toBeNull();
    expect(await looked.json()).toEqual({ text: addressLine("ana@example.com") });
    expect(rows("sessions")).toEqual([]);
    expect(rows("invites").map((row) => row.used_at)).toEqual([null]);
    const confirmed = await call("/login/confirm", { method: "POST", form: { token } });
    expect(confirmed.status).toBe(303);
    expect(cookieOf(confirmed)).toBeTruthy();
    expect((await call("/login/confirm", { method: "POST", form: { token } })).status).toBe(400);
  });

  it("names no address for a link that is spent, past its time or not a link, and answers each the same", async () => {
    const { token: spent } = await signIn("ana@example.com");
    await call("/login", { method: "POST", form: { email: "bea@example.com" } });
    const late = linkToken(bound.MAIL.sent.at(-1));
    vi.setSystemTime(new Date(AT.getTime() + SIGN_IN_TTL_MS + 1000));

    const answers = [];
    for (const token of [spent, late, "not-a-link", ""]) {
      const looked = await lookUp(token);
      answers.push([looked.status, looked.headers.get("Set-Cookie"), await looked.text()]);
    }

    expect(new Set(answers.map(JSON.stringify)).size).toBe(1);
    const [[status, cookie, body]] = answers;
    expect([status, cookie]).toEqual([400, null]);
    expect(body).not.toContain("example.com");
    expect(rows("sessions")).toHaveLength(1);
  });

  it("refuses a look-up posted from another site", async () => {
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    const token = linkToken(bound.MAIL.sent.at(-1));

    for (const headers of [{ Origin: "https://evil.example" }, { Origin: "null" }, { "Sec-Fetch-Site": "cross-site" }]) {
      const looked = await lookUp(token, headers);
      expect(looked.status).toBe(403);
      expect(await looked.text()).not.toContain("ana@example.com");
    }
  });

  it("lets no other sign-in page connect anywhere", async () => {
    const pages = {
      "/login": await call("/login"),
      "/logout": await call("/logout"),
      "a failed link": await call("/login/confirm", { method: "POST", form: { token: "not-a-link" } }),
      "/login/confirm by PUT": await call("/login/confirm", { method: "PUT" }),
    };

    for (const [name, served] of Object.entries(pages)) {
      expect(served.headers.get("Content-Security-Policy"), name).not.toContain("connect-src");
    }
  });

  // The page's own script, run against the page's elements, with its one request answered by the Worker.
  describe("the confirm page's script", () => {
    it("shows the buttons only once it has written the link's address above them", async () => {
      await call("/login", { method: "POST", form: { email: "ana@example.com" } });
      const token = linkToken(bound.MAIL.sent.at(-1));

      const run = await runConfirmScript(token);

      expect(run.before.confirm.hidden).toBe(true);
      expect(run.requests).toEqual([{ url: "/login/confirm", method: "POST", form: { token, lookup: "1" } }]);
      expect(run.elements.address.textContent).toBe(addressLine("ana@example.com"));
      expect(run.elements.confirm.hidden).toBe(false);
      expect(run.elements.token.value).toBe(token);
      expect([run.elements.missing.hidden, run.elements.failed.hidden]).toEqual([true, true]);
      expect(run.replaced).toEqual([null, "", "/login/confirm"]);
      expect(rows("sessions")).toEqual([]);
    });

    it("says the link failed, and shows no button, for a spent link", async () => {
      const { token } = await signIn("ana@example.com");

      const run = await runConfirmScript(token);

      expect(run.elements.failed.hidden).toBe(false);
      expect([run.elements.confirm.hidden, run.elements.missing.hidden]).toEqual([true, true]);
      expect(run.elements.address.textContent).toBe("");
    });

    it("shows the failure words, and no button, when the look-up fails on the way or at the Worker", async () => {
      await call("/login", { method: "POST", form: { email: "ana@example.com" } });
      const token = linkToken(bound.MAIL.sent.at(-1));

      for (const answer of [() => Promise.reject(new TypeError("Failed to fetch")), async () => new Response("", { status: 503 })]) {
        const run = await runConfirmScript(token, answer);
        expect([run.elements.confirm.hidden, run.elements.failed.hidden, run.elements.missing.hidden]).toEqual([true, false, true]);
      }
    });

    it("asks nothing and says so for a page opened with no link", async () => {
      const run = await runConfirmScript("");

      expect(run.requests).toEqual([]);
      expect(run.elements.missing.hidden).toBe(false);
      expect(run.elements.confirm.hidden).toBe(true);
    });
  });

  it("refuses a link opened a second time", async () => {
    const { token } = await signIn("ana@example.com");

    const again = await call("/login/confirm", { method: "POST", form: { token } });

    expect(again.status).toBe(400);
    expect(again.headers.get("Set-Cookie")).toBeNull();
    expect(rows("sessions")).toHaveLength(1);
  });

  it("refuses a link past its 15 minutes", async () => {
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    const token = linkToken(bound.MAIL.sent.at(-1));
    vi.setSystemTime(new Date(AT.getTime() + SIGN_IN_TTL_MS + 1000));

    const late = await call("/login/confirm", { method: "POST", form: { token } });

    expect(late.status).toBe(400);
    expect(late.headers.get("Set-Cookie")).toBeNull();
    expect(rows("sessions")).toEqual([]);
  });

  it("sends a session past its 14 days to sign in again, and clears its cookie", async () => {
    const { session } = await signIn("ana@example.com");
    vi.setSystemTime(new Date(AT.getTime() + SESSION_TTL_MS + 1000));

    const expired = await call("/", { session });

    expect(expired.status).toBe(302);
    expect(expired.headers.get("Location")).toBe("/login");
    expect(expired.headers.get("Set-Cookie")).toMatch(new RegExp(`^${SESSION_COOKIE}=; Max-Age=0; `));
  });

  it("ends a session at its next request once it signs out, or once the operator revokes its address", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");

    const out = await call("/logout", { method: "POST", session: ana.session, form: {} });
    expect(out.status).toBe(303);
    expect(out.headers.get("Set-Cookie")).toMatch(/Max-Age=0/);
    expect((await call("/", { session: ana.session })).status).toBe(302);

    expect((await call("/", { session: bea.session })).status).toBe(200);
    const revoked = await call("/hosted/tenants/bravo/revoke", { method: "POST", operator: true, body: { email: "bea@example.com" } });
    expect(revoked.status).toBe(200);
    expect(await revoked.json()).toEqual({ email: "bea@example.com", tenant_id: "bravo", sessions: 1, mcp_tokens: 0 });
    expect((await call("/", { session: bea.session })).status).toBe(302);
  });

  it("refuses a sign-in form posted from another site", async () => {
    for (const headers of [{ Origin: "https://evil.example" }, { Origin: "null" }, { "Sec-Fetch-Site": "cross-site" }]) {
      const response = await call("/login", { method: "POST", form: { email: "ana@example.com" }, headers });
      expect(response.status).toBe(403);
    }
    expect(bound.MAIL.sent).toEqual([]);
  });

  it("mails an address at most once a minute, however often it asks", async () => {
    for (let i = 0; i < 3; i++) await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    vi.setSystemTime(new Date(AT.getTime() + SIGN_IN_GAP_MS + 1000));
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });

    expect(bound.MAIL.sent).toHaveLength(2);
  });
});

// The operator's invitation of a reader with no tenant yet, whose first sign-in makes it (ADR-0064).
describe("the shape of an address", () => {
  it("refuses one with a control or format character, and takes one in any script", () => {
    for (const refused of ["ana\u202E@example.com", "a\u200Bna@example.com", "ana@exa\u2066mple.com", "ana\u0000@example.com", "ana\u0085@example.com"]) {
      expect(isEmail(refused), JSON.stringify(refused)).toBe(false);
    }
    for (const taken of ["ana@example.com", "josé@exämple.com", "使用者@例子.公司"]) expect(isEmail(taken), taken).toBe(true);
  });
});

describe("an address the operator invites with no tenant", () => {
  const SEEDED = ["alpha", "bravo", "charlie"];
  const registered = async () => (await tenantRegistry(env).tenants()).map((row) => row.id);
  const madeTenants = async () => (await registered()).filter((id) => !SEEDED.includes(id));
  const inviteDee = () => call("/hosted/invite", { method: "POST", operator: true, body: { email: "Dee@Example.com" } });
  const open = (mail) => call("/login/confirm", { method: "POST", form: { token: linkToken(mail) } });
  const settingKeys = (db) => db.query("SELECT key FROM settings ORDER BY key").rows.map((row) => row.key);

  it("mails its first link and makes no tenant and no database until it is opened", async () => {
    const invited = await inviteDee();

    expect(invited.status).toBe(200);
    expect(await invited.json()).toMatchObject({ email: "dee@example.com", tenant_id: null, mail: { sent: true, tenant: null } });
    expect(bound.MAIL.sent.at(-1).to).toBe("dee@example.com");
    expect(await registered()).toEqual(SEEDED);
    expect(bound.TENANT_DB.gets).toEqual([]);
    expect(await (await call("/hosted/invites", { operator: true })).json()).toEqual([{ email: "dee@example.com", created_at: "2026-11-20T06:00:00+00:00" }]);
  });

  it("makes one tenant of a random id at the first sign-in, its database set up for onboarding, with no source and the seed's hour", async () => {
    await inviteDee();

    const opened = await open(bound.MAIL.sent.at(-1));

    expect(opened.status).toBe(303);
    expect(opened.headers.get("Location")).toBe("/");
    const [made] = await madeTenants();
    expect(made).toMatch(/^[a-z2-7]{12}$/);
    expect(rows("sessions").find((row) => row.email === "dee@example.com").tenant_id).toBe(made);
    // The seed's one hour, spread by the id, in UTC, as the operator's seed gives a tenant
    // (ADR-0042); the reader changes it in onboarding.
    const { times } = seedSchedule(SEED, made, HOURS_A_RUN_MAY_START);
    expect(await tenantRegistry(env).tenant(made)).toMatchObject({ status: "active", digest_times: JSON.stringify(times), timezone: "UTC" });
    expect([...new Set(bound.TENANT_DB.gets.map((get) => get.name))]).toEqual([made]);
    const db = bound.TENANT_DB.getByName(made);
    expect(db.query("SELECT id FROM schema_migrations ORDER BY rowid").rows.map((row) => row.id)).toEqual(MIGRATIONS.map((step) => step.id));
    expect(Object.keys(db.tables())).toEqual(expect.arrayContaining(["settings", "sources", "hosted_pages", "articles", "hosted_votes", "newsletters"]));
    // The starting settings, and the registry's schedule copied in, as the seed copies it.
    expect(settingKeys(db)).toEqual([...Object.keys(startSettings(STARTING_VALUES, SEED)), "general.digest_schedule", "general.timezone"].sort());
    expect(db.settings(["general.digest_schedule", "general.timezone"])).toEqual({ "general.digest_schedule": times, "general.timezone": "UTC" });
    expect(db.settings(["digest.output_language"])).toEqual({ "digest.output_language": "en" });
    expect(db.query("SELECT count(*) AS n FROM sources").rows[0].n).toBe(0);
  });

  it("opens that one tenant at every later sign-in, keeping what its reader set, and makes no second database", async () => {
    await inviteDee();
    await open(bound.MAIL.sent.at(-1));
    const [made] = await madeTenants();
    const db = bound.TENANT_DB.getByName(made);
    db.query("UPDATE settings SET value = ? WHERE key = 'digest.output_language'", [JSON.stringify("zh-Hant")]);
    await tenantRegistry(env).setSchedule(made, { times: ["06:00"], timeZone: "Asia/Taipei" });
    const objects = [...bound.TENANT_DB.objects.keys()];

    vi.setSystemTime(new Date(Date.now() + SIGN_IN_GAP_MS + 1000));
    const again = await signIn("dee@example.com");
    const reinvited = await inviteDee();
    const third = await open(bound.MAIL.sent.at(-1));

    expect(again.confirmed.status).toBe(303);
    expect(third.status).toBe(303);
    expect(await reinvited.json()).toMatchObject({ email: "dee@example.com", tenant_id: made });
    expect(await madeTenants()).toEqual([made]);
    expect([...bound.TENANT_DB.objects.keys()]).toEqual(objects);
    expect(rows("sessions").filter((row) => row.email === "dee@example.com").map((row) => row.tenant_id)).toEqual([made, made, made]);
    expect(db.settings(["digest.output_language"])).toEqual({ "digest.output_language": "zh-Hant" });
    expect(await tenantRegistry(env).tenant(made)).toMatchObject({ digest_times: '["06:00"]', timezone: "Asia/Taipei" });
  });

  it("is taken back with its links before it signs in, so none of them opens anything", async () => {
    await inviteDee();
    const mail = bound.MAIL.sent.at(-1);

    const revoked = await call("/hosted/invite/revoke", { method: "POST", operator: true, body: { email: "dee@example.com" } });

    expect(revoked.status).toBe(200);
    expect(await revoked.json()).toEqual({ email: "dee@example.com", links: 1 });
    expect((await open(mail)).status).toBe(400);
    expect(await madeTenants()).toEqual([]);
    expect(await (await call("/hosted/invites", { operator: true })).json()).toEqual([]);
    const again = await call("/hosted/invite/revoke", { method: "POST", operator: true, body: { email: "dee@example.com" } });
    expect(again.status).toBe(404);
    const reader = await call("/hosted/invite/revoke", { method: "POST", operator: true, body: { email: "ana@example.com" } });
    expect(reader.status).toBe(409);
  });

  it("mails an address that already reads a tenant a link to that tenant, and makes none", async () => {
    const invited = await call("/hosted/invite", { method: "POST", operator: true, body: { email: "ana@example.com" } });

    expect(await invited.json()).toMatchObject({ email: "ana@example.com", tenant_id: "alpha", mail: { sent: true, tenant: "alpha" } });
    await open(bound.MAIL.sent.at(-1));
    expect(await madeTenants()).toEqual([]);
  });

  it("refuses an invite with no address, one posted from another site, and each route by any other method", async () => {
    const noAddress = await call("/hosted/invite", { method: "POST", operator: true, body: {} });
    const forged = await call("/hosted/invite", {
      method: "POST",
      operator: true,
      text: JSON.stringify({ email: "dee@example.com" }),
      headers: { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" },
    });
    const forgedRevoke = await call("/hosted/invite/revoke", {
      method: "POST",
      operator: true,
      text: JSON.stringify({ email: "ana@example.com" }),
      headers: { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" },
    });

    expect(noAddress.status).toBe(400);
    expect(forged.status).toBe(403);
    expect(forgedRevoke.status).toBe(403);
    expect((await call("/hosted/invite", { operator: true })).status).toBe(405);
    expect((await call("/hosted/invites", { method: "POST", operator: true })).status).toBe(405);
    expect((await call("/hosted/invite/revoke", { operator: true })).status).toBe(405);
    expect(rows("pending_members")).toEqual([]);
    expect(bound.MAIL.sent).toEqual([]);
    // The reader host serves none of them, and the operator host none without Access.
    expect((await call("/hosted/invite", { method: "POST", body: { email: "dee@example.com" } })).status).toBe(403);
  });
});

describe("the operator's test reader", () => {
  const SEEDED = ["alpha", "bravo", "charlie"];
  const madeTenants = async () => (await tenantRegistry(env).tenants()).map((row) => row.id).filter((id) => !SEEDED.includes(id));
  const make = (options = {}) => call("/hosted/test-account", { method: "POST", operator: true, ...options });
  const tokenOf = (link) => new URL(link).hash.slice(1);
  const columns = (table) =>
    bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec(`PRAGMA table_info(${table})`).toArray().map((row) => row.name);
  const TENANTS_COLUMNS = [
    "created_at",
    "daily_run_cap",
    "deletion_reminded_at",
    "deletion_requested_at",
    "deletion_due_at",
    "digest_times",
    "erased_at",
    "id",
    "max_digest_times",
    "monthly_ai_budget_usd",
    "status",
    "status_before_deletion",
    "timezone",
    "updated_at",
  ].sort();
  const MEMBERS_COLUMNS = ["created_at", "email", "issue_mail_off_at", "last_sign_in_on", "tenant_id"];
  const written = () => JSON.stringify(["test_accounts", "pending_members", "invites"].map(rows));
  const ADDRESS = new RegExp(`^e2e-[a-z2-7]{12}@${TEST_ACCOUNT_DOMAIN.replaceAll(".", "\\.")}$`);

  it("answers an address of its own under .invalid and that address's link, mailing nothing and storing only the token's hash", async () => {
    const answered = await make();
    const first = await answered.json();
    const second = await (await make()).json();

    expect(answered.status).toBe(200);
    expect(answered.headers.get("Cache-Control")).toBe("no-store");
    expect(Object.keys(first)).toEqual(["email", "link", "expires_at"]);
    expect(TEST_ACCOUNT_DOMAIN).toMatch(/\.invalid$/);
    expect(first.email).toMatch(ADDRESS);
    expect(second.email).not.toBe(first.email);
    const token = tokenOf(first.link);
    expect(first.link).toBe(`${ORIGIN}/login/confirm#${token}`);
    expect(first.link).toBe(/https:\/\/\S+#\S+/.exec(signInMail({ to: first.email, domain: DOMAIN, token }).text)[0]);
    expect(first.expires_at).toBe("2026-11-20T06:15:00+00:00");
    expect(bound.MAIL.sent).toEqual([]);
    expect(rows("invites").find((row) => row.email === first.email)).toMatchObject({
      code: await tokenHash(token),
      tenant_id: null,
      self_sign_up: 0,
      expires_at: first.expires_at,
    });
    expect(written()).not.toContain(token);
    expect(rows("pending_members").map((row) => row.email).sort()).toEqual([first.email, second.email].sort());
    expect(rows("sign_in_asks")).toEqual([]);
    expect(rows("audit_log")).toEqual([]);
    expect(await madeTenants()).toEqual([]);
  });

  it("signs in once at the link, making one tenant that test_accounts then names", async () => {
    const { email, link } = await (await make()).json();
    expect(rows("test_accounts")).toEqual([{ email, tenant_id: null, created_at: "2026-11-20T06:00:00+00:00" }]);

    const opened = await call("/login/confirm", { method: "POST", form: { token: tokenOf(link) } });
    const again = await call("/login/confirm", { method: "POST", form: { token: tokenOf(link) } });

    expect(opened.status).toBe(303);
    const [made, ...more] = await madeTenants();
    expect(more).toEqual([]);
    expect(rows("sessions").find((row) => row.token_hash && row.email === email).tenant_id).toBe(made);
    expect(cookieOf(opened)).toBeTruthy();
    expect(rows("test_accounts")).toEqual([{ email, tenant_id: made, created_at: "2026-11-20T06:00:00+00:00" }]);
    expect(await tenantRegistry(env).tenant(made)).toMatchObject({ status: "active" });
    expect(again.status).toBe(400);
    expect(cookieOf(again)).toBeUndefined();
    expect(rows("sessions").filter((row) => row.email === email)).toHaveLength(1);
    // The mark is test_accounts alone (ADR-0128): neither table a reader's sign-in writes gained a column for it.
    expect(columns("tenants").sort()).toEqual(TENANTS_COLUMNS);
    expect(columns("members").sort()).toEqual(MEMBERS_COLUMNS);
  });

  it("takes a POST from this site or curl alone, and writes nothing for any other", async () => {
    const got = await call("/hosted/test-account", { operator: true });
    const forged = await make({ headers: { Origin: "https://evil.example" } });
    const unsigned = await call("/hosted/test-account", { method: "POST" });

    expect([got.status, forged.status, unsigned.status]).toEqual([405, 403, 403]);
    expect(await got.json()).toEqual({ error: "test-account takes POST" });
    expect(await forged.json()).toEqual({ error: "test-account is posted from this site or with curl, not from another site" });
    expect([rows("test_accounts"), rows("pending_members"), rows("invites")]).toEqual([[], [], []]);
  });

  it("answers an error and writes nothing on a Worker with no reader host", async () => {
    delete env.CYRIS_STORE_HOSTED_READER_HOST;

    const answered = await make();

    expect(answered.status).toBe(503);
    expect((await answered.json()).error).toContain("CYRIS_STORE_HOSTED_READER_HOST");
    expect([rows("test_accounts"), rows("pending_members"), rows("invites")]).toEqual([[], [], []]);
  });
});

// Sign-up up to the operator's cap (ADR-0111). The file's registry holds three tenants, alpha, bravo
// and charlie, none deleted, so a cap of 3 is full and one of 4 has one place.
describe("sign-up up to the operator's cap", () => {
  const SEEDED = ["alpha", "bravo", "charlie"];
  const LANDING = "landing.cyris.example";
  const WAITLIST = `https://${LANDING}/#waitlist`;
  const escaped = (text) => text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const madeTenants = async () => (await tenantRegistry(env).tenants()).map((row) => row.id).filter((id) => !SEEDED.includes(id));
  const setCap = (cap) => call(`/hosted/sign-up?cap=${cap}`, { method: "POST", operator: true });
  const ask = (email) => call("/login", { method: "POST", form: { email } });
  const open = (mail) => call("/login/confirm", { method: "POST", form: { token: linkToken(mail) } });
  const mailsTo = (email) => bound.MAIL.sent.filter((mail) => mail.to === email);

  beforeEach(() => {
    env.CYRIS_HOSTED_LANDING_HOST = LANDING;
  });

  it("mails an address on no list nothing and records no link while the cap is unset or 0, as before it existed", async () => {
    for (const cap of [null, 0]) {
      if (cap !== null) expect((await setCap(cap)).status).toBe(200);
      const login = await (await call("/login")).text();
      const stranger = await ask("new@example.com");
      const member = await ask("ana@example.com");

      expect(login).not.toContain(escaped(EN["sign_in.full_notice"]));
      expect(login).not.toContain(WAITLIST);
      expect(await stranger.text()).toBe(await member.text());
      expect(mailsTo("new@example.com")).toEqual([]);
      expect(rows("invites").filter((row) => row.email === "new@example.com")).toEqual([]);
      expect(rows("sign_in_asks").filter((row) => row.email === "new@example.com")).toEqual([]);
      vi.setSystemTime(new Date(Date.now() + SIGN_IN_GAP_MS + 1000));
    }
    expect(mailsTo("ana@example.com")).toHaveLength(2);
    expect(await madeTenants()).toEqual([]);
  });

  // The link's page writes out the address (ADR-0116): a character that draws nothing, or turns the
  // text after it around, could make one address read as another there.
  it("mails no link to an address with a control or format character, and still mails a non-ASCII one", async () => {
    await setCap(10);
    const reversed = "ana\u202Emoc.rekcatta@example.com";
    const hidden = "a\u200Bna@example.com";

    for (const disguised of [reversed, hidden]) {
      const asked = await ask(disguised);
      expect(await asked.text()).toBe(await (await ask("charlie@example.com")).text());
      expect(mailsTo(disguised)).toEqual([]);
      const invited = await call("/hosted/invite", { method: "POST", operator: true, body: { email: disguised } });
      expect(invited.status).toBe(400);
    }
    expect(rows("invites").filter((row) => [reversed, hidden].includes(row.email))).toEqual([]);
    await ask("josé@exämple.com");
    expect(mailsTo("josé@exämple.com")).toHaveLength(1);
  });

  it("below the cap, mails an address on no list a link marked a self sign-up, puts it on no list, and its first sign-in makes its tenant", async () => {
    await setCap(4);

    const asked = await ask("New@Example.com");
    const member = await ask("ana@example.com");

    expect(await asked.text()).toBe(await member.text());
    const [mail] = mailsTo("new@example.com");
    expect(mail).toMatchObject({ from: SENDER, subject: "Your cyris sign-in link" });
    expect(rows("invites").filter((row) => row.email === "new@example.com").map((row) => [row.tenant_id, row.self_sign_up])).toEqual([[null, 1]]);
    expect(rows("invites").find((row) => row.email === "ana@example.com").self_sign_up).toBe(0);
    expect(rows("pending_members")).toEqual([]);
    expect(await (await call("/hosted/invites", { operator: true })).json()).toEqual([]);
    expect(await madeTenants()).toEqual([]);

    const opened = await open(mail);

    expect(opened.status).toBe(303);
    expect(opened.headers.get("Location")).toBe("/");
    const [made] = await madeTenants();
    expect(made).toMatch(/^[a-z2-7]{12}$/);
    expect(rows("members").find((row) => row.email === "new@example.com").tenant_id).toBe(made);
    expect(rows("sessions").find((row) => row.email === "new@example.com").tenant_id).toBe(made);
    // Set up for onboarding as an invited address's first sign-in is: the seed's hour, no source.
    const { times } = seedSchedule(SEED, made, HOURS_A_RUN_MAY_START);
    expect(await tenantRegistry(env).tenant(made)).toMatchObject({ status: "active", digest_times: JSON.stringify(times), timezone: "UTC" });
    expect(bound.TENANT_DB.getByName(made).query("SELECT count(*) AS n FROM sources").rows[0].n).toBe(0);
    const latest = await call("/", { session: cookieOf(opened) });
    expect(latest.headers.get("Location")).toBe("/onboarding");
    expect(await tenantRegistry(env).signUp()).toEqual({ cap: 4, tenants: 4, open: true, full: true });
  });

  it("holds a self sign-up to the same cap on asking as any address", async () => {
    await setCap(4);
    for (let i = 0; i <= SIGN_IN_ADDRESS_CAP; i++) {
      await ask("new@example.com");
      vi.setSystemTime(new Date(Date.now() + SIGN_IN_GAP_MS + 1000));
    }

    expect(mailsTo("new@example.com")).toHaveLength(SIGN_IN_ADDRESS_CAP);
  });

  it("at the cap, says on /login that sign-up is full with the waitlist's link, mails a new address nothing, and still mails a member", async () => {
    await setCap(3);

    const login = await call("/login");
    const html = await login.text();
    const stranger = await ask("new@example.com");
    const member = await ask("ana@example.com");

    expect(login.status).toBe(200);
    expect(html).toContain(escaped(EN["sign_in.full_notice"]));
    expect(html).toContain(`<a href="${WAITLIST}">${EN["sign_in.waitlist"]}</a>`);
    // The form to ask for a link is still there, for a reader who has one.
    expect(html).toContain('<form method="post" action="/login"');
    expect([stranger.status, member.status]).toEqual([200, 200]);
    expect(await stranger.text()).toBe(await member.text());
    expect(mailsTo("new@example.com")).toEqual([]);
    expect(mailsTo("ana@example.com")).toHaveLength(1);
    expect(rows("invites").map((row) => row.email)).toEqual(["ana@example.com"]);
    // One place more, and the notice is gone.
    await setCap(4);
    expect(await (await call("/login")).text()).not.toContain(escaped(EN["sign_in.full_notice"]));
  });

  it("checks the cap again when a self sign-up's link is opened: one filled meanwhile makes no tenant, spends the link and says sign-up is full", async () => {
    await setCap(4);
    await ask("first@example.com");
    await ask("second@example.com");
    const [first] = mailsTo("first@example.com");
    const [second] = mailsTo("second@example.com");

    expect((await open(first)).status).toBe(303);
    const [made] = await madeTenants();
    const late = await open(second);

    expect(late.status).toBe(409);
    expect(cookieOf(late)).toBeUndefined();
    const html = await late.text();
    expect(html).toContain(escaped(EN["sign_in.full_title"]));
    expect(html).toContain(escaped(EN["sign_in.full_link"]));
    expect(html).toContain(`<a href="${WAITLIST}">`);
    expect(await madeTenants()).toEqual([made]);
    expect(rows("members").map((row) => row.email)).not.toContain("second@example.com");
    expect(rows("sessions").map((row) => row.email)).not.toContain("second@example.com");
    expect(rows("invites").find((row) => row.email === "second@example.com").used_at).not.toBeNull();
    // Spent: a place that opens later does not bring the link back.
    await setCap(10);
    expect((await open(second)).status).toBe(400);
    expect(await madeTenants()).toEqual([made]);
  });

  it("makes no tenant for a self sign-up's link opened after the operator closed sign-up", async () => {
    await setCap(10);
    await ask("new@example.com");
    await setCap(0);

    const late = await open(mailsTo("new@example.com")[0]);

    expect(late.status).toBe(409);
    expect(await madeTenants()).toEqual([]);
  });

  it("draws /login as not full, and logs it, when the registry cannot say whether sign-up is full", async () => {
    await setCap(3);
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(TenantRegistry.prototype, "signUp").mockImplementation(() => {
      throw new Error("registry overloaded");
    });

    const login = await call("/login");
    const html = await login.text();

    expect(login.status).toBe(200);
    expect(html).toContain('<form method="post" action="/login"');
    expect(html).toContain(escaped(EN["sign_in.intro"]));
    expect(html).not.toContain(escaped(EN["sign_in.full_notice"]));
    expect(html).not.toContain(WAITLIST);
    expect(logged.mock.calls.map((args) => args.join(" ")).join("\n")).toContain("sign-up state not read; /login drawn as not full: registry overloaded");
  });

  it("names no waitlist link while the Worker names no landing page, and still says sign-up is full", async () => {
    delete env.CYRIS_HOSTED_LANDING_HOST;
    await setCap(3);

    const html = await (await call("/login")).text();

    expect(html).toContain(escaped(EN["sign_in.full_notice"]));
    expect(html).not.toContain("#waitlist");
  });

  it("lets the operator read and set the cap, each request recorded in the audit log under no tenant before it acts", async () => {
    const read = await call("/hosted/sign-up", { operator: true });
    expect(await read.json()).toEqual({ cap: 0, tenants: 3, open: false, full: false });

    const set = await setCap(50);
    expect(set.status).toBe(200);
    expect(await set.json()).toEqual({ cap: 50, tenants: 3, open: true, full: false });
    expect(await (await call("/hosted/sign-up", { operator: true })).json()).toMatchObject({ cap: 50 });

    expect(rows("audit_log").map((row) => [row.identity, row.tenant_id, row.method, row.path])).toEqual([
      [OPERATOR, null, "GET", "/hosted/sign-up"],
      [OPERATOR, null, "POST", "/hosted/sign-up?cap=50"],
      [OPERATOR, null, "GET", "/hosted/sign-up"],
    ]);
  });

  it("refuses a cap that is not a whole number, a POST from another site, and any other method, changing nothing", async () => {
    await setCap(5);
    for (const cap of ["-1", "abc", "2.5", "", "1e3"]) {
      const refused = await setCap(cap);
      expect(refused.status, cap).toBe(400);
    }
    const forged = await call("/hosted/sign-up?cap=500", {
      method: "POST",
      operator: true,
      text: "",
      headers: { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" },
    });

    expect(forged.status).toBe(403);
    expect((await call("/hosted/sign-up", { method: "PUT", operator: true })).status).toBe(405);
    expect(await tenantRegistry(env).signUp()).toMatchObject({ cap: 5 });
    // The reader host serves it not, and the operator host not without Access.
    expect((await call("/hosted/sign-up?cap=9", { method: "POST" })).status).toBe(403);
    expect(await tenantRegistry(env).signUp()).toMatchObject({ cap: 5 });
  });

  it("mails no link to an address the operator revoked, answering as for any address, until it is invited again", async () => {
    await setCap(10);
    const revoked = await call("/hosted/tenants/alpha/revoke", { method: "POST", operator: true, body: { email: "ana@example.com" } });
    expect(revoked.status).toBe(200);

    const denied = await ask("ana@example.com");
    const stranger = await ask("new@example.com");

    expect(await denied.text()).toBe(await stranger.text());
    expect(mailsTo("ana@example.com")).toEqual([]);
    expect(mailsTo("new@example.com")).toHaveLength(1);
    expect(rows("invites").filter((row) => row.email === "ana@example.com")).toEqual([]);
    expect(await (await call("/hosted/sign-up/denied", { operator: true })).json()).toEqual([
      { email: "ana@example.com", created_at: "2026-11-20T06:00:00+00:00" },
    ]);

    const reinvited = await call("/hosted/tenants/alpha/invite", { method: "POST", operator: true, body: { email: "ana@example.com" } });
    expect(reinvited.status).toBe(200);
    expect(await (await call("/hosted/sign-up/denied", { operator: true })).json()).toEqual([]);
    vi.setSystemTime(new Date(Date.now() + SIGN_IN_GAP_MS + 1000));
    await ask("ana@example.com");
    expect(mailsTo("ana@example.com")).toHaveLength(2);
  });

  it("lets the operator list the deny list and take an address off it, each request in the audit log under no tenant", async () => {
    await setCap(10);
    await call("/hosted/invite", { method: "POST", operator: true, body: { email: "dee@example.com" } });
    await call("/hosted/invite/revoke", { method: "POST", operator: true, body: { email: "dee@example.com" } });
    const before = rows("audit_log").length;

    expect(await (await call("/hosted/sign-up/denied", { operator: true })).json()).toMatchObject([{ email: "dee@example.com" }]);
    await ask("dee@example.com");
    expect(mailsTo("dee@example.com")).toHaveLength(1);

    const removed = await call("/hosted/sign-up/denied/remove", { method: "POST", operator: true, body: { email: "dee@example.com" } });
    expect(removed.status).toBe(200);
    expect(await removed.json()).toEqual({ allowed: "dee@example.com" });
    expect((await call("/hosted/sign-up/denied/remove", { method: "POST", operator: true, body: { email: "dee@example.com" } })).status).toBe(404);
    expect((await call("/hosted/sign-up/denied/remove", { operator: true })).status).toBe(405);
    const forged = await call("/hosted/sign-up/denied/remove", {
      method: "POST",
      operator: true,
      text: JSON.stringify({ email: "dee@example.com" }),
      headers: { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" },
    });
    expect(forged.status).toBe(403);
    vi.setSystemTime(new Date(Date.now() + SIGN_IN_GAP_MS + 1000));
    await ask("dee@example.com");
    expect(mailsTo("dee@example.com")).toHaveLength(2);
    expect(rows("audit_log").slice(before).map((row) => [row.tenant_id, row.method, row.path])).toEqual([
      [null, "GET", "/hosted/sign-up/denied"],
      [null, "POST", "/hosted/sign-up/denied/remove"],
      [null, "POST", "/hosted/sign-up/denied/remove"],
      [null, "GET", "/hosted/sign-up/denied/remove"],
      [null, "POST", "/hosted/sign-up/denied/remove"],
    ]);
  });

  it("holds neither of the operator's invite routes to the cap", async () => {
    await setCap(3);

    const invited = await call("/hosted/invite", { method: "POST", operator: true, body: { email: "dee@example.com" } });
    expect(invited.status).toBe(200);
    expect((await open(mailsTo("dee@example.com").at(-1))).status).toBe(303);
    const made = await madeTenants();
    expect(made).toHaveLength(1);
    expect(await tenantRegistry(env).signUp()).toMatchObject({ tenants: 4, full: true });

    const toTenant = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });
    expect(toTenant.status).toBe(200);
    expect((await open(mailsTo("cy@example.com").at(-1))).status).toBe(303);
    expect(rows("sessions").find((row) => row.email === "cy@example.com").tenant_id).toBe("charlie");
  });
});

describe("returning to the page that sent the reader to sign in", () => {
  // Every `next` that names no page of this site: another host, written every way a browser
  // reads as one, and this host's own non-page paths.
  const ELSEWHERE = [
    "https://evil.example/",
    "https://evil.example/20261119-2",
    "http://app.cyris.example/20261119-2",
    "//evil.example",
    "//evil.example/20261119-2",
    "///evil.example",
    "/\\evil.example",
    "\\\\evil.example",
    "/\t/evil.example",
    "/%2F%2Fevil.example",
    "/./\\evil.example",
    "javascript:alert(1)",
    "evil.example",
    "20261119-2",
    "/login",
    "/login/confirm",
    "/logout",
    "/api/settings",
    "/hosted/tenants/alpha/report",
    "",
  ];

  it("names the page in /login, the form, the mail's link and the confirm form, and returns to it", async () => {
    const sent = await call("/20261119-2");
    expect(sent.headers.get("Location")).toBe("/login?next=%2F20261119-2");
    const form = await (await call("/login?next=%2F20261119-2")).text();
    expect(form).toContain('<input name="next" type="hidden" value="/20261119-2">');

    await call("/login", { method: "POST", form: { email: "ana@example.com", next: "/20261119-2" } });
    const link = /https:\/\/\S+/.exec(bound.MAIL.sent.at(-1).text)[0];
    expect(link).toMatch(new RegExp(`^https://${DOMAIN}/login/confirm\\?next=%2F20261119-2#[A-Za-z0-9_-]{43}$`));
    const confirm = new URL(link);
    const opened = await (await call(`${confirm.pathname}${confirm.search}`)).text();
    expect(opened).toContain('<input name="next" type="hidden" value="/20261119-2">');

    const confirmed = await call("/login/confirm", { method: "POST", form: { token: confirm.hash.slice(1), next: "/20261119-2" } });
    expect(confirmed.status).toBe(303);
    expect(confirmed.headers.get("Location")).toBe("/20261119-2");
    expect((await call("/20261119-2", { session: cookieOf(confirmed) })).status).toBe(200);
  });

  it("returns to the settings page and to every page shape of the site", () => {
    for (const page of ["/settings", "/issues", "/20261119-2", "/20261120-1-raw", "/favicon.svg", "/"]) {
      expect(returnTo(page, ORIGIN), page).toBe(page);
    }
    expect(returnTo("/20261119-2?x=1#y", ORIGIN)).toBe("/20261119-2");
  });

  it("sends every `next` off the site's pages to /, and puts none of it in the form, the mail or the redirect", async () => {
    for (const next of [...ELSEWHERE, undefined, null, 42]) expect(returnTo(next, ORIGIN), String(next)).toBe("/");

    for (const next of ELSEWHERE) {
      const form = await (await call(`/login?next=${encodeURIComponent(next)}`)).text();
      expect(form, next).not.toContain('name="next"');
      vi.setSystemTime(new Date(AT.getTime() + bound.MAIL.sent.length * (SIGN_IN_DAY_MS + 1000)));
      await call("/login", { method: "POST", form: { email: "ana@example.com", next } });
      const mail = bound.MAIL.sent.at(-1);
      expect(mail.text, next).toMatch(new RegExp(`https://${DOMAIN}/login/confirm#[A-Za-z0-9_-]{43}\n`));
      const confirmed = await call("/login/confirm", { method: "POST", form: { token: linkToken(mail), next } });
      expect(confirmed.headers.get("Location"), next).toBe("/");
    }
    expect(bound.MAIL.sent).toHaveLength(ELSEWHERE.length);
  });
});

describe("the caps on sign-in mail", () => {
  const registry = () => bound.REGISTRY.getByName("cyris:registry");
  // Every part of an answer a client sees: status, headers and body.
  const seen = async (response) => [response.status, [...response.headers], await response.text()];
  const ask = (email) => call("/login", { method: "POST", form: { email } });
  const at = (ms) => vi.setSystemTime(new Date(AT.getTime() + ms));
  const reInvite = (tenant, email) => call(`/hosted/tenants/${tenant}/invite`, { method: "POST", operator: true, body: { email } });
  const mailedTo = (email) => bound.MAIL.sent.filter((mail) => mail.to === email).length;
  // A stranger asks in `email`'s name `times` times, each `stride` ms apart, from `from` ms on.
  async function flood(email, times, from = 0, stride = SIGN_IN_GAP_MS + 1000) {
    for (let i = 0; i < times; i++) {
      at(from + i * stride);
      await ask(email);
    }
  }
  // As often as the address's cap lets a link through: each ask between two of these is held by
  // the address's own cap, and writes nothing.
  const PACE = SIGN_IN_HOUR_MS / SIGN_IN_ADDRESS_CAP + 1000;
  beforeEach(() => vi.spyOn(console, "warn").mockImplementation(() => {}));

  it("let a reader a stranger asked for five times sign in again within the hour, and be re-invited at once (Q1, Q3)", async () => {
    await flood("ana@example.com", 5);
    expect(mailedTo("ana@example.com")).toBe(SIGN_IN_ADDRESS_CAP);
    // No form field makes an ask an invitation.
    await call("/login", { method: "POST", form: { email: "ana@example.com", invitation: "true" } });
    expect(mailedTo("ana@example.com")).toBe(SIGN_IN_ADDRESS_CAP);

    // The operator re-invites at once, with no revoke, and the link opens alpha.
    const invited = await reInvite("alpha", "ana@example.com");
    expect(invited.status).toBe(200);
    expect((await invited.json()).mail).toMatchObject({ sent: true, tenant: "alpha" });
    const opened = await call("/login/confirm", { method: "POST", form: { token: linkToken(bound.MAIL.sent.at(-1)) } });
    expect(opened.headers.get("Location")).toBe("/");

    // And ana's own ask an hour after the flood's first is mailed.
    const sent = bound.MAIL.sent.length;
    at(SIGN_IN_HOUR_MS + 1000);
    await ask("ana@example.com");
    expect(bound.MAIL.sent).toHaveLength(sent + 1);
    expect(bound.MAIL.sent.at(-1).to).toBe("ana@example.com");
  });

  // No wall-clock timeout (0 turns vitest's off): the day passes on the faked Date, and the ~200
  // asks are a fixed load of CPU that a loaded machine stretched past the 5 s default.
  it("keep a flood of a few tenants from every other tenant's reader and from the operator's invitations (Q2)", async () => {
    // alpha's, charlie's and delta's readers asked for as fast as their caps let through, for a
    // day: under the shared ceiling this replaced, about 17 hours of it held every tenant.
    await registry().register("delta");
    registry().invite("charlie", "cy@example.com");
    registry().invite("delta", "dee@example.com");
    const flooded = ["ana@example.com", "cy@example.com", "dee@example.com"];
    for (let ms = 0; ms < SIGN_IN_DAY_MS; ms += PACE) {
      at(ms);
      for (const email of flooded) await ask(email);
    }
    expect(flooded.map(mailedTo)).toEqual(Array(flooded.length).fill(SIGN_IN_TENANT_DAILY_CAP));

    // At the flood's end, bravo's reader is mailed, and the operator still invites to alpha.
    const sent = bound.MAIL.sent.length;
    await ask("bea@example.com");
    expect(bound.MAIL.sent).toHaveLength(sent + 1);
    expect(bound.MAIL.sent.at(-1).to).toBe("bea@example.com");
    expect((await (await reInvite("alpha", "ana@example.com")).json()).mail).toMatchObject({ sent: true });
    // The invitation takes none of alpha's day: ana's own ask a day after the flood's first is mailed.
    at(SIGN_IN_DAY_MS + 1000);
    await ask("ana@example.com");
    expect(mailedTo("ana@example.com")).toBe(SIGN_IN_TENANT_DAILY_CAP + 2);
  }, 0);

  it("answer an ask past any cap as they answer an address off the list, and mail none", async () => {
    const unlisted = async () => seen(await ask("stranger@example.com"));
    const held = async (email) => {
      const before = bound.MAIL.sent.length;
      const answer = await seen(await ask(email));
      expect(bound.MAIL.sent).toHaveLength(before);
      return answer;
    };
    // The address's cap.
    await flood("ana@example.com", SIGN_IN_ADDRESS_CAP);
    at(SIGN_IN_ADDRESS_CAP * (SIGN_IN_GAP_MS + 1000));
    expect(await held("ana@example.com")).toEqual(await unlisted());
    // The tenant's cap, reached by bravo's reader over the day.
    await flood("bea@example.com", SIGN_IN_TENANT_DAILY_CAP, 0, PACE);
    at(SIGN_IN_TENANT_DAILY_CAP * PACE);
    expect(await held("bea@example.com")).toEqual(await unlisted());

    const lines = console.warn.mock.calls.flat().join("\n");
    expect(lines.split("\n")).toEqual(["address", "tenant"].map((cap) => `sign-in mail held: the ${cap} cap on asking is reached`));
    expect(lines).not.toMatch(/@/);
  });

  it("leave the registry as it was however many addresses off the list ask", async () => {
    const tables = ["members", "invites", "sessions", "tenants", "sign_in_asks"];
    const before = JSON.stringify(tables.map(rows));

    for (let i = 0; i < SIGN_IN_TENANT_DAILY_CAP * 6; i++) await ask(`stranger${i}@example.com`);

    expect(JSON.stringify(tables.map(rows))).toBe(before);
    expect(bound.MAIL.sent).toEqual([]);
    await ask("ana@example.com");
    expect(bound.MAIL.sent).toHaveLength(1);
  });
});

describe("a tenant session and the URLs of the reader site", () => {
  // Every shape of the old /t/<tenant>/ site a reader could name, its own tenant's included, and
  // for a tenant that is not registered: no URL names a tenant now (ADR-0029).
  const ELSEWHERE = [
    "/t/alpha/",
    "/t/alpha/2026-11-20-morning",
    "/t/bravo/",
    "/t/bravo",
    "/t/bravo/2026-11-20-morning",
    "/t/bravo/2026-11-20-morning-raw.html",
    "/t/bravo/index.html",
    "/t/charlie/",
    "/t/delta/",
    "/t/delta",
    "/t/delta/2026-11-20-morning",
  ];

  it("answer alpha's session every path that names a tenant with the one 404, whether it exists or not", async () => {
    const { session } = await signIn("ana@example.com");
    bound.TENANT_DB.gets.length = 0;

    const answers = [];
    for (const path of ELSEWHERE) {
      const response = await call(path, { session });
      answers.push([response.status, await response.text()]);
    }

    expect(new Set(answers.map(JSON.stringify))).toEqual(new Set([JSON.stringify([404, '{"error":"not found"}'])]));
    // None of those requests opened any tenant's object.
    expect(bound.TENANT_DB.gets).toEqual([]);
  });

  it("send a request with no session to sign in, before looking any tenant up", async () => {
    const registry = bound.REGISTRY.getByName("cyris:registry");
    const lookups = vi.spyOn(registry, "tenant");

    for (const path of ["/", "/issues", "/20261120-1", "/20261120-1-raw", "/favicon.svg", "/settings"]) {
      const response = await call(path);
      expect(response.status).toBe(302);
      expect(response.headers.get("Location")).toBe((path === "/" ? "/login" : `/login?next=${encodeURIComponent(path)}`));
    }
    // A cookie that is no session's is treated the same, and an operator's JWT opens no page.
    expect((await call("/", { session: "x".repeat(43) })).status).toBe(302);
    expect((await call("/", { operator: true })).status).toBe(302);
    expect(lookups).not.toHaveBeenCalled();
    expect(bound.TENANT_DB.gets).toEqual([]);
  });

  it("serve bravo's reader bravo's pages at the URLs alpha's reader gets alpha's, and never alpha's", async () => {
    const { session: bea } = await signIn("bea@example.com");
    const { session: ana } = await signIn("ana@example.com");

    expect(withoutSessionMarks(await (await call("/", { session: bea })).text())).toBe(page("bravo", "2026-11-20-morning"));
    expect(withoutSessionMarks(await (await call("/20261120-1", { session: bea })).text())).toBe(page("bravo", "2026-11-20-morning"));
    expect(withoutSessionMarks(await (await call("/20261120-1", { session: ana })).text())).toBe(page("alpha", "2026-11-20-morning"));
    // alpha's older issue is alpha's alone.
    expect((await call("/20261119-2", { session: ana })).status).toBe(200);
    expect((await call("/20261119-2", { session: bea })).status).toBe(404);
  });
});

describe("the operator's routes and a tenant session", () => {
  const OPERATOR_ROUTES = [
    ["POST", "/hosted/tenants/alpha/register"],
    ["POST", "/hosted/tenants/alpha/seed"],
    ["POST", "/hosted/tenants/alpha/run?period=morning"],
    ["POST", "/hosted/tenants/alpha/poll"],
    ["GET", "/hosted/tenants/alpha/report"],
    ["GET", "/hosted/tenants/alpha/page"],
    ["POST", "/hosted/tenants/alpha/invite"],
    ["POST", "/hosted/tenants/alpha/revoke"],
    ["GET", "/hosted/tenants/alpha/members"],
    ["GET", "/hosted/tenants/bravo/report"],
  ];

  it("never let a tenant session through /hosted/, even its own tenant's routes", async () => {
    const { session } = await signIn("ana@example.com");
    bound.TENANT_DB.gets.length = 0;
    const sent = bound.MAIL.sent.length;

    for (const [method, path] of OPERATOR_ROUTES) {
      const response = await call(path, { method, session, body: method === "POST" ? { email: "ana@example.com" } : undefined });
      expect(response.status, path).toBe(403);
      expect((await response.json()).error).toBe("forbidden");
    }
    expect(bound.TENANT_DB.gets).toEqual([]);
    expect(bound.MAIL.sent).toHaveLength(sent);
    expect(rows("members").map((row) => row.email)).toEqual(["ana@example.com", "bea@example.com"]);
  });

  // The routes the other hosted cards added beside the sign-in: the operator's query route into a
  // tenant's database above all, which a session of that very tenant must not open.
  it("refuse a tenant session the query route into its own tenant, and every route the other cards added", async () => {
    const { session } = await signIn("ana@example.com");
    bound.TENANT_DB.gets.length = 0;
    // The sign-in set alpha up, the seed's hour among it (ADR-0064); no route below changes it.
    const before = await tenantRegistry(env).tenant("alpha");
    // So are the addresses of every tenant the registry made, each given one at its creation (ADR-0101).
    const addresses = rows("inbound_addresses");
    expect(addresses.map((row) => row.tenant_id).sort()).toEqual(["alpha", "bravo", "charlie"]);
    const query = { sql: "SELECT key, value FROM settings", params: [] };

    const own = await call("/hosted/tenants/alpha/query", { method: "POST", session, body: query });
    expect(own.status).toBe(403);
    expect((await own.json()).error).toBe("forbidden");

    for (const [method, path, body] of [
      ["POST", "/hosted/tenants/bravo/query", query],
      ["POST", "/hosted/tenants/alpha/schedule?max_digest_times=2&times=07:00,19:00&timezone=UTC"],
      ["GET", "/hosted/tenants/alpha/address"],
      ["POST", "/hosted/tenants/alpha/rotate-address"],
      ["POST", "/hosted/tenants/alpha/revoke-address"],
      ["POST", "/hosted/tenants/alpha/newsletter-source?name=Letter&from=letter@news.example"],
    ]) {
      const response = await call(path, { method, session, body });
      expect(response.status, path).toBe(403);
      expect((await response.json()).error, path).toBe("forbidden");
    }
    expect(bound.TENANT_DB.gets).toEqual([]);
    expect(rows("inbound_addresses")).toEqual(addresses);
    expect(await tenantRegistry(env).tenant("alpha")).toEqual(before);

    // The same query with the operator's Access sign-in is answered, so the 403 was the credential's.
    const operator = await call("/hosted/tenants/alpha/query", { method: "POST", operator: true, body: query });
    expect(operator.status).toBe(200);
  });

  it("keep /hosted/ behind the Access JWT alone, whatever session the request carries", async () => {
    // A reader's request reaches the Worker with no JWT: it is served to its session. A /hosted/
    // request with no JWT is refused, cookie or not; with one, it is answered.
    const { session } = await signIn("ana@example.com");

    expect((await call("/", { session })).status).toBe(200);
    expect((await call("/hosted/tenants/alpha/report")).status).toBe(403);
    expect((await call("/hosted/tenants/alpha/report", { session })).status).toBe(403);
    expect((await call("/hosted/tenants/alpha/report", { operator: true })).status).toBe(200);
    expect((await call("/hosted/tenants/alpha/report", { operator: true, session })).status).toBe(200);
  });

  it("invite an address to one tenant only, mail it its first link, and list it", async () => {
    const invited = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "Cy@Example.com" } });

    expect(invited.status).toBe(200);
    expect(await invited.json()).toMatchObject({ email: "cy@example.com", tenant_id: "charlie", mail: { sent: true, tenant: "charlie" } });
    expect(bound.MAIL.sent.at(-1).to).toBe("cy@example.com");
    const opened = await call("/login/confirm", { method: "POST", form: { token: linkToken(bound.MAIL.sent.at(-1)) } });
    expect(opened.headers.get("Location")).toBe("/");

    const elsewhere = await call("/hosted/tenants/alpha/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });
    expect(elsewhere.status).toBe(409);
    // charlie has its one reader; another address waits until the operator revokes cy.
    const second = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cyd@example.com" } });
    expect(second.status).toBe(409);
    expect(await second.json()).toEqual({ error: "charlie already has a reader, cy@example.com; revoke it first" });
    const unregistered = await call("/hosted/tenants/delta/invite", { method: "POST", operator: true, body: { email: "d@example.com" } });
    expect(unregistered.status).toBe(404);
    const noAddress = await call("/hosted/tenants/alpha/invite", { method: "POST", operator: true, body: {} });
    expect(noAddress.status).toBe(400);

    const members = await call("/hosted/tenants/charlie/members", { operator: true });
    expect(await members.json()).toEqual([{ email: "cy@example.com", created_at: "2026-11-20T06:00:00+00:00", sessions: 1 }]);
  });

  it("answer an invite the Worker could not mail with 502, the address still on the list", async () => {
    delete env.CYRIS_HOSTED_MAIL_FROM;

    const invited = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });

    expect(invited.status).toBe(502);
    expect((await invited.json()).mail.error).toContain("CYRIS_HOSTED_MAIL_FROM");
    expect(rows("members").map((row) => row.email)).toContain("cy@example.com");
    expect(bound.MAIL.sent).toEqual([]);
  });

  it("refuse an invite or a revoke posted from another site with the operator's sign-in, writing and mailing nothing", async () => {
    // The review's repro: a page elsewhere posts a text/plain form while the operator's browser
    // holds the Access cookie (SameSite=None), so the request arrives signed in.
    const forged = { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" };
    const before = JSON.stringify([rows("members"), rows("invites"), rows("sessions")]);

    for (const headers of [forged, { Origin: "https://evil.example" }, { Origin: "null" }, { "Sec-Fetch-Site": "same-site" }]) {
      const text = JSON.stringify({ email: "attacker@evil.example" });
      const invited = await call("/hosted/tenants/alpha/invite", { method: "POST", operator: true, text, headers });
      expect(invited.status).toBe(403);
      const revoked = await call("/hosted/tenants/alpha/revoke", {
        method: "POST",
        operator: true,
        text: JSON.stringify({ email: "ana@example.com" }),
        headers,
      });
      expect(revoked.status).toBe(403);
    }

    expect(JSON.stringify([rows("members"), rows("invites"), rows("sessions")])).toBe(before);
    expect(bound.MAIL.sent).toEqual([]);
    // The reader host is the operator host's sibling, so a page on it posts as the same site,
    // which is refused too.
    const fromReaders = { Origin: ORIGIN, "Sec-Fetch-Site": "same-site" };
    const sibling = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" }, headers: fromReaders });
    expect(sibling.status).toBe(403);
    expect(bound.MAIL.sent).toEqual([]);
    // From the operator host's own origin, as a browser on it sends it, and as curl sends it, with
    // no Origin and no Sec-Fetch-Site, the operator's invite still goes through.
    const sameSite = { Origin: originOf("/hosted/"), "Sec-Fetch-Site": "same-origin" };
    const here = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" }, headers: sameSite });
    expect(here.status).toBe(200);
    const curl = await call("/hosted/tenants/charlie/revoke", { method: "POST", operator: true, body: { email: "cy@example.com" } });
    expect(curl.status).toBe(200);
  });

  it("refuse every operator POST route, posted from another site with the operator's sign-in, changing nothing", async () => {
    // The review's finding: the query route runs any SQL for whoever passes Access, and a page on
    // another site can post it a text/plain body while the operator's browser holds the Access cookie.
    const alpha = bound.TENANT_DB.getByName("alpha");
    const ran = vi.spyOn(alpha, "query");
    bound.TENANT_DB.gets.length = 0;
    const registryRows = () => JSON.stringify(["tenants", "runs", "inbound_addresses", "members"].map((table) => rows(table)));
    const polled = vi.spyOn(globalThis, "fetch");
    const before = registryRows();
    const sql = { sql: "DELETE FROM digests", params: [] };

    for (const headers of [
      { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" },
      { Origin: "https://evil.example" },
      { Origin: "null" },
      { "Sec-Fetch-Site": "same-site" },
    ]) {
      for (const path of [
        // The first hosted Worker's routes: a pause, a seed over the tenant's settings and
        // sources, a run that spends the operator's model key, and a poll of every feed.
        "/hosted/tenants/alpha/register?status=paused",
        "/hosted/tenants/alpha/seed",
        "/hosted/tenants/alpha/run?period=morning",
        "/hosted/tenants/alpha/poll",
        "/hosted/tenants/alpha/invite",
        "/hosted/tenants/alpha/revoke",
        "/hosted/tenants/alpha/query",
        "/hosted/tenants/alpha/schedule?max_digest_times=2&times=07:00,19:00&timezone=UTC",
        "/hosted/tenants/alpha/rotate-address",
        "/hosted/tenants/alpha/revoke-address",
        "/hosted/tenants/alpha/newsletter-source?name=Letter&from=letter@news.example",
      ]) {
        const response = await call(path, { method: "POST", operator: true, text: JSON.stringify(sql), headers });
        expect(response.status, `${path} ${JSON.stringify(headers)}`).toBe(403);
      }
    }

    // No SQL ran and no feed was fetched: the tenant's database was not even reached, and its
    // rows are all there.
    expect(ran).not.toHaveBeenCalled();
    expect(polled.mock.calls.map(([url]) => String(url)).filter((url) => !url.endsWith("/cdn-cgi/access/certs"))).toEqual([]);
    polled.mockRestore();
    expect(bound.TENANT_DB.gets).toEqual([]);
    expect(registryRows()).toBe(before);
    ran.mockRestore();
    expect((await alpha.query("SELECT count(*) AS n FROM digests", [])).rows[0].n).toBe(2);
    expect((await alpha.query("SELECT count(*) AS n FROM sources WHERE type = 'newsletter'", [])).rows[0].n).toBe(0);

    // As curl sends them, with no Origin and no Sec-Fetch-Site, and from the operator host's own
    // origin, they are answered.
    const read = { sql: "SELECT count(*) AS n FROM digests", params: [] };
    expect((await call("/hosted/tenants/alpha/query", { method: "POST", operator: true, body: read })).status).toBe(200);
    const here = { Origin: originOf("/hosted/"), "Sec-Fetch-Site": "same-origin" };
    const schedule = "/hosted/tenants/alpha/schedule?max_digest_times=2&times=07:00,19:00&timezone=UTC";
    expect((await call(schedule, { method: "POST", operator: true, headers: here })).status).toBe(200);
    expect((await call("/hosted/tenants/alpha/rotate-address", { method: "POST", operator: true })).status).toBe(200);
    expect((await call("/hosted/tenants/alpha/register?status=paused", { method: "POST", operator: true })).status).toBe(200);
    expect(rows("tenants").find((row) => row.id === "alpha").status).toBe("paused");
  });

  it("give the operator a tenant's latest page under /hosted/, sandboxed as the reader site serves it", async () => {
    const response = await call("/hosted/tenants/alpha/page", { operator: true });

    expect(response.status).toBe(200);
    expect(await response.text()).toBe(page("alpha", "2026-11-20-morning"));
    expect(response.headers.get("Content-Security-Policy")).toBe(SITE_POLICY);
  });
});

// The interest map a tenant's run writes into its site at /interest.html (ADR-0048), as the run's
// HostedPages.publish_interest stores it.
const interestPage = (tenant) => `<!doctype html><html><head><title>${tenant}'s interest map</title></head><body>${tenant}'s tags</body></html>`;

describe("a tenant's interest map, while it is off", () => {
  beforeEach(() => {
    interestSwitch.enabled = false;
  });

  it("is no page: the tenant's own session, and a request with none, get the fixed 404, though its site still holds the map", async () => {
    await bound.TENANT_DB.getByName("alpha").query(UPSERT, ["/interest.html", interestPage("alpha"), HTML, AT.toISOString()]);
    const { session } = await signIn("ana@example.com");
    bound.TENANT_DB.gets.length = 0;

    for (const map of [await call("/interest", { session }), await call("/interest")]) {
      expect([map.status, await map.text()]).toEqual([404, '{"error":"not found"}']);
    }
    expect(bound.TENANT_DB.gets).toEqual([]);
  });
});

describe("a tenant's interest map, once it is back on", () => {
  beforeEach(() => {
    interestSwitch.enabled = true;
  });

  it("is served to the tenant's session as its issues are, with their policy, caching and token", async () => {
    await bound.TENANT_DB.getByName("alpha").query(UPSERT, ["/interest.html", interestPage("alpha"), HTML, AT.toISOString()]);
    const { session } = await signIn("ana@example.com");

    const map = await call("/interest", { session });
    const issue = await call("/", { session });

    expect(map.status).toBe(200);
    const text = await map.text();
    expect(withoutSessionMarks(text)).toBe(interestPage("alpha"));
    // It carries the session's vote token, so its probe shows the site bar a signed-in reader gets.
    expect(text).toMatch(/<meta name="cyris-vote-token" content="[^"]+">/);
    for (const name of ["Content-Type", "Content-Security-Policy", "Cache-Control", "X-Robots-Tag", "X-Content-Type-Options", "Referrer-Policy"]) {
      expect(map.headers.get(name), name).toBe(issue.headers.get(name));
    }
    expect(map.headers.get("Content-Security-Policy")).toBe(votePolicy(ORIGIN));
    expect(map.headers.get("Cache-Control")).toBe("no-store");
  });

  it("answers each session its own tenant's map, and the fixed 404 before that tenant's run wrote one", async () => {
    await bound.TENANT_DB.getByName("alpha").query(UPSERT, ["/interest.html", interestPage("alpha"), HTML, AT.toISOString()]);
    const { session: bea } = await signIn("bea@example.com");

    // bravo's run has not written its map yet, and alpha's is never bravo's reader's.
    const unwritten = await call("/interest", { session: bea });

    expect([unwritten.status, await unwritten.text()]).toEqual([404, '{"error":"not found"}']);
    expect(unwritten.headers.get("Content-Security-Policy")).toBe(SITE_POLICY);
    expect(unwritten.headers.get("Cache-Control")).toBe("no-store");
  });

  it("sends a request with no session to sign in", async () => {
    await bound.TENANT_DB.getByName("alpha").query(UPSERT, ["/interest.html", interestPage("alpha"), HTML, AT.toISOString()]);

    for (const session of [undefined, "x".repeat(43)]) {
      const response = await call("/interest", { session });
      expect(response.status).toBe(302);
      expect(response.headers.get("Location")).toBe("/login?next=%2Finterest");
      expect(await response.text()).not.toContain("interest map");
    }
  });
});

describe("a tenant's site, as served", () => {
  it("is sandboxed, unindexed, unsniffed and sends no referrer, on every answer", async () => {
    const { session } = await signIn("ana@example.com");

    for (const path of ["/", "/20261120-1-raw", "/20200101-1", "/issues", "/favicon.svg"]) {
      const response = await call(path, { session });
      // A page served to the session may post its votes to the vote route alone (hosted_vote.test.js).
      const pageServed = response.status === 200 && response.headers.get("Content-Type") === HTML;
      expect(response.headers.get("Content-Security-Policy"), path).toBe(pageServed ? votePolicy(ORIGIN) : SITE_POLICY);
      expect(response.headers.get("X-Robots-Tag"), path).toBe("noindex, nofollow");
      expect(response.headers.get("X-Content-Type-Options"), path).toBe("nosniff");
      expect(response.headers.get("Referrer-Policy"), path).toBe("no-referrer");
      // A page, and any other answer, is never stored.
      expect(response.headers.get("Cache-Control"), path).toBe("no-store");
    }
    expect((await call("/", { session })).headers.get("Cache-Control")).toBe("no-store");
    expect((await call("/settings", { session })).headers.get("Cache-Control")).toBe("no-store");
    expect((await call("/20200101-1", { session })).headers.get("Cache-Control")).toBe("no-store");
    expect((await call("/")).headers.get("Cache-Control")).toBe("no-store");
    expect(SITE_POLICY).toMatch(/^sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; /);
    expect(SITE_POLICY).not.toContain("allow-same-origin");
    expect(SITE_POLICY).toContain("connect-src 'none'");
  });

  it("serves a stored page only as HTML or SVG, whatever type its row names", async () => {
    const { session } = await signIn("ana@example.com");
    const db = bound.TENANT_DB.getByName("alpha");
    await db.query(UPSERT, ["/evil.js", "alert(document.cookie)", "text/javascript", "2026-11-20T06:00:00+00:00"]);
    await db.query(UPSERT, ["/favicon.svg", "<svg/>", "image/svg+xml", "2026-11-20T06:00:00+00:00"]);

    expect((await call("/evil.js", { session })).status).toBe(404);
    expect((await call("/favicon.svg", { session })).headers.get("Content-Type")).toBe("image/svg+xml");
  });
});

describe("the sign-in mail", () => {
  it("carries the token in the link's fragment, on the hosted domain, and the legal pages' links", () => {
    const mail = signInMail({ to: "ana@example.com", domain: DOMAIN, token: "T".repeat(43) });

    expect(mail.text.split("\n\n")).toEqual([
      "Open this link to sign in to your cyris digest:",
      `https://${DOMAIN}/login/confirm#${"T".repeat(43)}`,
      "The link works once, within 15 minutes. If you did not ask for it, you can ignore this mail.",
      `To sign in again later, ask for a new link at https://${DOMAIN}/login`,
      `Privacy policy: https://${DOMAIN}/privacy\nTerms of service: https://${DOMAIN}/terms`,
    ]);
  });

  it("carries the help page's and the legal pages' links in the operator's invitation, each answering 200", async () => {
    const invited = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });
    const mail = bound.MAIL.sent.at(-1);

    expect(invited.status).toBe(200);
    expect(mail.to).toBe("cy@example.com");
    expect(mail.replyTo).toBe("support@readcyris.com");
    for (const path of ["/help", "/privacy", "/terms"]) {
      expect(mail.text).toContain(`https://${DOMAIN}${path}`);
      expect(mail.html).toContain(`href="https://${DOMAIN}${path}"`);
      expect((await call(path)).status).toBe(200);
    }
  });

  it("words the operator's invitation as one, from both invite routes, and a reader's own ask as before", async () => {
    await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });
    await call("/hosted/invite", { method: "POST", operator: true, body: { email: "dee@example.com" } });
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    const [tenantInvite, addressInvite, asked] = bound.MAIL.sent;

    for (const mail of [tenantInvite, addressInvite]) {
      expect(mail.subject).toBe("Your invitation to the cyris hosted beta");
      expect(mail.text).not.toContain("did not ask");
      expect(mail.html).not.toContain("did not ask");
    }
    expect(asked.subject).toBe("Your cyris sign-in link");
    expect(asked.text).toContain("If you did not ask for it, you can ignore this mail.");
  });

  it("says in an invitation who it is from, what cyris and the beta are, how long the link works and where to get another", () => {
    const mail = signInMail({ to: "dee@example.com", domain: DOMAIN, token: "T".repeat(43), invitation: true });

    expect(mail).toMatchObject({ to: "dee@example.com", replyTo: LEGAL.contacts.support, subject: "Your invitation to the cyris hosted beta" });
    expect(mail.text.split("\n\n")).toEqual([
      "You are invited to the cyris hosted beta",
      "cyris reads the newsletters and feeds you give it and makes a digest of them at the hours you choose, its summaries " +
        "written by an AI model. Your votes on its stories teach it what you want more and less of.",
      "The beta is free. The service is still being built, so during the beta it may be unstable, and features may be " +
        "added, changed or removed.",
      "Open this link to sign in:",
      `https://${DOMAIN}/login/confirm#${"T".repeat(43)}`,
      `The link works once, within 3 days. After that, ask for a new one at https://${DOMAIN}/login with the address this mail was sent to.`,
      `Help: https://${DOMAIN}/help\nPrivacy policy: https://${DOMAIN}/privacy\nTerms of service: https://${DOMAIN}/terms`,
    ]);
    expect(SIGN_IN_TTL_MS).toBe(15 * 60_000);
    expect(INVITE_TTL_MS).toBe(3 * 24 * 60 * 60_000);
  });

  it("sends a text part and an HTML part, the HTML saying each line of the text and its link a button", () => {
    for (const invitation of [false, true]) {
      const mail = signInMail({ to: "ana@example.com", domain: DOMAIN, token: "T".repeat(43), invitation });
      const link = `https://${DOMAIN}/login/confirm#${"T".repeat(43)}`;

      expect(typeof mail.text).toBe("string");
      expect(mail.html).toMatch(/^<!doctype html><html lang="en">/);
      expect(mail.html).toContain(`<title>${mail.subject}</title>`);
      // Every line of the text part is the HTML's words, a footer line its link's words and URL.
      const words = mail.html.replace(/<style>[^<]*<\/style>/, "").replace(/<[^>]+>/g, "");
      for (const line of mail.text.split(/\n+/)) {
        const [, label, url] = /^(Help|Privacy policy|Terms of service): (\S+)$/.exec(line) ?? [];
        if (label) expect(mail.html).toMatch(new RegExp(`<a href="${url}" class="m-dim" style="[^"]*">${label}</a>`));
        else expect(words, line).toContain(line);
      }
      expect(mail.html).toMatch(new RegExp(`<a href="${link}" class="m-button" style="[^"]*">Sign in to cyris</a>`));
    }
  });

  it("draws its layout in inline styles, recolours alone under the dark scheme, and loads nothing", () => {
    for (const invitation of [false, true]) {
      const { html } = signInMail({ to: "ana@example.com", domain: DOMAIN, token: "T".repeat(43), next: "/settings", invitation });
      const style = /<style>([^<]*)<\/style>/.exec(html)[1];

      expect(html.match(/<style>/g)).toHaveLength(1);
      expect(style.replace(/@media \(prefers-color-scheme: dark\)\{[^]*\}$/, "")).toBe(":root{color-scheme:light dark}");
      for (const [, rules] of style.matchAll(/\.m-[\w-]+\{([^}]*)\}/g)) {
        for (const rule of rules.split(";")) expect(rule).toMatch(/^(background-color|border-color|border-left-color|border-top-color|color):[^;]+ !important$/);
      }
      expect(html).toContain('<meta name="color-scheme" content="light dark">');
      expect(html).toContain("max-width:640px");
      expect(html).not.toMatch(/<(img|script|link|iframe|object|embed|video|audio|source|form)\b/i);
      expect(html).not.toMatch(/\bsrc=|url\(|@import|srcset/i);
      for (const [url] of html.matchAll(/(?:https?:)?\/\/[^\s"'<>)]+/g)) expect(url).toMatch(new RegExp(`^https://${DOMAIN}/`));
      for (const [, href] of html.matchAll(/href="([^"]*)"/g)) expect(href).toMatch(new RegExp(`^https://${DOMAIN}/`));
    }
  });

  it("escapes every value it puts in the HTML", () => {
    const domain = 'x.example/"><b>&';
    for (const invitation of [false, true]) {
      const { html } = signInMail({ to: "ana@example.com", domain, token: '"<i>&', invitation });

      expect(html).not.toContain("<b>");
      expect(html).not.toContain("<i>");
      expect(html).not.toContain('/">');
      expect(html).toContain(`https://x.example/&quot;&gt;&lt;b&gt;&amp;/login/confirm#&quot;&lt;i&gt;&amp;`);
    }
  });

  it("words both mails from the Traditional Chinese catalog when it is asked to", () => {
    for (const invitation of [false, true]) {
      const link = `https://${DOMAIN}/login/confirm#${"T".repeat(43)}`;
      const mail = signInMessage({ link, domain: DOMAIN, invitation, tag: "zh-Hant" });

      expect(mail.html).toMatch(/^<!doctype html><html lang="zh-Hant">/);
      expect(mail.subject).toBe(invitation ? "你受邀加入 cyris 託管服務的測試版" : "你的 cyris 登入連結");
      expect(mail.text).toContain(link);
      expect(mail.text).toContain(invitation ? "3 天" : "15 分鐘");
      expect(mail.text.includes("不用理會")).toBe(!invitation);
    }
  });

  it("is not sent, and says why, when the Worker lacks the binding, the sender or the domain", async () => {
    const issue = vi.fn(async () => ({ tenant: "alpha" }));
    const mail = { send: vi.fn() };

    for (const [deps, missing] of [
      [{ mail: undefined, from: SENDER, domain: DOMAIN }, "MAIL binding"],
      [{ mail, from: "", domain: DOMAIN }, "CYRIS_HOSTED_MAIL_FROM"],
      [{ mail, from: SENDER, domain: undefined }, "CYRIS_STORE_HOSTED_READER_HOST"],
    ]) {
      expect((await createSignIn({ issue, ...deps })("ana@example.com")).error).toContain(missing);
    }
    expect(issue).not.toHaveBeenCalled();
    expect(mail.send).not.toHaveBeenCalled();
  });

  it("names only the binding's error code when a send fails, never the address or the token", async () => {
    const lines = [];
    vi.spyOn(console, "error").mockImplementation((...args) => lines.push(args.join(" ")));
    let sent;
    const mail = {
      send: async (message) => {
        sent = message;
        throw Object.assign(new Error(`refused ${message.to}`), { code: "E_RECIPIENT_NOT_ALLOWED" });
      },
    };

    const answer = await createSignIn({ issue: async () => ({ tenant: "alpha" }), mail, from: SENDER, domain: DOMAIN })("ana@example.com");

    expect(answer).toEqual({ error: "the sign-in mail was not sent: E_RECIPIENT_NOT_ALLOWED" });
    expect(lines).toEqual(["sign-in mail not sent: E_RECIPIENT_NOT_ALLOWED"]);
    expect(lines.join("")).not.toContain(linkToken(sent));
  });
});

// A mail that was not sent reaches the operator through alertOperator (ADR-0035), once, by kind and
// tenant, and the route answers exactly as it did before.
describe("the operator's alert for a mail that was not sent", () => {
  const WEBHOOK = "https://discord.com/api/webhooks/1/operator-token";
  let posts;
  let attempted;

  // The Access certs still answer; the webhook records each post, and answers `answer`.
  beforeEach(() => {
    posts = [];
    attempted = [];
    mailAlertThrottle.reset();
    env[OPERATOR_WEBHOOK] = WEBHOOK;
    const certs = globalThis.fetch;
    vi.stubGlobal("fetch", async (url, init) => {
      if (url !== WEBHOOK) return certs(url, init);
      posts.push(JSON.parse(init.body).content);
      return new Response(null, { status: 204 });
    });
    vi.spyOn(console, "log").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    env.MAIL = {
      async send(message) {
        attempted.push(message);
        throw Object.assign(new Error(`refused ${message.to}`), { code: "E_RECIPIENT_NOT_ALLOWED" });
      },
    };
  });

  // What no alert may carry: the address, the link, its token, the code of the binding.
  const leaks = (content) => [...attempted.flatMap((mail) => [mail.to, linkToken(mail), /https:\/\/\S+/.exec(mail.text)?.[0]]), "E_RECIPIENT"].filter((secret) => content.includes(secret));

  it("is posted once for a /login whose send fails, and /login answers as it does for a mail that goes", async () => {
    const unlisted = await call("/login", { method: "POST", form: { email: "stranger@example.com" } });
    expect(posts).toEqual([]);

    const failed = await call("/login", { method: "POST", form: { email: "ana@example.com" } });

    expect([failed.status, await failed.text()]).toEqual([unlisted.status, await unlisted.clone().text()]);
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain(`[alpha] ${WORDING.mail_failed}`);
    expect(posts[0]).toContain(WORDING.mail_kinds.sign_in);
    expect(leaks(posts[0])).toEqual([]);
  });

  it("is posted once, under the no-tenant label, for a /login that finds no mail config, with the same answer", async () => {
    delete env.CYRIS_HOSTED_MAIL_FROM;

    const answered = await call("/login", { method: "POST", form: { email: "ana@example.com" } });

    expect(answered.status).toBe(200);
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain(`[${WORDING.mail_no_tenant}] ${WORDING.mail_failed}`);
    expect(posts[0]).toContain(WORDING.mail_causes.unset);
    expect(posts[0]).not.toContain("[null]");
    expect(attempted).toEqual([]);
  });

  it("is posted once a window for a burst of /login posts that find no mail config, and again after it", async () => {
    delete env.CYRIS_HOSTED_MAIL_FROM;
    const burst = async () => {
      for (const email of ["ana@example.com", "stranger@example.com", "ana@example.com", "bea@example.com", "x@example.net"]) {
        expect((await call("/login", { method: "POST", form: { email } })).status).toBe(200);
      }
    };

    await burst();
    expect(posts).toHaveLength(1);
    vi.setSystemTime(new Date(Date.now() + MAIL_ALERT_WINDOW_MS - 1000));
    await burst();
    expect(posts).toHaveLength(1);
    vi.setSystemTime(new Date(Date.now() + 1000));
    await burst();

    expect(posts).toHaveLength(2);
    expect(posts[1]).toContain(`[${WORDING.mail_no_tenant}] ${WORDING.mail_failed}`);
  });

  it("posts a failing send of another tenant or kind inside the window, each once", async () => {
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    await call("/login", { method: "POST", form: { email: "bea@example.com" } });
    await call("/hosted/tenants/alpha/invite", { method: "POST", operator: true, body: { email: "ana@example.com" } });
    await call("/hosted/tenants/alpha/invite", { method: "POST", operator: true, body: { email: "ana@example.com" } });

    expect(posts.map((post) => /^\[(\w+)\]/.exec(post)[1])).toEqual(["alpha", "bravo", "alpha"]);
  });

  it("is posted for no mail that goes and none the registry declines to issue", async () => {
    env.MAIL = bound.MAIL;

    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    await call("/login", { method: "POST", form: { email: "stranger@example.com" } });
    await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });

    expect(bound.MAIL.sent).toHaveLength(2);
    expect(posts).toEqual([]);
  });

  it("is posted once for a tenant's invite that fails, which still answers 502 with the mail's error", async () => {
    const invited = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });

    expect(invited.status).toBe(502);
    expect((await invited.json()).mail).toEqual({ error: "the sign-in mail was not sent: E_RECIPIENT_NOT_ALLOWED" });
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain(`[charlie] ${WORDING.mail_failed}`);
    expect(posts[0]).toContain(WORDING.mail_kinds.invitation);
    expect(leaks(posts[0])).toEqual([]);
  });

  it("is posted under the no-tenant label for an address invited with no tenant, which answers 502", async () => {
    const invited = await call("/hosted/invite", { method: "POST", operator: true, body: { email: "dee@example.com" } });

    expect(invited.status).toBe(502);
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain(`[${WORDING.mail_no_tenant}] ${WORDING.mail_failed}`);
    expect(posts[0]).not.toContain("[null]");
    expect(leaks(posts[0])).toEqual([]);
  });

  it("never changes an answer or throws when the webhook is down or unset", async () => {
    const certs = globalThis.fetch;
    vi.stubGlobal("fetch", async (url, init) => {
      if (url === WEBHOOK) throw new Error(`down: ${WEBHOOK}`);
      return certs(url, init);
    });
    const down = await call("/hosted/tenants/charlie/invite", { method: "POST", operator: true, body: { email: "cy@example.com" } });
    delete env[OPERATOR_WEBHOOK];
    const unset = await call("/login", { method: "POST", form: { email: "ana@example.com" } });

    expect(down.status).toBe(502);
    expect(unset.status).toBe(200);
  });
});

describe("the operator's list of readers who have not signed in", () => {
  const set = (email, date) => bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec("UPDATE members SET last_sign_in_on = ? WHERE email = ?", date, email);
  const audits = () => rows("audit_log").filter((row) => row.path === "/hosted/inactive");

  it("lists the addresses past inactive_months and within the reminder's days of it, with tenant and date, and writes an audit row first", async () => {
    // The clock stands at 2026-11-20: ana is past a year, bea is 20 days from it.
    set("ana@example.com", "2025-11-19");
    set("bea@example.com", "2025-12-10");

    const listed = await call("/hosted/inactive", { operator: true });

    expect(listed.status).toBe(200);
    expect(await listed.json()).toEqual([
      { email: "ana@example.com", tenant_id: "alpha", last_sign_in_on: "2025-11-19", counted_from: "2025-11-19", due_on: "2026-11-19", stage: "overdue" },
      { email: "bea@example.com", tenant_id: "bravo", last_sign_in_on: "2025-12-10", counted_from: "2025-12-10", due_on: "2026-12-10", stage: "reminder" },
    ]);
    expect(audits()).toEqual([
      expect.objectContaining({ identity: OPERATOR, tenant_id: null, from_tenant_id: null, method: "GET", path: "/hosted/inactive", sql: null }),
    ]);
  });

  it("lists no one who signed in lately, changes no row, and refuses a POST", async () => {
    const before = JSON.stringify([rows("members"), rows("sessions"), rows("invites")]);

    const listed = await call("/hosted/inactive", { operator: true });

    expect(await listed.json()).toEqual([]);
    expect(JSON.stringify([rows("members"), rows("sessions"), rows("invites")])).toBe(before);
    expect((await call("/hosted/inactive", { method: "POST", operator: true })).status).toBe(405);
  });

  it("is the operator's alone: a request with no Access token, or from a reader's host, gets nothing", async () => {
    expect((await call("/hosted/inactive")).status).toBe(403);
    const onReaderHost = await worker.fetch(new Request(`${ORIGIN}/hosted/inactive`), env, ctx);
    expect(onReaderHost.status).toBe(404);
    expect(audits()).toEqual([]);
  });
});
