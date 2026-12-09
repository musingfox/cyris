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
const addRun = (tenant, { state, started = null, ended = null, outcome = null, date = "2026-12-08" }) =>
  bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec(
    "INSERT INTO runs (tenant_id, period, date, origin, state, queued_at, started_at, ended_at, outcome) VALUES (?, 'morning', ?, 'tick', ?, ?, ?, ?, ?)",
    tenant,
    date,
    state,
    started ?? "2000-01-01T00:00:00+00:00",
    started,
    ended,
    outcome,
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

    const response = await ask();
    const html = await response.text();

    expect(response.status).toBe(200);
    expect(cells(section(html, "Tenants"))).toEqual([
      ["alpha", "active", "07:00", "Asia/Taipei", "2026-12-08 morning", "queued", "—"],
      ["bravo", "paused", "—", "—", "—", "—", "—"],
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
    expect(cells(section(html, "Tenants")).map((row) => [row[0], row[6]])).toEqual([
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

    expect(cells(section(html, "Tenants")).map((row) => row.slice(5, 7))).toEqual([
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
