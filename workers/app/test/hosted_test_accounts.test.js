// What a test reader's tenant is left out of, and when it is deleted (ADR-0129): the cap, the hosted
// tick, the daily check that issues came out, and the expiry. Through the Worker's own entry over
// real SQLite; only Access's certs, the feeds and the operator's webhook are a stub fetch, and the
// run's container a stand-in. The dashboard's figures, the issue mail and the first-issue page are
// held in their own files.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { env } from "cloudflare:workers";
import { SignJWT, exportJWK, generateKeyPair } from "jose";
import worker from "../src/hosted.js";
import { OPERATOR_WEBHOOK } from "../src/hosted_alerts.js";
import { checkIssues, ISSUE_CHECK_HOUR_UTC } from "../src/hosted_issues.js";
import { tokenHash } from "../src/hosted_session.js";
import { migrateTenant } from "../src/tenant_migrations.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const AUD = "AUD-TEST-ACCOUNTS";
const OPERATOR = "operator-token.access";
const HOOK = "https://discord.com/api/webhooks/1/operator";
// When every test account here is made: 07:00 UTC, an hour before the tenants' one digest hour.
const MADE = new Date("2026-12-02T07:00:00Z");
const DIGEST_HOUR = new Date("2026-12-02T08:00:00Z");
const MADE_STAMP = "2026-12-02T07:00:00+00:00";
const SECOND = 1000;
const MINUTE = 60 * SECOND;

let bound;
let privateKey;
let fetched;
let told;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(MADE);
  for (const method of ["log", "warn", "error"]) vi.spyOn(console, method).mockImplementation(() => {});
  const keys = await generateKeyPair("RS256");
  privateKey = keys.privateKey;
  const jwk = { ...(await exportJWK(keys.publicKey)), kid: "k1", alg: "RS256", use: "sig" };
  fetched = [];
  told = [];
  vi.stubGlobal("fetch", async (input, init = {}) => {
    const request = input instanceof Request ? input : new Request(input, init);
    if (request.url.endsWith("/cdn-cgi/access/certs")) return Response.json({ keys: [jwk] });
    if (request.url === HOOK) {
      told.push(JSON.parse(await request.text()).content);
      return new Response(null, { status: 204 });
    }
    fetched.push(request.url);
    return new Response('<?xml version="1.0"?><rss version="2.0"><channel><title>f</title></channel></rss>');
  });
  const objects = new Map();
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  bound = {
    TENANT_DB: namespace(),
    TENANT_RUN: { getByName: () => ({ startRun: async () => ({ started: true }) }) },
    BACKUP: { put: async (key, value) => objects.set(key, value), head: async (key) => (objects.has(key) ? { key } : null), list: async () => ({ objects: [] }) },
    MAIL,
    [OPERATOR_WEBHOOK]: HOOK,
  };
  bound.REGISTRY = registryNamespace(bound);
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.team.example`,
    CYRIS_ACCESS_AUD: AUD,
    CYRIS_HOSTED_OPERATORS: OPERATOR,
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  for (const key of Object.keys(env)) delete env[key];
});

const registry = () => tenantRegistry(env);
const sql = () => bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql;
const rows = (table) => sql().exec(`SELECT * FROM ${table}`).toArray();

// `tenant`'s object and schedule as the sign-in's setup leaves them, its one digest at 08:00 UTC and
// one RSS source.
async function setUp(tenant) {
  await registry().setSchedule(tenant, { times: ["08:00"], timeZone: "UTC", maxDigestTimes: 1 });
  const db = bound.TENANT_DB.getByName(tenant);
  db.query(SCHEMA_SQL);
  db.query(HOSTED_SCHEMA_SQL);
  migrateTenant(db.ctx.storage);
  db.query("INSERT INTO sources (name, url, type, config) VALUES (?, ?, 'rss', '{}')", [`${tenant} news`, `https://${tenant}.test/feed`]);
}

async function reader(id) {
  await registry().register(id);
  await registry().invite(id, `reader@${id}.example`);
  await setUp(id);
  return id;
}

// A test reader made and signed in to, as the operator's route and the link make one.
async function testReader() {
  const codeHash = crypto.randomUUID();
  const { email } = await registry().issueTestSignIn(codeHash);
  const { tenant } = await registry().redeemSignIn(codeHash, crypto.randomUUID());
  await setUp(tenant);
  return { email, tenant };
}

async function tick(when) {
  vi.setSystemTime(when);
  await worker.scheduled({ scheduledTime: when.getTime() });
}

const operator = async (path, { method = "GET", host = OPERATOR_DOMAIN, signedIn = true } = {}) => {
  const headers = {};
  if (signedIn) {
    headers["Cf-Access-Jwt-Assertion"] = await new SignJWT({ common_name: OPERATOR })
      .setProtectedHeader({ alg: "RS256", kid: "k1" })
      .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
      .setAudience(AUD)
      .setIssuedAt()
      .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
      .sign(privateKey);
  }
  return worker.fetch(new Request(`https://${host}${path}`, { method, headers }), env, { waitUntil: () => {} });
};

describe("the sign-up cap", () => {
  it("gives a test tenant no place under it, while the build check still counts the tenant", async () => {
    await reader("alpha");
    await reader("bravo");
    await testReader();
    await registry().setSignUpCap(3);

    expect(await registry().signUp()).toEqual({ cap: 3, tenants: 2, open: true, full: false });
    expect(await registry().issueSignIn("new@example.com", "code-new")).toMatchObject({ self_sign_up: true });
    expect(await (await operator("/hosted/build")).json()).toMatchObject({ tenants: 3 });
  });
});

describe("the hosted tick and a test tenant", () => {
  it("neither polls it nor queues its run, and does both for a reader's tenant", async () => {
    await reader("alpha");
    const { tenant } = await testReader();

    await tick(DIGEST_HOUR);

    expect(fetched).toEqual(["https://alpha.test/feed"]);
    expect(await registry().runs("alpha")).toHaveLength(1);
    expect(await registry().runs(tenant)).toEqual([]);
  });

  it("still queues a run started for it through the operator's run route", async () => {
    const { tenant } = await testReader();

    const answered = await operator(`/hosted/tenants/${tenant}/run?period=morning`, { method: "POST" });

    expect(answered.status).toBe(202);
    expect(await registry().runs(tenant)).toMatchObject([{ tenant_id: tenant, period: "morning", origin: "operator" }]);
  });

  it("raises no missing-issue alert for it, where a reader's tenant in the same state raises one", async () => {
    await reader("alpha");
    const { tenant } = await testReader();
    const check = new Date(`2026-12-04T0${ISSUE_CHECK_HOUR_UTC}:00:00Z`);

    const alerted = await checkIssues(env, { now: check });

    expect(alerted).toEqual(["alpha"]);
    expect(told).toHaveLength(1);
    expect(told[0]).not.toContain(tenant);
  });
});

describe("a test account's expiry", () => {
  // The day is written out, not read from the constant, so a change to the constant fails here.
  const DAY = 24 * 60 * 60 * 1000;
  const PAST = new Date(MADE.getTime() + DAY + SECOND);
  const SHORT = new Date(MADE.getTime() + DAY - MINUTE);

  it("keeps a day, and deletes a signed-in test tenant past it: audit record first, then the rows and its object", async () => {
    await reader("alpha");
    const { email, tenant } = await testReader();
    const object = bound.REGISTRY.getByName(REGISTRY_NAME);
    const deleteTenant = object.deleteTenant.bind(object);
    let recordedBefore;
    object.deleteTenant = (id, options) => {
      recordedBefore = object.audit(id).accesses;
      return deleteTenant(id, options);
    };

    await tick(SHORT);
    expect(await registry().tenant(tenant)).toMatchObject({ status: "active" });
    expect(Object.keys(await bound.TENANT_DB.getByName(tenant).tables())).not.toEqual([]);

    await tick(PAST);

    expect(recordedBefore).toMatchObject([{ method: "TICK", tenant_id: tenant, path: `/hosted/tenants/${tenant}/delete` }]);
    expect(await registry().tenant(tenant)).toMatchObject({ status: "deleted", erased_at: expect.any(String) });
    expect(await bound.TENANT_DB.getByName(tenant).tables()).toEqual({});
    expect(rows("members").map((row) => row.email)).toEqual(["reader@alpha.example"]);
    expect(rows("test_accounts")).toEqual([{ email, tenant_id: tenant, created_at: MADE_STAMP }]);
    expect(await registry().tenant("alpha")).toMatchObject({ status: "active" });
    expect(Object.keys(await bound.TENANT_DB.getByName("alpha").tables())).not.toEqual([]);
    expect(bound.MAIL.sent).toEqual([]);

    // Done: a later tick finds it no more.
    const audited = rows("audit_log").length;
    await tick(new Date(PAST.getTime() + 60 * MINUTE));
    expect(rows("audit_log")).toHaveLength(audited);
  });

  it("removes an address that never signed in, its invitation and its links, once past a day and not before", async () => {
    await registry().inviteAddress("invited@example.com");
    const { email } = await registry().issueTestSignIn(await tokenHash("unused"));
    const held = () => [rows("pending_members"), rows("invites"), rows("test_accounts")].map((table) => table.map((row) => row.email));

    await tick(SHORT);
    expect(held()).toEqual([["invited@example.com", email], [email], [email]]);

    await tick(PAST);

    expect(held()).toEqual([["invited@example.com"], [], []]);
    expect(bound.MAIL.sent).toEqual([]);
  });

  it("leaves a tenant with a running run for a later tick", async () => {
    const { tenant } = await testReader();
    vi.setSystemTime(PAST);
    await registry().queueRun(tenant, { period: "morning", date: "2026-12-03", origin: "operator" });
    await registry().alarm();

    await tick(PAST);

    expect(await registry().tenant(tenant)).toMatchObject({ status: "active" });
    expect(Object.keys(await bound.TENANT_DB.getByName(tenant).tables())).not.toEqual([]);

    await registry().runEnded(tenant, { exitCode: 0, reason: "exit", run: { id: (await registry().runs(tenant))[0].id, attempt: 1 } });
    await tick(new Date(PAST.getTime() + 60 * MINUTE));

    expect(await registry().tenant(tenant)).toMatchObject({ status: "deleted" });
  });

  it("goes on to the next account when one fails", async () => {
    const first = await testReader();
    vi.setSystemTime(new Date(MADE.getTime() + SECOND));
    const second = await testReader();
    const object = bound.REGISTRY.getByName(REGISTRY_NAME);
    const deleteTenant = object.deleteTenant.bind(object);
    object.deleteTenant = (id, options) => {
      if (id === first.tenant) throw new Error("SQLITE_BUSY");
      return deleteTenant(id, options);
    };

    await tick(new Date(PAST.getTime() + MINUTE));

    expect(await registry().tenant(first.tenant)).toMatchObject({ status: "active" });
    expect(await registry().tenant(second.tenant)).toMatchObject({ status: "deleted" });
  });
});

describe("GET /hosted/test-accounts", () => {
  const PATH = "/hosted/test-accounts";

  it("lists the test accounts oldest first, each with its tenant and status, and nothing else", async () => {
    await reader("alpha");
    const first = await testReader();
    vi.setSystemTime(new Date(MADE.getTime() + MINUTE));
    const second = await registry().issueTestSignIn("code-second");

    const answered = await operator(PATH);

    expect(answered.status).toBe(200);
    expect(await answered.json()).toStrictEqual([
      { email: first.email, tenant_id: first.tenant, created_at: MADE_STAMP, status: "active" },
      { email: second.email, tenant_id: null, created_at: "2026-12-02T07:01:00+00:00", status: null },
    ]);
    expect(rows("audit_log")).toEqual([]);
  });

  it("takes a GET alone, on the operator host and behind Access alone", async () => {
    const posted = await operator(PATH, { method: "POST" });
    const onReaderHost = await operator(PATH, { host: DOMAIN });
    const anonymous = await operator(PATH, { signedIn: false });

    expect([posted.status, onReaderHost.status, anonymous.status]).toEqual([405, 404, 403]);
  });
});
