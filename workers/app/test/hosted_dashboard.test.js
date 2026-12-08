// The operator's dashboard (hosted_dashboard.js), through the hosted Worker's entry over the real
// registry. Its audit record and the refusals every operator route shares are also in
// hosted.test.js.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { env } from "cloudflare:workers";
import { SignJWT, exportJWK, generateKeyPair } from "jose";
import worker from "../src/hosted.js";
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
      ["alpha", "active", "07:00", "Asia/Taipei", "2026-12-08 morning", "queued", "$0.123 / $4.00"],
      ["bravo", "paused", "—", "—", "—", "—", "$0.000 / $2.25"],
    ]);
    expect(cells(section(html, "Pending invitations")).map(([email]) => email)).toEqual(["invited@example.com"]);
    expect(cells(section(html, "Waitlist")).map((row) => row.slice(0, 3))).toEqual([["waiting@example.com", "newsletters", "en"]]);
    // The registry alone: no tenant's database is opened.
    expect(bound.TENANT_DB.gets).toEqual([]);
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
