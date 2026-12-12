import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import worker from "../src/hosted.js";
import { MCP_TOKEN_PREFIX, isMcpToken } from "../src/hosted_mcp.js";
import { seedTenant } from "../src/hosted_seed.js";
import { translator } from "../src/hosted_settings.js";
import { FORM_TOKEN_HEADER, SESSION_COOKIE, formToken, tokenHash } from "../src/hosted_session.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// A signed-in reader's own MCP token, from the settings page's Account category (ADR-0067), through
// hosted.js itself over the real registry and tenant objects; only the Email Service binding and the
// runtime's waitUntil are stand-ins.
const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const API = "/api/account/mcp";
const SAME_ORIGIN = { Origin: ORIGIN };
const t = translator("en");

let bound;
let ctx;
let logged;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-05T06:00:00Z"));
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
  logged = [];
  for (const level of ["log", "info", "warn", "error", "debug"]) {
    vi.spyOn(console, level).mockImplementation((...args) => logged.push(args));
  }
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
    CYRIS_ACCESS_AUD: "AUD-MCP-TOKENS",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN,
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

// A request from the settings page: with a session, a write carries that session's form token, as
// the page sends it, unless `headers` names one of its own.
async function call(path, { method = "GET", session, headers = {}, body, raw } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  if (session && method !== "GET" && method !== "HEAD" && !sent.has(FORM_TOKEN_HEADER)) sent.set(FORM_TOKEN_HEADER, await formToken(session));
  let payload = raw;
  if (body !== undefined) {
    sent.set("Content-Type", "application/json");
    payload = JSON.stringify(body);
  }
  const host = path.startsWith("/hosted/") ? OPERATOR_DOMAIN : DOMAIN;
  const response = await worker.fetch(new Request(`https://${host}${path}`, { method, headers: sent, body: payload }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

async function signIn(email) {
  const form = { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" };
  await call("/login", { method: "POST", headers: form, raw: new URLSearchParams({ email }).toString() });
  const token = /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text)[1];
  const confirmed = await call("/login/confirm", { method: "POST", headers: form, raw: new URLSearchParams({ token }).toString() });
  return new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(confirmed.headers.get("Set-Cookie"))[1];
}

const create = (session, body = { replace: false }, headers = SAME_ORIGIN) => call(API, { method: "POST", session, headers, body });
const revoke = (session, headers = SAME_ORIGIN) => call(API, { method: "DELETE", session, headers });
const held = async (session) => (await (await call(API, { session })).json()).token;
const tokenRows = () => bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec("SELECT * FROM mcp_tokens ORDER BY tenant_id").toArray();
const setStatus = (tenant, status) =>
  bound.REGISTRY.getByName("cyris:registry").ctx.storage.sql.exec("UPDATE tenants SET status = ? WHERE id = ?", status, tenant);

// The MCP endpoint's answer to `token`: 200 for a token that opens its tenant, 401 for any other.
async function opens(token) {
  const response = await worker.fetch(
    new Request(`${ORIGIN}/mcp`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", "MCP-Protocol-Version": "2025-11-25" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list" }),
    }),
    env,
    ctx,
  );
  return response.status;
}

describe("the reader's own MCP token", () => {
  // A body sent slowly holds the request open past the check of its session.
  it.each([
    ["signs out of all devices", async (session) => expect((await call("/api/account/sign-out", { method: "POST", session, headers: SAME_ORIGIN, body: {} })).status).toBe(200)],
    ["is replaced by another", async () => {
      await tenantRegistry(env).revoke("alpha", "ana@example.com");
      await tenantRegistry(env).invite("alpha", "cleo@example.com");
    }],
  ])("is not made by a request still open when its reader %s", async (_, end) => {
    const session = await signIn("ana@example.com");
    await create(session);
    const before = tokenRows().map((row) => row.token_hash);
    const slow = new ReadableStream({
      async pull(controller) {
        await end(session);
        controller.enqueue(new TextEncoder().encode(JSON.stringify({ replace: true })));
        controller.close();
      },
    }, { highWaterMark: 0 });
    const headers = { ...SAME_ORIGIN, "Content-Type": "application/json", Cookie: `${SESSION_COOKIE}=${session}`, [FORM_TOKEN_HEADER]: await formToken(session) };
    const response = await worker.fetch(new Request(ORIGIN + API, { method: "POST", headers, body: slow, duplex: "half" }), env, ctx);

    expect(response.status).toBe(401);
    expect(await response.json()).toEqual({ error: "sign in first" });
    // A sign-out leaves the key it had; neither ending leaves one this request made.
    expect(tokenRows().filter((row) => !before.includes(row.token_hash))).toEqual([]);
  });

  it("is made for the session's tenant, shown once with the line that connects Claude Code, and kept as its hash", async () => {
    const ana = await signIn("ana@example.com");
    expect(await held(ana)).toBeNull();

    const response = await create(ana);
    const answer = await response.json();

    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(answer).toMatchObject({ ok: true, replaced: 0, endpoint: `${ORIGIN}/mcp`, note: t("mcp_token.created") });
    expect(isMcpToken(answer.token)).toBe(true);
    expect(answer.command).toBe(`claude mcp add --transport http cyris ${ORIGIN}/mcp --header "Authorization: Bearer ${answer.token}"`);
    expect(tokenRows()).toEqual([{ tenant_id: "alpha", token_hash: await tokenHash(answer.token), created_at: answer.created_at, manages_sources: 1 }]);
    expect(await opens(answer.token)).toBe(200);
  });

  it("is in no later answer, page or log line: a reload shows only that one exists and when it was made", async () => {
    const ana = await signIn("ana@example.com");
    const { token, created_at } = await (await create(ana)).json();
    const secret = token.slice(MCP_TOKEN_PREFIX.length);

    const later = [];
    for (const path of [API, "/settings", "/api/settings", "/api/inbox"]) {
      const response = await call(path, { session: ana });
      later.push(JSON.stringify([...response.headers]) + (await response.text()));
    }

    expect(JSON.parse(later[0].slice(later[0].indexOf("{\"ok\"")))).toEqual({ ok: true, token: { created_at, manages_sources: true }, time_zone: "UTC", endpoint: `${ORIGIN}/mcp` });
    expect(later.filter((text) => text.includes(secret))).toEqual([]);
    expect(logged.filter((args) => JSON.stringify(args).includes(secret))).toEqual([]);
    expect(logged.some((args) => args[0] === "mcp token issued by its reader" && args[1].tenant === "alpha")).toBe(true);
  });

  it("is replaced only when the page asks to replace it, and the old one then stops at once", async () => {
    const ana = await signIn("ana@example.com");
    const first = (await (await create(ana)).json()).token;

    const unasked = await create(ana, { replace: false });
    const bodiless = await create(ana, {});
    expect([unasked.status, (await unasked.json()).error]).toEqual([409, t("mcp_token.refused_held")]);
    expect(bodiless.status).toBe(409);
    expect(await opens(first)).toBe(200);

    const replaced = await (await create(ana, { replace: true })).json();

    expect(replaced).toMatchObject({ ok: true, replaced: 1, note: t("mcp_token.replaced") });
    expect(await opens(first)).toBe(401);
    expect(await opens(replaced.token)).toBe(200);
    expect(tokenRows()).toHaveLength(1);
  });

  it("is revoked by the reader, after which it opens nothing and the page shows none", async () => {
    const ana = await signIn("ana@example.com");
    const { token } = await (await create(ana)).json();

    const answer = await (await revoke(ana)).json();
    const again = await (await revoke(ana)).json();

    expect(answer).toMatchObject({ ok: true, revoked: 1, token: null, note: t("mcp_token.revoked") });
    expect(again).toMatchObject({ ok: true, revoked: 0, note: t("mcp_token.none_held") });
    expect(await opens(token)).toBe(401);
    expect(await held(ana)).toBeNull();
  });

  it("reaches only the session's own tenant, whatever the request names", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");
    const alpha = (await (await create(ana)).json()).token;

    const named = await create(bea, { replace: true, tenant: "alpha" });
    const viaPath = await call(`/t/alpha${API}`, { method: "POST", session: bea, headers: SAME_ORIGIN, body: { replace: true } });
    const viaQuery = await call(`${API}?tenant=alpha`, { method: "DELETE", session: bea, headers: SAME_ORIGIN });

    expect(named.status).toBe(200);
    expect(viaPath.status).toBe(404);
    expect((await viaQuery.json()).revoked).toBe(1);
    expect(tokenRows().map((row) => row.tenant_id)).toEqual(["alpha"]);
    expect(await opens(alpha)).toBe(200);
    expect(await held(ana)).not.toBeNull();
    expect(await held(bea)).toBeNull();
  });

  it("refuses a write from another site, one without the page's form token, and one that is not the page's", async () => {
    const ana = await signIn("ana@example.com");
    const { token } = await (await create(ana)).json();

    for (const headers of [
      { Origin: "https://evil.example" },
      { Origin: "null" },
      { Origin: ORIGIN, "Sec-Fetch-Site": "cross-site" },
      {},
    ]) {
      const made = await create(ana, { replace: true }, headers);
      const gone = await revoke(ana, headers);
      expect([made.status, (await made.json()).reason]).toEqual([403, "cross_origin"]);
      expect([gone.status, (await gone.json()).reason]).toEqual([403, "cross_origin"]);
    }
    for (const form of ["", "0".repeat(64)]) {
      const made = await create(ana, { replace: true }, { ...SAME_ORIGIN, [FORM_TOKEN_HEADER]: form });
      const gone = await revoke(ana, { ...SAME_ORIGIN, [FORM_TOKEN_HEADER]: form });
      expect([made.status, (await made.json()).reason]).toEqual([403, "form_token"]);
      expect([gone.status, (await gone.json()).reason]).toEqual([403, "form_token"]);
    }

    expect(await opens(token)).toBe(200);
    expect(tokenRows()).toHaveLength(1);
  });

  it("answers no one signed out, as every settings route does, and writes nothing for them", async () => {
    const read = await call(API);
    expect([read.status, read.headers.get("Location"), await read.text()]).toEqual([302, "/login", ""]);
    for (const method of ["POST", "DELETE"]) {
      const response = await call(API, { method, headers: SAME_ORIGIN, body: method === "POST" ? { replace: true } : undefined });
      expect([response.status, await response.json()], method).toEqual([401, { error: "sign in first" }]);
    }
    expect(tokenRows()).toEqual([]);
  });

  it("is made only for an active tenant, though any tenant the page reaches may revoke its own", async () => {
    const ana = await signIn("ana@example.com");
    await tenantRegistry(env).issueMcpToken("alpha", "a".repeat(64));
    setStatus("alpha", "paused");

    const made = await create(ana, { replace: true });
    const status = await held(ana);
    const gone = await revoke(ana);

    expect([made.status, (await made.json()).error]).toEqual([409, t("mcp_token.refused_inactive")]);
    expect(status).not.toBeNull();
    expect((await gone.json()).revoked).toBe(1);
    expect(tokenRows()).toEqual([]);
  });

  it("is out of reach while the reader's deletion is pending, as every settings route is", async () => {
    const ana = await signIn("ana@example.com");
    const { token } = await (await create(ana)).json();
    setStatus("alpha", "pending_deletion");

    for (const method of ["GET", "POST", "DELETE"]) {
      const response = await call(API, { method, session: ana, headers: SAME_ORIGIN, body: method === "POST" ? { replace: true } : undefined });
      expect([response.status, (await response.json()).reason], method).toEqual([409, "deletion_pending"]);
    }
    expect(await opens(token)).toBe(401);
    expect(tokenRows()).toHaveLength(1);
  });

  it("is a field of the hosted page's AI tools category, which holds no token as served", async () => {
    const ana = await signIn("ana@example.com");
    await create(ana);

    const page = await (await call("/settings", { session: ana })).text();

    expect(page).toContain('id="mcp-field"');
    expect(page).not.toContain(MCP_TOKEN_PREFIX);
    for (const built of Object.values(BUILT.pages)) {
      const field = built.html.indexOf('id="mcp-field"');
      expect(field).toBeGreaterThan(built.html.indexOf('<section class="tab" data-tab="ai-tools"'));
      expect(field).toBeLessThan(built.html.indexOf('<section class="tab" data-tab="account"'));
    }
  });

  it("names the tenant's own zone with its time, so the page writes it there whichever answer comes first", async () => {
    await tenantRegistry(env).setSchedule("alpha", { times: ["07:00"], timeZone: "Asia/Taipei" });
    const ana = await signIn("ana@example.com");

    const made = await (await create(ana)).json();
    const read = await (await call(API, { session: ana })).json();
    const settings = await (await call("/api/settings", { session: ana })).json();

    expect([made.time_zone, read.time_zone]).toEqual(["Asia/Taipei", "Asia/Taipei"]);
    expect(read.time_zone).toBe(settings.values["general.timezone"]);
    // The page formats the time from the zone these answers carry, not from /api/settings' state,
    // which may not have arrived yet.
    const script = BUILT.files["/static/settings.js"].body;
    const field = script.slice(script.indexOf("if (agentTab) {"), script.indexOf("// Account (ADR-0061)"));
    expect(field).toContain("held = answer.token ?? null;");
    expect(field).toContain("held = {created_at: answer.created_at, manages_sources: true};");
    expect(field.match(/zone = answer\.time_zone \?\? zone;/g)).toHaveLength(2);
    expect(field).toContain("madeAt(held.created_at, zone)");
    expect(field).toContain("const where = tenantZone || browserZone()");
    expect(field).not.toContain("state.values");
  });

  it("is shown by a script that keeps it in no storage, and drops it from the page when the reader is done", () => {
    const script = BUILT.files["/static/settings.js"].body;

    expect(script).not.toMatch(/localStorage|sessionStorage|indexedDB|document\.cookie|history\.(push|replace)State\([^)]*token/);
    expect(script).toContain('post("/api/account/mcp", {replace})');
    expect(script).toContain('$("mcp-token").textContent = made?.token ?? "";');
    expect(script).toContain("made = null;");
  });
});
