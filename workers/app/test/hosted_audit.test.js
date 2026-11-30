// The operator's audit log (hosted_audit.js, ADR-0056): one row in the registry for each request
// an operator's identity makes to a route that reads or changes tenant data. Here the registry's
// own record, list and retention, the statement shape a /query is recorded as, and the hosted
// Worker's entry, hosted.js, over the real registry and tenant databases. The router's choke point,
// per route family, is in hosted.test.js.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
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

  it("masks a bare word a name cannot be, and a backslash-escaped quote's whole string", () => {
    for (const [sql, shape] of [
      // Not valid SQL, but recorded before SQLite parses it.
      ["SELECT * FROM members WHERE email = ana@example.com", "SELECT * FROM members WHERE email = ?"],
      // SQLite ends the string at \', so the rest of the name would stay outside it.
      ["SELECT * FROM members WHERE name = 'O\\'Brien'", "SELECT * FROM members WHERE name = '?'"],
      ["SELECT * FROM x WHERE p = C:\\Users\\ana", "SELECT * FROM x WHERE p = ?"],
      ["SELECT * FROM x WHERE name = 王小明", "SELECT * FROM x WHERE name = ?"],
      ["SELECT * FROM x WHERE n = 2fa1", "SELECT * FROM x WHERE n = ?"],
    ]) {
      expect(statementShape(sql), sql).toBe(shape);
    }
    // Names, qualified names, bound parameters and operators stay.
    expect(statementShape("SELECT t.url, count(*) FROM articles t WHERE t.score >= ?1 AND t.lane <> :lane OR @a = $b LIMIT ?")).toBe(
      "SELECT t.url, count(*) FROM articles t WHERE t.score >= ?1 AND t.lane <> :lane OR @a = $b LIMIT ?",
    );
  });

  it("keeps a quoted name only when it is shaped as a name, and masks any other quoted text as a value", () => {
    // Each quoting SQLite takes for a name: kept when its content is a name.
    expect(statementShape('SELECT "url", `title`, [score] FROM "articles"')).toBe('SELECT "url", `title`, [score] FROM "articles"');
    // SQLite reads a double-quoted text that names no column as a string, so it may hold a value.
    for (const [sql, shape] of [
      ['SELECT * FROM members WHERE email = "ana@example.com"', "SELECT * FROM members WHERE email = '?'"],
      ['SELECT * FROM members WHERE email = "ana@example.com', "SELECT * FROM members WHERE email = '?'"],
      ["SELECT * FROM members WHERE email = `ana@example.com`", "SELECT * FROM members WHERE email = '?'"],
      ["SELECT * FROM members WHERE email = `ana@example.com", "SELECT * FROM members WHERE email = '?'"],
      ["SELECT [ana secret", "SELECT '?'"],
      ["SELECT [ana secret] FROM x", "SELECT '?' FROM x"],
      ['SELECT "Ana Lee" AS n', "SELECT '?' AS n"],
      ['SELECT "say ""hi"" ana"', "SELECT '?'"],
      ['SELECT ""', "SELECT '?'"],
    ]) {
      expect(statementShape(sql), sql).toBe(shape);
    }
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
        { id: 1, at: STAMP, identity: "owner@example.com", tenant_id: "alpha", from_tenant_id: null, method: "GET", path: "/hosted/tenants/alpha/report", sql: null },
        { id: 3, at: "2026-11-30T06:00:02+00:00", identity: "owner@example.com", tenant_id: null, from_tenant_id: null, method: "GET", path: "/hosted/spend?month=2026-11", sql: null },
        { id: 4, at: "2026-11-30T06:00:03+00:00", identity: "owner@example.com", tenant_id: "alpha", from_tenant_id: null, method: "POST", path: "/hosted/tenants/alpha/query", sql: "SELECT ? FROM articles" },
      ],
    });
    expect(registry.audit("bravo").accesses.map((row) => row.id)).toEqual([2, 3]);
    // A tenant the registry no longer holds keeps its history.
    expect(registry.audit("gone").accesses.map((row) => row.id)).toEqual([3]);
  });

  it("lists a restore in the list of the tenant whose export it read, as well as the new id's", () => {
    const registry = registryObject();
    const restore = { ...ACCESS, tenant: "alpha-copy", from: "alpha", method: "POST", path: "/hosted/tenants/alpha-copy/restore?date=2026-11-29&from=alpha" };

    registry.recordAccess(restore, { now: AT });

    expect(registry.audit("alpha").accesses).toEqual([
      { id: 1, at: STAMP, identity: "owner@example.com", tenant_id: "alpha-copy", from_tenant_id: "alpha", method: "POST", path: restore.path, sql: null },
    ]);
    expect(registry.audit("alpha-copy").accesses.map((row) => row.id)).toEqual([1]);
    expect(registry.audit("bravo").accesses).toEqual([]);
    expect(registry.recordAccess({ ...restore, from: 7 }, { now: AT }).refused).toBeTruthy();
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
  // delete is the retention's, by age alone; no other Worker statement names the table, and the
  // only statements whose table is not written out are a restore into a tenant's empty object
  // and the registry's own column migration, which adds a column and changes no row.
  const SOURCES = new URL("../src/", import.meta.url);
  const sources = readdirSync(SOURCES)
    .filter((name) => name.endsWith(".js"))
    .map((name) => [name, readFileSync(new URL(name, SOURCES), "utf8")]);
  const code = (text) =>
    text
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line && !line.startsWith("//"));

  it("has no statement that changes a record, and deletes only by age", () => {
    const lines = sources.flatMap(([name, text]) => code(text).filter((line) => line.includes("audit_log")).map((line) => [name, line]));
    const writes = lines.map(([, line]) => line.match(/\b(INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER)\b[^"`]*/i)?.[0]).filter(Boolean);

    expect([...new Set(lines.map(([name]) => name))]).toEqual(["hosted_audit.js"]);
    expect(writes).toEqual([
      "INSERT INTO audit_log (at, identity, tenant_id, from_tenant_id, method, path, sql) VALUES (?, ?, ?, ?, ?, ?, ?)",
      "DELETE FROM audit_log WHERE at < ?",
    ]);
  });

  // The registry's SQL handle reaches these modules: its own and the ones it passes the handle to.
  it("runs no SQL a caller hands it, and never wipes its storage", () => {
    const registryCode = ["tenant_registry.js", "hosted_audit.js", "run_queue.js", "ai_budget.js"].map(
      (file) => sources.find(([name]) => name === file)[1],
    );
    // Each exec's statement: a string or template literal, or a module constant in capitals,
    // never a variable or parameter that could hold whatever SQL a caller passed.
    const firsts = registryCode.flatMap((text) => [...text.matchAll(/\.exec\(\s*([^,)\s]+)/g)].map((m) => m[1]));

    expect(firsts.length).toBeGreaterThan(40);
    expect(firsts.filter((first) => !/^(["'`]|[A-Z][A-Z0-9_]*$)/.test(first))).toEqual([]);
    expect(registryCode.filter((text) => /deleteAll/.test(text))).toEqual([]);
  });

  it("has no write to a table it names at run time, but a restore into a tenant and the registry's column migration", () => {
    const generic = /\b(INSERT(\s+OR\s+\w+)?\s+INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO|DROP\s+TABLE|ALTER\s+TABLE)\s*("\s*\+|'\s*\+|`?\s*\$\{)/i;
    const writes = sources.flatMap(([name, text]) => code(text).filter((line) => generic.test(line)).map((line) => [name, line.match(generic)[0]]));

    expect(writes).toEqual([
      ["sqlite_dump.js", "INSERT INTO ${"],
      ["tenant_registry.js", "ALTER TABLE ${"],
    ]);
    // The restore's writer is not the registry's: it imports only the dump's export.
    expect(sources.find(([name]) => name === "tenant_registry.js")[1]).toMatch(/^import \{ dumpObject \} from "\.\/sqlite_dump\.js";$/m);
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

  it("lists a restore to the tenant whose export it reads", async () => {
    await operator("POST", "/hosted/tenants/alpha/register");

    await operator("POST", "/hosted/tenants/alpha-copy/restore?date=2026-11-29&from=alpha");

    const listed = await (await operator("GET", "/hosted/tenants/alpha/audit")).json();
    expect(listed.accesses.map((row) => [row.tenant_id, row.from_tenant_id, row.path])).toContainEqual([
      "alpha-copy",
      "alpha",
      "/hosted/tenants/alpha-copy/restore?date=2026-11-29&from=alpha",
    ]);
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
