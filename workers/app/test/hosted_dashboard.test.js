// The operator's dashboard (hosted_dashboard.js), through the hosted Worker's entry over the real
// registry. Its audit record and the refusals every operator route shares are also in
// hosted.test.js.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { env } from "cloudflare:workers";
import { SignJWT, exportJWK, generateKeyPair } from "jose";
import worker from "../src/hosted.js";
import TEXT from "../src/hosted_dashboard.json";
import { tenantRegistry } from "../src/tenant_registry.js";
import { HOSTS, originFor } from "./hosts.js";
import { namespace, registryNamespace } from "./sql_storage.js";

const PATH = "/hosted/dashboard";
const OPERATOR = "operator-token.access";
const AUD = "AUD-DASHBOARD";
let bound;
let privateKey;

beforeEach(async () => {
  const keys = await generateKeyPair("RS256");
  privateKey = keys.privateKey;
  const jwk = { ...(await exportJWK(keys.publicKey)), kid: "k1", alg: "RS256", use: "sig" };
  vi.stubGlobal("fetch", async () => Response.json({ keys: [jwk] }));
  bound = { TENANT_DB: namespace(), TENANT_RUN: { getByName: () => ({ startRun: async () => ({ started: true }) }) } };
  bound.REGISTRY = registryNamespace(bound);
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.dashboard-team.example`,
    CYRIS_ACCESS_AUD: AUD,
    CYRIS_HOSTED_OPERATORS: OPERATOR,
    ...HOSTS,
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  for (const key of Object.keys(env)) delete env[key];
});

const jwt = (claims) =>
  new SignJWT(claims)
    .setProtectedHeader({ alg: "RS256", kid: "k1" })
    .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
    .setAudience(AUD)
    .setIssuedAt()
    .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
    .sign(privateKey);
const ask = async ({ method = "GET", claims = { common_name: OPERATOR } } = {}) =>
  worker.fetch(
    new Request(`${originFor(PATH)}${PATH}`, {
      method,
      headers: claims ? { "Cf-Access-Jwt-Assertion": await jwt(claims) } : {},
    }),
  );
const accesses = async () => (await tenantRegistry(env).audit("alpha")).accesses;

// The part of the page under the section headed `name`, up to the next section.
const section = (html, name) => html.split("<section").find((part) => part.includes(`>${name} (`));
// One run row as the queue writes it, its times as given.
const addRun = (tenant, { state, started = null, ended = null, outcome = null, date = "2026-12-08", queued = started }) =>
  bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec(
    "INSERT INTO runs (tenant_id, period, date, origin, state, queued_at, started_at, ended_at, outcome) VALUES (?, 'morning', ?, 'tick', ?, ?, ?, ?, ?)",
    tenant,
    date,
    state,
    queued ?? "2000-01-01T00:00:00+00:00",
    started,
    ended,
    outcome,
  );
// One reader of `tenant`, as a sign-in writes it.
const addMember = (tenant, email) =>
  bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec(
    "INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, '2026-12-01T00:00:00+00:00')",
    email,
    tenant,
  );
// A stamp in this UTC month, which the page totals.
const thisMonth = (time) => `${new Date().toISOString().slice(0, 7)}-01T${time}+00:00`;
// The month's totals, each label with its value.
const totals = (html) => Object.fromEntries([...html.matchAll(/<dt class="label">(.*?)<\/dt><dd class="heading">(.*?)<\/dd>/g)].map((m) => [m[1], m[2]]));
// The text of each body row's cells in a section.
const cells = (html) =>
  [...html.split("<tbody>")[1].matchAll(/<tr>(.*?)<\/tr>/g)].map(([, row]) => [...row.matchAll(/<td[^>]*>(.*?)<\/td>/g)].map((m) => m[1]));

describe("the operator's dashboard", () => {
  it("lists every tenant with its schedule, newest run and month's spend, the pending invitations and the waitlist", async () => {
    const registry = tenantRegistry(env);
    await registry.register("alpha");
    await registry.register("bravo", { status: "paused" });
    await registry.setSchedule("alpha", { times: ["07:00"], timeZone: "Asia/Taipei" });
    await registry.setBudget("alpha", "4");
    await registry.addSpend("alpha", { report_id: "a".repeat(32), llm_usd: 0.1, embedding_usd: 0.023 });
    await registry.queueRun("alpha", { period: "morning", date: "2026-12-08", origin: "tick" });
    await registry.inviteAddress("invited@example.com");
    await registry.joinWaitlist({ email: "waiting@example.com", note: "newsletters", language: "en" });
    addMember("alpha", "zed@example.com");
    addMember("alpha", "<amy>@example.com");

    const response = await ask();
    const html = await response.text();

    expect(response.status).toBe(200);
    expect(cells(section(html, "Tenants"))).toEqual([
      ["alpha", "&lt;amy&gt;@example.com, zed@example.com", "active", "07:00", "Asia/Taipei", "2026-12-08 morning", "queued", "—"],
      ["bravo", "—", "paused", "—", "—", "—", "—", "—"],
    ]);
    expect(cells(section(html, "Usage by tenant"))).toEqual([
      ["alpha", "$0.123 / $4.00", "$0.100 / $0.023 / $0.000", "0 / 0 / 0", "0", "0:00:00"],
      ["bravo", "$0.000 / $2.25", "$0.000 / $0.000 / $0.000", "0 / 0 / 0", "0", "0:00:00"],
    ]);
    expect(cells(section(html, "Pending invitations")).map(([email]) => email)).toEqual(["invited@example.com"]);
    expect(cells(section(html, "Waitlist")).map((row) => row.slice(0, 3))).toEqual([["waiting@example.com", "newsletters", "en"]]);
    // The registry alone: no tenant's database is opened.
    expect(bound.TENANT_DB.gets).toEqual([]);
  });

  it("totals this month's spend, tokens, runs and container time, and estimates the containers' cost", async () => {
    const registry = tenantRegistry(env);
    await registry.register("alpha");
    await registry.register("bravo");
    await registry.addSpend("alpha", { report_id: "a".repeat(32), llm_usd: 1, embedding_usd: 0.2, clef_usd: 0.03, input_tokens: 68000, output_tokens: 20000 });
    await registry.addSpend("bravo", { report_id: "b".repeat(32), llm_usd: 0.5, input_tokens: 393, output_tokens: 52, unpriced_tokens: 7 });
    // Another month's run is not this month's.
    addRun("alpha", { state: "done", started: "2000-01-01T00:00:00+00:00", ended: "2000-01-01T09:00:00+00:00", date: "2000-01-01" });
    addRun("alpha", { state: "done", started: thisMonth("00:00:00"), ended: thisMonth("10:00:00"), date: "2026-12-06" });
    addRun("bravo", { state: "done", started: thisMonth("00:00:00"), ended: thisMonth("08:00:00") });
    // A run still going counts as a run and adds no time; one never started is neither.
    addRun("alpha", { state: "running", started: thisMonth("11:00:00"), date: "2026-12-07" });
    addRun("alpha", { state: "queued" });

    const html = await (await ask()).text();

    const rates = TEXT.container_rates;
    const perSecond = rates.memory_gib * rates.memory_usd_per_gib_second + rates.disk_gb * rates.disk_usd_per_gb_second;
    expect(totals(html)).toEqual({
      "AI cost": "$1.730",
      LLM: "$1.500",
      Embedding: "$0.200",
      Clef: "$0.030",
      "Input tokens": "68,393",
      "Output tokens": "20,052",
      "Unpriced tokens": "7",
      Runs: "3",
      "Container hours": "18.00",
      "Container cost (estimate)": `$${(18 * 3600 * perSecond).toFixed(3)}`,
    });
    expect(html).toContain(TEXT.totals.note);
    expect(cells(section(html, "Tenants")).map((row) => [row[0], row[7]])).toEqual([
      ["alpha", "—"],
      ["bravo", "8:00:00"],
    ]);
    expect(cells(section(html, "Usage by tenant")).map((row) => [row[0], ...row.slice(2)])).toEqual([
      ["alpha", "$1.000 / $0.200 / $0.030", "68,000 / 20,000 / 0", "2", "10:00:00"],
      ["bravo", "$0.500 / $0.000 / $0.000", "393 / 52 / 7", "1", "8:00:00"],
    ]);
  });

  it("marks a newest run that failed, by a sign and a bar as well as colour, and gives no length to one still going", async () => {
    const registry = tenantRegistry(env);
    for (const id of ["alpha", "bravo", "carol"]) await registry.register(id);
    addRun("alpha", { state: "failed", started: thisMonth("00:00:00"), ended: thisMonth("00:03:05"), outcome: "exit 1: <boom>" });
    addRun("bravo", { state: "running", started: thisMonth("00:00:00") });
    addRun("carol", { state: "done", started: thisMonth("00:00:00"), ended: thisMonth("00:06:00"), outcome: "exit 0" });

    const html = await (await ask()).text();

    expect(cells(section(html, "Tenants")).map((row) => row.slice(6, 8))).toEqual([
      [`<div class="notice err">${TEXT.failure_mark} failed: exit 1: &lt;boom&gt;</div>`, "0:03:05"],
      ["running", "—"],
      ["done: exit 0", "0:06:00"],
    ]);
  });

  // The rates are for one instance type, so a deployment on another needs others.
  it("prices the instance type the hosted Worker deploys", () => {
    const config = readFileSync(new URL("../../../wrangler.hosted.toml", import.meta.url), "utf8");
    expect(config).toContain(`instance_type = "${TEXT.container_rates.instance_type}"`);
  });

  it("says so for a section with nothing in it", async () => {
    const html = await (await ask()).text();

    for (const name of ["Tenants", "Pending invitations", "Waitlist"]) expect(cells(section(html, name))).toEqual([["None."]]);
  });

  it("escapes what outsiders wrote", async () => {
    await tenantRegistry(env).joinWaitlist({ email: "o'brien&co@example.com", note: '<script>alert("x")</script>' });

    const html = await (await ask()).text();

    expect(html).not.toContain("<script");
    expect(html).toContain("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;");
    expect(html).toContain("o&#39;brien&amp;co@example.com");
  });

  it("is a page no cache keeps and that may run no script", async () => {
    const response = await ask();

    expect(response.headers.get("Content-Type")).toBe("text/html; charset=utf-8");
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    const policy = response.headers.get("Content-Security-Policy");
    expect(policy).toContain("default-src 'none'");
    expect(policy).not.toContain("script-src");
    // The one style block, allowed by its hash.
    const [, style] = /<style>([\s\S]*)<\/style>/.exec(await response.text());
    const hash = Buffer.from(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(style))).toString("base64");
    expect(policy).toContain(`style-src 'sha256-${hash}'`);
  });

  it("records the access before it reads anything, and reads nothing when it cannot", async () => {
    await tenantRegistry(env).register("alpha");
    const order = [];
    const real = bound.REGISTRY.getByName("cyris:registry");
    let failing = false;
    env.REGISTRY = {
      getByName: () =>
        new Proxy(real, {
          get: (target, name) =>
            (...args) => {
              order.push(name);
              if (failing && name === "recordAccess") throw new Error("registry down");
              return target[name](...args);
            },
        }),
    };

    expect((await ask()).status).toBe(200);
    expect(order).toEqual(["recordAccess", "overview"]);

    order.length = 0;
    failing = true;
    expect((await ask()).status).toBe(503);
    expect(order).toEqual(["recordAccess"]);

    env.REGISTRY = bound.REGISTRY;
    expect((await accesses()).map(({ identity, tenant_id, method, path }) => [identity, tenant_id, method, path])).toEqual([
      [OPERATOR, null, "GET", PATH],
    ]);
  });

  it("refuses a request with no Access sign-in, or one the operator list does not name", async () => {
    await tenantRegistry(env).joinWaitlist({ email: "waiting@example.com" });

    for (const claims of [null, { email: "reader@example.com" }]) {
      const response = await ask({ claims });
      expect(response.status).toBe(403);
      expect(await response.text()).not.toContain("waiting@example.com");
    }
    expect(await accesses()).toEqual([]);
  });

  it("takes GET alone", async () => {
    for (const method of ["POST", "PUT", "DELETE", "HEAD"]) expect((await ask({ method })).status, method).toBe(405);
  });
});

// The registry's own overview at a fixed moment, which the series are measured from.
const NOW = new Date("2026-12-10T12:00:00Z");
const registryDo = () => bound.REGISTRY.getByName("cyris:registry");
const stampAt = (ms) => `${new Date(ms).toISOString().slice(0, 19)}+00:00`;
// A run that started at `start`, ran `seconds` (none: still going) and had waited `wait` seconds before.
const addTimedRun = (tenant, { state = "done", start, seconds = null, wait = 0 }) =>
  addRun(tenant, {
    state,
    started: start,
    ended: seconds === null ? null : stampAt(Date.parse(start) + seconds * 1000),
    queued: stampAt(Date.parse(start) - wait * 1000),
  });
const sql = () => registryDo().ctx.storage.sql;
// One tile row of the section headed `name`, each label with its value.
const kpis = (html, name) =>
  Object.fromEntries(
    [...html.split("<section").find((part) => part.includes(`>${name}</h2>`)).matchAll(/<dt class="label kpi">(.*?)<\/dt><dd class="heading kpi">(.*?)<\/dd>/g)].map((m) => [m[1], m[2]]),
  );
const charts = (html) => [...html.matchAll(/<svg [^>]*>[\s\S]*?<\/svg>/g)].map(([svg]) => svg);

describe("the operator's dashboard series", () => {
  it("has the 30 UTC days ending today, oldest first, with the days nothing ran zero-filled", async () => {
    await tenantRegistry(env).register("alpha");

    const { daily } = await registryDo().overview({ now: NOW });

    expect(daily).toHaveLength(30);
    expect(daily[0].date).toBe("2026-11-11");
    expect(daily[29].date).toBe("2026-12-10");
    expect(daily.map((day) => day.date)).toEqual([...daily.map((day) => day.date)].sort());
    expect(new Set(daily.map((day) => day.date)).size).toBe(30);
    for (const day of daily) {
      expect(day).toEqual({ date: day.date, runs: 0, failed: 0, seconds_p50: null, seconds_p95: null, wait_p50: null });
    }
  });

  it("puts a run on the UTC day it started, and leaves out a run never started and one before the window", async () => {
    const registry = tenantRegistry(env);
    await registry.register("alpha");
    addTimedRun("alpha", { start: "2026-11-10T23:59:59+00:00", seconds: 10 });
    addTimedRun("alpha", { start: "2026-11-11T00:00:00+00:00", seconds: 10 });
    addTimedRun("alpha", { start: "2026-12-09T23:59:59+00:00", seconds: 10 });
    addTimedRun("alpha", { start: "2026-12-10T00:00:00+00:00", seconds: 10 });
    addRun("alpha", { state: "queued" });
    addRun("alpha", { state: "failed", outcome: "exit 1: never started" });

    const { daily } = await registryDo().overview({ now: NOW });

    expect(daily.filter((day) => day.runs).map((day) => [day.date, day.runs])).toEqual([
      ["2026-11-11", 1],
      ["2026-12-09", 1],
      ["2026-12-10", 1],
    ]);
    expect(daily.reduce((sum, day) => sum + day.failed, 0)).toBe(0);
  });

  it("counts failed runs, and takes length and wait percentiles by nearest rank", async () => {
    await tenantRegistry(env).register("alpha");
    // Five finished runs, the last failed, and one still going whose wait counts and length does not.
    [60, 120, 180, 240].forEach((seconds, i) => addTimedRun("alpha", { start: `2026-12-08T0${i}:00:00+00:00`, seconds, wait: 10 * (i + 1) }));
    addTimedRun("alpha", { state: "failed", start: "2026-12-08T05:00:00+00:00", seconds: 300, wait: 50 });
    addTimedRun("alpha", { state: "running", start: "2026-12-08T06:00:00+00:00", wait: 5 });
    // A run the queue gave up on has ended too.
    addTimedRun("alpha", { state: "lost", start: "2026-12-09T23:59:59+00:00", seconds: 90 });

    const { daily } = await registryDo().overview({ now: NOW });

    expect(daily.find((day) => day.date === "2026-12-08")).toEqual({
      date: "2026-12-08",
      runs: 6,
      failed: 1,
      seconds_p50: 180,
      seconds_p95: 300,
      wait_p50: 20,
    });
    expect(daily.find((day) => day.date === "2026-12-09")).toEqual({
      date: "2026-12-09",
      runs: 1,
      failed: 0,
      seconds_p50: 90,
      seconds_p95: 90,
      wait_p50: 0,
    });
  });

  it("takes the whole window's run health over every run in it", async () => {
    await tenantRegistry(env).register("alpha");
    addTimedRun("alpha", { start: "2026-11-10T23:59:59+00:00", seconds: 1000 });
    addTimedRun("alpha", { start: "2026-11-11T00:00:00+00:00", seconds: 30 });
    [60, 120, 180, 240].forEach((seconds, i) => addTimedRun("alpha", { start: `2026-12-08T0${i}:00:00+00:00`, seconds, wait: 10 * (i + 1) }));
    addTimedRun("alpha", { state: "failed", start: "2026-12-08T05:00:00+00:00", seconds: 300, wait: 50 });
    addTimedRun("alpha", { state: "running", start: "2026-12-08T06:00:00+00:00", wait: 5 });
    addTimedRun("alpha", { state: "lost", start: "2026-12-09T23:59:59+00:00", seconds: 90 });
    addTimedRun("alpha", { start: "2026-12-10T00:00:00+00:00", seconds: 15, wait: 100 });

    const { window } = await registryDo().overview({ now: NOW });

    expect(window).toEqual({ runs: 9, failed: 1, seconds_p50: 90, seconds_p95: 300, wait_p50: 20 });
  });

  it("counts tenants by status, readers, the addresses holding a live session, pending invitations and the waitlist", async () => {
    const registry = tenantRegistry(env);
    await registry.register("alpha");
    await registry.register("bravo", { status: "paused" });
    await registry.register("carol");
    for (const [tenant, email] of [["alpha", "a@example.com"], ["bravo", "b@example.com"], ["carol", "c@example.com"]]) {
      await registry.invite(tenant, email);
    }
    await registry.inviteAddress("pending@example.com");
    await registry.joinWaitlist({ email: "w1@example.com" });
    await registry.joinWaitlist({ email: "w2@example.com" });
    const session = (email, expires) =>
      sql().exec(
        "INSERT INTO sessions (token_hash, tenant_id, email, created_at, expires_at) VALUES (?, 'x', ?, '2026-12-01T00:00:00+00:00', ?)",
        crypto.randomUUID(),
        email,
        stampAt(expires),
      );
    // A session is live until its expiry; one that ends at now is not, and an address with two
    // live ones counts once.
    const now = NOW.getTime();
    session("a@example.com", now + 1000);
    session("a@example.com", now + 86_400_000);
    session("b@example.com", now + 1000);
    session("c@example.com", now);
    session("d@example.com", now - 1000);

    const { users } = await registryDo().overview({ now: NOW });

    expect(users).toEqual({
      tenants_by_status: { active: 2, paused: 1 },
      readers: 3,
      live_sessions: 2,
      pending_invites: 1,
      waitlist: 2,
    });
  });

  it("sums the 6 UTC months ending with this one over every tenant, zero where none was spent", async () => {
    const registry = tenantRegistry(env);
    await registry.register("alpha");
    await registry.register("bravo");
    const row = (tenant, month, cost, llm, embedding, clef) =>
      sql().exec(
        "INSERT INTO spend_rollup (tenant_id, month, cost_usd, llm_usd, embedding_usd, clef_usd, runs, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, '2026-12-10T00:00:00+00:00')",
        tenant, month, cost, llm, embedding, clef,
      );
    row("alpha", "2026-12", 3, 2, 0.5, 0.5);
    row("bravo", "2026-12", 1, 1, 0, 0);
    row("alpha", "2026-10", 0.25, 0.25, 0, 0);
    row("alpha", "2026-06", 9, 9, 0, 0);

    const { months } = await registryDo().overview({ now: NOW });

    const zero = { cost_usd: 0, llm_usd: 0, embedding_usd: 0, clef_usd: 0 };
    expect(months).toEqual([
      { month: "2026-07", ...zero },
      { month: "2026-08", ...zero },
      { month: "2026-09", ...zero },
      { month: "2026-10", cost_usd: 0.25, llm_usd: 0.25, embedding_usd: 0, clef_usd: 0 },
      { month: "2026-11", ...zero },
      { month: "2026-12", cost_usd: 4, llm_usd: 3, embedding_usd: 0.5, clef_usd: 0.5 },
    ]);
    const { months: crossing } = await registryDo().overview({ now: new Date("2027-02-15T00:00:00Z") });
    expect(crossing.map(({ month }) => month)).toEqual(["2026-09", "2026-10", "2026-11", "2026-12", "2027-01", "2027-02"]);
  });

  it("shows 30-day health, user counts and three charts, each an image with a label saying what it plots", async () => {
    const registry = tenantRegistry(env);
    await registry.register("alpha");
    await registry.register("bravo", { status: "paused" });
    await registry.invite("alpha", "a@example.com");
    await registry.inviteAddress("pending@example.com");
    await registry.joinWaitlist({ email: "w@example.com" });
    await registry.addSpend("alpha", { report_id: "a".repeat(32), llm_usd: 1.5 });
    const start = Date.now() - 60_000;
    addTimedRun("alpha", { start: stampAt(start), seconds: 60 });
    addTimedRun("alpha", { start: stampAt(start), seconds: 120 });
    addTimedRun("alpha", { state: "failed", start: stampAt(start), seconds: 600 });

    const html = await (await ask()).text();

    expect(html.indexOf(TEXT.health.name.replace("{days}", "30"))).toBeLessThan(html.indexOf(">This month<"));
    expect(kpis(html, "Health (last 30 days)")).toEqual({
      "Run success rate": "66.7%",
      "Failed runs": "1",
      "Run length p50": "0:02:00",
      "Run length p95": "0:10:00",
      "Queue wait p50": "0:00:00",
    });
    expect(kpis(html, "Users")).toEqual({
      "Tenants active": "1",
      "Tenants paused": "1",
      Readers: "1",
      "Readers with a live session": "0",
      "Invitations pending": "1",
      Waitlist: "1",
    });
    const drawn = charts(html);
    expect(drawn).toHaveLength(3);
    for (const svg of drawn) {
      expect(svg).toMatch(/ role="img"/);
      expect(svg).toMatch(/ aria-label="[^"{}]{20,}"/);
    }
    expect(drawn[0]).toContain('class="bar-fail"');
    expect(drawn[2]).toContain("$1.500");
  });

  it("draws empty charts, not an error, with no runs or spend", async () => {
    const response = await ask();
    const html = await response.text();

    expect(response.status).toBe(200);
    expect(charts(html)).toHaveLength(3);
    expect(kpis(html, "Health (last 30 days)")["Run success rate"]).toBe("—");
    expect(kpis(html, "Users").Readers).toBe("0");
  });

  it("keeps its policy with the charts in: no script, no style attribute", async () => {
    await tenantRegistry(env).register("alpha");
    addTimedRun("alpha", { start: stampAt(Date.now() - 60_000), seconds: 60 });
    const response = await ask();
    const html = await response.text();

    expect(html).not.toMatch(/<script|\sstyle=/);
    const [, style] = /<style>([\s\S]*)<\/style>/.exec(html);
    const hash = Buffer.from(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(style))).toString("base64");
    expect(response.headers.get("Content-Security-Policy")).toBe(
      `default-src 'none'; style-src 'sha256-${hash}'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'`,
    );
  });
});

// The Worker's traffic panel, read from Cloudflare's GraphQL Analytics (cf_analytics.js) with a
// stubbed fetch: the one call the page makes beyond the registry's.
const GRAPHQL = "https://api.cloudflare.com/client/v4/graphql";
const TRAFFIC_ENV = { CLOUDFLARE_ACCOUNT_ID: "acct-1", CLOUDFLARE_ANALYTICS_TOKEN: "cf-analytics-SECRET", CYRIS_HOSTED_WORKER_NAME: "cyris-hosted" };
const today = () => new Date().toISOString().slice(0, 10);
const yesterday = () => new Date(Date.now() - 86_400_000).toISOString().slice(0, 10);
const analytics = () => ({
  data: {
    viewer: {
      accounts: [
        {
          traffic: [
            { dimensions: { date: yesterday() }, sum: { requests: 900, errors: 2 }, quantiles: { wallTimeP50: 10000, wallTimeP95: 100000, wallTimeP99: 300000 } },
            { dimensions: { date: today() }, sum: { requests: 100, errors: 1 }, quantiles: { wallTimeP50: 20000, wallTimeP95: 60000, wallTimeP99: 120000 } },
          ],
          errors5xx: [{ dimensions: { date: yesterday() }, sum: { requests: 30 } }],
          cron: [
            { dimensions: { status: "success" }, sum: { requests: 23 } },
            { dimensions: { status: "exceededCpu" }, sum: { requests: 1 } },
          ],
          window: [{ sum: { requests: 1000 }, quantiles: { wallTimeP50: 12000, wallTimeP95: 90000, wallTimeP99: 310000 } }],
        },
      ],
    },
  },
});
// Answers the Analytics query as `answer` says, and everything else (Access's keys) as the suite's
// fetch does; the Analytics requests it was asked are returned.
function stubAnalytics(answer = () => Response.json(analytics())) {
  const access = globalThis.fetch;
  const asked = [];
  vi.stubGlobal("fetch", async (url, init) => {
    if (String(url) !== GRAPHQL) return access(url, init);
    asked.push({ url: String(url), init });
    return answer();
  });
  return asked;
}
const trafficSection = (html) => html.split("<section").find((part) => part.includes(">Traffic (last 30 days)</h2>"));

describe("the operator's dashboard traffic", () => {
  it("shows the Worker's requests, 5xx rate, exceptions and wall time over the window, with two charts", async () => {
    Object.assign(env, TRAFFIC_ENV);
    const asked = stubAnalytics();

    const html = await (await ask()).text();

    expect(asked).toHaveLength(1);
    expect(asked[0].init.headers.authorization).toBe("Bearer cf-analytics-SECRET");
    expect(JSON.parse(asked[0].init.body).variables).toMatchObject({ a: "acct-1", s: "cyris-hosted" });
    expect(kpis(html, "Traffic (last 30 days)")).toEqual({
      Requests: "1,000",
      "5xx rate": "3.0%",
      Exceptions: "3",
      "Wall time p50": "12 ms",
      "Wall time p95": "90 ms",
      "Wall time p99": "310 ms",
      "Cron runs": "24",
      "Cron runs failed": "1",
    });
    const drawn = charts(html);
    expect(drawn).toHaveLength(5);
    const requests = drawn.find((svg) => /aria-label="[^"]*requests/.test(svg));
    const latency = drawn.find((svg) => /aria-label="[^"]*wall time/.test(svg));
    for (const svg of [requests, latency]) {
      expect(svg).toMatch(/ role="img"/);
      expect(svg).toMatch(/ aria-label="[^"{}]{20,}"/);
    }
    expect(requests).toContain('class="bar-fail"');
    expect(requests).toContain("30 5xx");
    expect(latency).toContain("100 ms");
    // The registry's panels are where they were.
    expect(kpis(html, "Health (last 30 days)")["Run success rate"]).toBe("—");
  });

  it("says why it has no traffic, and the rest of the page renders, with no token set", async () => {
    const asked = stubAnalytics();

    const response = await ask();
    const html = await response.text();

    expect(response.status).toBe(200);
    expect(asked).toEqual([]);
    expect(trafficSection(html)).toContain("Traffic is not available: CLOUDFLARE_ANALYTICS_TOKEN is not set");
    expect(charts(html)).toHaveLength(3);
    expect(kpis(html, "Users").Readers).toBe("0");
  });

  it("says why when Cloudflare refuses, escaped, and the page is still a 200", async () => {
    Object.assign(env, TRAFFIC_ENV);
    stubAnalytics(() => Response.json({ errors: [{ message: "<img src=x onerror=alert(1)> denied" }] }, { status: 403 }));

    const response = await ask();
    const html = await response.text();

    expect(response.status).toBe(200);
    expect(trafficSection(html)).toContain("HTTP 403: &lt;img src=x onerror=alert(1)&gt; denied");
    expect(html).not.toContain("<img src=x");
    expect(html).not.toContain("cf-analytics-SECRET");
    expect(charts(html)).toHaveLength(3);
  });

  it("keeps the same policy with the panel in, and no script or style attribute", async () => {
    Object.assign(env, TRAFFIC_ENV);
    stubAnalytics();
    const response = await ask();
    const html = await response.text();

    expect(charts(html)).toHaveLength(5);
    expect(html).not.toMatch(/<script|\sstyle=/);
    const [, style] = /<style>([\s\S]*)<\/style>/.exec(html);
    const hash = Buffer.from(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(style))).toString("base64");
    expect(response.headers.get("Content-Security-Policy")).toBe(
      `default-src 'none'; style-src 'sha256-${hash}'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'`,
    );
  });

  it("asks Cloudflare nothing when the access cannot be recorded", async () => {
    Object.assign(env, TRAFFIC_ENV);
    const asked = stubAnalytics();
    const real = bound.REGISTRY.getByName("cyris:registry");
    env.REGISTRY = {
      getByName: () =>
        new Proxy(real, {
          get: (target, name) => (...args) => {
            if (name === "recordAccess") throw new Error("registry down");
            return target[name](...args);
          },
        }),
    };

    expect((await ask()).status).toBe(503);
    expect(asked).toEqual([]);
  });
});
