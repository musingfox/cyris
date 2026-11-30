// The operator's audit log (hosted_audit.js, ADR-0056): one row in the registry for each request
// an operator's identity makes to a route that reads or changes tenant data. Here the registry's
// own record, list and retention, the statement shape a /query is recorded as, and the hosted
// Worker's entry, hosted.js, over the real registry and tenant databases. The router's choke point,
// per route family, is in hosted.test.js.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { env } from "cloudflare:workers";
import { SignJWT, exportJWK, generateKeyPair } from "jose";
import worker from "../src/hosted.js";
import { AUDIT_DAY_MS, AUDIT_KEPT_DAYS, statementShape } from "../src/hosted_audit.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { HOSTS, originFor } from "./hosts.js";
import { namespace, registryNamespace, registryObject } from "./sql_storage.js";

const AT = new Date("2026-11-30T06:00:00Z");
const STAMP = "2026-11-30T06:00:00+00:00";
const later = (ms) => new Date(AT.getTime() + ms);
const ACCESS = { identity: "owner@example.com", tenant: "alpha", method: "GET", path: "/hosted/tenants/alpha/report", sql: null };

describe("a /query's statement as the audit log records it", () => {
  it("keeps the statement's tables, columns and verbs, and none of its values", () => {
    expect(statementShape("SELECT url, title FROM articles WHERE url = 'https://reader.example/a' AND score > 0.7 LIMIT 10")).toBe(
      "SELECT url, title FROM articles WHERE url = '?' AND score > ? LIMIT ?",
    );
    expect(statementShape("DELETE FROM votes WHERE email = 'ana@example.com'; DELETE FROM sources WHERE id IN (3, 4)")).toBe(
      "DELETE FROM votes WHERE email = '?'; DELETE FROM sources WHERE id IN (?, ?)",
    );
    // A doubled quote stays inside its string; an identifier keeps its name, digits and quotes.
    expect(statementShape(`UPDATE "settings" SET value = 'it''s ana@example.com' WHERE key = 'k2' AND t1.n = 1e3`)).toBe(
      `UPDATE "settings" SET value = '?' WHERE key = '?' AND t1.n = ?`,
    );
    // A blob, a hex number, a comment and an unclosed string hold values too.
    expect(statementShape("INSERT INTO x VALUES (X'616e61', 0x1F) -- ana@example.com\n/* ana */")).toBe("INSERT INTO x VALUES (X'?', ?)  \n ");
    expect(statementShape("SELECT * FROM members WHERE email = 'ana@example.com")).toBe("SELECT * FROM members WHERE email = '?'");
  });
});

describe("the registry's audit log", () => {
  it("records an access and lists a tenant's own and the deployment's, oldest first, never another tenant's", () => {
    const registry = registryObject();
    const query = { ...ACCESS, method: "POST", path: "/hosted/tenants/alpha/query", sql: "SELECT ? FROM articles" };

    expect(registry.recordAccess(ACCESS, { now: AT })).toEqual({ recorded: 1 });
    registry.recordAccess({ ...ACCESS, tenant: "bravo", path: "/hosted/tenants/bravo/report" }, { now: later(1000) });
    registry.recordAccess({ ...ACCESS, tenant: null, path: "/hosted/spend?month=2026-11" }, { now: later(2000) });
    registry.recordAccess(query, { now: later(3000) });

    expect(registry.audit("alpha")).toEqual({
      tenant: "alpha",
      kept_days: AUDIT_KEPT_DAYS,
      accesses: [
        { id: 1, at: STAMP, identity: "owner@example.com", tenant_id: "alpha", method: "GET", path: "/hosted/tenants/alpha/report", sql: null },
        { id: 3, at: "2026-11-30T06:00:02+00:00", identity: "owner@example.com", tenant_id: null, method: "GET", path: "/hosted/spend?month=2026-11", sql: null },
        { id: 4, at: "2026-11-30T06:00:03+00:00", identity: "owner@example.com", tenant_id: "alpha", method: "POST", path: "/hosted/tenants/alpha/query", sql: "SELECT ? FROM articles" },
      ],
    });
    expect(registry.audit("bravo").accesses.map((row) => row.id)).toEqual([2, 3]);
    // A tenant the registry no longer holds keeps its history.
    expect(registry.audit("gone").accesses.map((row) => row.id)).toEqual([3]);
  });

  it(`keeps a record ${AUDIT_KEPT_DAYS} days, and a later write clears only what is older`, () => {
    const registry = registryObject();
    registry.recordAccess(ACCESS, { now: AT });
    registry.recordAccess(ACCESS, { now: later(1000) });

    registry.recordAccess(ACCESS, { now: later(AUDIT_KEPT_DAYS * AUDIT_DAY_MS) });
    expect(registry.audit("alpha").accesses.map((row) => row.id)).toEqual([1, 2, 3]);

    registry.recordAccess(ACCESS, { now: later(AUDIT_KEPT_DAYS * AUDIT_DAY_MS + 1000) });
    expect(registry.audit("alpha").accesses.map((row) => row.id)).toEqual([2, 3, 4]);
  });

  it("never gives a cleared record's id to a new one", () => {
    const registry = registryObject();
    registry.recordAccess(ACCESS, { now: AT });

    expect(registry.recordAccess(ACCESS, { now: later((AUDIT_KEPT_DAYS + 1) * AUDIT_DAY_MS) })).toEqual({ recorded: 2 });
    expect(registry.audit("alpha").accesses.map((row) => row.id)).toEqual([2]);
  });

  it("refuses a record with no identity, method or path, writing nothing", () => {
    const registry = registryObject();
    for (const missing of ["identity", "method", "path"]) {
      for (const value of [undefined, "", 7]) {
        expect(registry.recordAccess({ ...ACCESS, [missing]: value }, { now: AT }).refused, `${missing}=${value}`).toBeTruthy();
      }
    }
    expect(registry.recordAccess({ ...ACCESS, tenant: 7 }, { now: AT }).refused).toBeTruthy();
    expect(registry.recordAccess({ ...ACCESS, sql: 7 }, { now: AT }).refused).toBeTruthy();

    expect(registry.audit("alpha").accesses).toEqual([]);
  });

  // Append-only by construction: the registry's one write to the log adds a row, and its one
  // delete is the retention's, by age alone; no other statement names the table.
  it("has no statement that changes a record, and deletes only by age", () => {
    const lines = ["../src/tenant_registry.js", "../src/hosted_audit.js"].flatMap((file) =>
      readFileSync(new URL(file, import.meta.url), "utf8")
        .split("\n")
        .map((line) => line.trim())
        .filter((line) => line.includes("audit_log") && !line.startsWith("//")),
    );
    const writes = lines.map((line) => line.match(/\b(INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER)\b[^"`]*/i)?.[0]).filter(Boolean);

    expect(lines.length).toBeGreaterThan(writes.length);
    expect(writes).toEqual([
      "INSERT INTO audit_log (at, identity, tenant_id, method, path, sql) VALUES (?, ?, ?, ?, ?, ?)",
      "DELETE FROM audit_log WHERE at < ?",
    ]);
  });
});

describe("the hosted Worker's audit log, over the registry", () => {
  const TEAM = "audit-team.example";
  const OPERATOR = "operator-token.access";
  const AUD = "AUD-AUDIT";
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
      CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.${TEAM}`,
      CYRIS_ACCESS_AUD: AUD,
      CYRIS_HOSTED_OPERATORS: `${OPERATOR},owner@example.com`,
      ...HOSTS,
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    for (const key of Object.keys(env)) delete env[key];
  });

  const signIn = (claims) =>
    new SignJWT(claims)
      .setProtectedHeader({ alg: "RS256", kid: "k1" })
      .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
      .setAudience(AUD)
      .setIssuedAt()
      .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
      .sign(privateKey);
  const operator = async (method, path, { body, claims = { common_name: OPERATOR } } = {}) =>
    worker.fetch(
      new Request(`${originFor(path)}${path}`, {
        method,
        headers: { "Cf-Access-Jwt-Assertion": await signIn(claims) },
        body: body === undefined ? undefined : JSON.stringify(body),
      }),
    );
  const log = async (tenant) => (await tenantRegistry(env).audit(tenant)).accesses;

  it("records who reached a tenant, and lists it to the operator on its own route", async () => {
    await operator("POST", "/hosted/tenants/alpha/register");
    await operator("POST", "/hosted/tenants/alpha/query", {
      body: { sql: "SELECT count(*) AS n FROM sqlite_master WHERE name = 'ana@example.com'", params: ["secret"] },
      claims: { email: "Owner@Example.com" },
    });

    const listed = await operator("GET", "/hosted/tenants/alpha/audit");

    expect(listed.status).toBe(200);
    const answer = await listed.json();
    expect(answer).toMatchObject({ tenant: "alpha", kept_days: AUDIT_KEPT_DAYS });
    expect(answer.accesses.map(({ identity, tenant_id, method, path, sql }) => ({ identity, tenant_id, method, path, sql }))).toEqual([
      { identity: OPERATOR, tenant_id: "alpha", method: "POST", path: "/hosted/tenants/alpha/register", sql: null },
      {
        identity: "owner@example.com",
        tenant_id: "alpha",
        method: "POST",
        path: "/hosted/tenants/alpha/query",
        sql: "SELECT count(*) AS n FROM sqlite_master WHERE name = '?'",
      },
      // Reading the log is an access too.
      { identity: OPERATOR, tenant_id: "alpha", method: "GET", path: "/hosted/tenants/alpha/audit", sql: null },
    ]);
    expect(JSON.stringify(answer)).not.toMatch(/ana@example|secret/);
  });

  it("is out of /query's reach: a tenant's SQL runs on the tenant's own object, never the registry", async () => {
    await operator("POST", "/hosted/tenants/alpha/register");
    const before = await log("alpha");

    const deleted = await operator("POST", "/hosted/tenants/alpha/query", { body: { sql: "DELETE FROM audit_log", params: [] } });
    const dropped = await operator("POST", "/hosted/tenants/alpha/query", { body: { sql: "DROP TABLE audit_log", params: [] } });
    const read = await operator("POST", "/hosted/tenants/alpha/query", {
      body: { sql: "SELECT name FROM sqlite_master WHERE name = ?", params: ["audit_log"] },
    });

    expect([deleted.status, dropped.status, read.status]).toEqual([400, 400, 200]);
    expect((await deleted.json()).errors[0].message).toMatch(/no such table: audit_log/);
    expect((await read.json()).rows).toEqual([]);
    expect((await log("alpha")).slice(0, before.length)).toEqual(before);
    expect(await log("alpha")).toHaveLength(before.length + 3);
  });

  it("is listed for a tenant the registry does not hold, and the list route changes nothing", async () => {
    const listed = await operator("GET", "/hosted/tenants/gone/audit");
    const posted = await operator("POST", "/hosted/tenants/gone/audit");

    expect(listed.status).toBe(200);
    expect((await listed.json()).accesses.map((row) => row.path)).toEqual(["/hosted/tenants/gone/audit"]);
    expect(posted.status).toBe(405);
    expect(await tenantRegistry(env).tenant("gone")).toBeNull();
    expect(bound.TENANT_DB.gets).toEqual([]);
  });

  it("records nothing for a sign-in the operator list does not name", async () => {
    await operator("POST", "/hosted/tenants/alpha/register");
    const before = await log("alpha");

    const refused = await operator("GET", "/hosted/tenants/alpha/report", { claims: { email: "reader@example.com" } });

    expect(refused.status).toBe(403);
    expect(await log("alpha")).toEqual(before);
  });
});
