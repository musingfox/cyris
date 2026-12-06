import { describe, it, expect } from "vitest";
import {
  DB_HOST,
  LOCATION_HINT,
  TenantDb,
  TenantDbGateway,
  failureStatus,
  isTenantTable,
  quotedName,
  tenantRows,
} from "../src/tenant_db.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import {
  HOSTED_SCHEMA_SQL,
  SCHEMA_SQL,
  namespace,
  objectContext,
  objectStorage,
  registryNamespace,
  tenantDb,
} from "./sql_storage.js";

const query = (tenant, body) =>
  new Request(`http://${DB_HOST}/t/${tenant}/query`, { method: "POST", body: JSON.stringify(body) });

// One newsletter as the email() handler hands it to a tenant's object.
const NEWSLETTER = {
  from: "letter@news.example",
  subject: "Issue 12",
  html: "",
  text: "This week's letter.",
  date: "Tue, 18 Nov 2026 06:00:00 +0000",
  headers: [],
  raw_size: 100,
};

// Every table the object's database holds but SQLite's own, its `_cf_KV` included.
const allTables = (sql) =>
  sql
    .exec("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
    .toArray()
    .map((row) => row.name);

// Lets an object built over storage read its erase marker, as the runtime does before delivering it anything.
const built = () => new Promise((resolve) => setImmediate(resolve));

function gateway(props, TENANT_DB = namespace()) {
  return { gateway: new TenantDbGateway({ props }, { TENANT_DB }), TENANT_DB };
}

describe("TenantDb", () => {
  it("answers rows as D1 does, with the values bound rather than written into the SQL", () => {
    const { db } = tenantDb();
    db.query("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)");
    const value = "'; DROP TABLE settings; --";
    db.query("INSERT INTO settings (key, value) VALUES (?, ?)", ["general.timezone", value]);

    expect(db.query("SELECT key, value FROM settings WHERE key = ?", ["general.timezone"])).toEqual({
      rows: [{ key: "general.timezone", value }],
      changes: 0,
    });
  });

  it("counts the rows a statement changed, not the index entries it wrote", () => {
    const { db } = tenantDb();
    db.query("CREATE TABLE articles (url TEXT PRIMARY KEY, title TEXT, state TEXT)");
    db.query("CREATE INDEX idx_state ON articles(state)");

    const insert = "INSERT OR IGNORE INTO articles VALUES (?, ?, ?)";

    expect(db.query(insert, ["https://a.test/1", "One", "pending"]).changes).toBe(1);
    db.query(insert, ["https://a.test/2", "Two", "pending"]);
    expect(db.query(insert, ["https://a.test/1", "Again", "x"]).changes).toBe(0);
    expect(db.query("UPDATE articles SET state = ? WHERE state = ?", ["accepted", "pending"]).changes).toBe(2);
  });

  it("runs the whole schema as one query and lists only the tenant's tables", () => {
    const { db } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query("INSERT INTO sources (name, url) VALUES (?, ?)", ["A", "https://a.test/feed"]);

    const tables = db.tables();
    const created = [...SCHEMA_SQL.matchAll(/CREATE TABLE IF NOT EXISTS (\w+)/g)].map((m) => m[1]).sort();
    expect(Object.keys(tables)).toEqual(created);
    expect(tables.sources).toBe(1);
    expect(Object.keys(tables).filter((name) => name.startsWith("_"))).toEqual([]);
  });

  it("reads the newest issue saved at or before an instant, the first issue saved after it, and the first there is", () => {
    const { db } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
    const publish = (date, period, savedAt, { page = true } = {}) => {
      db.query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES (?, ?, ?, 1, ?)", [date, period, `{"n":"${date} ${savedAt}"}`, savedAt]);
      if (page) db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, 'x', 'text/html', ?)", [`/${date}-${period}.html`, savedAt]);
    };
    publish("2026-12-05", "a", "2026-12-05T07:09:00+00:00");
    publish("2026-12-05", "b", "2026-12-05T19:08:00+00:00");
    publish("2026-12-04", "a", "2026-12-04T07:10:00+00:00");
    publish("2026-12-05", "c", "2026-12-05T20:00:00+00:00", { page: false });
    const at = (iso) => ({ at: Date.parse(iso) / 1000 });

    const now = db.digestIssue(at("2026-12-06T00:00:00Z"));
    // The row whose page never stored is no issue, so the newest is the one saved at 19:08.
    expect(now.issue).toMatchObject({ date: "2026-12-05", period: "b", saved_at: "2026-12-05T19:08:00+00:00", content: '{"n":"2026-12-05 2026-12-05T19:08:00+00:00"}' });
    expect(now.next).toBeNull();
    expect(now.first).toBeNull();
    // At or before: the instant of a save finds it, a second earlier finds the one before.
    expect(db.digestIssue(at("2026-12-05T19:08:00Z")).issue.saved_at).toBe("2026-12-05T19:08:00+00:00");
    const before = db.digestIssue(at("2026-12-05T19:07:59Z"));
    expect(before.issue.saved_at).toBe("2026-12-05T07:09:00+00:00");
    expect(before.next).toEqual({ date: "2026-12-05", saved_at: "2026-12-05T19:08:00+00:00" });
    // A save with another offset is read as the instant it is: 14:00 at -05:00 is 19:00 UTC.
    db.query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES ('2026-12-05', 'd', '{}', 1, '2026-12-05T14:00:00-05:00')");
    db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES ('/2026-12-05-d.html', 'x', 'text/html', 'x')");
    expect(db.digestIssue(at("2026-12-05T18:59:59Z")).issue.period).toBe("a");
    expect(db.digestIssue(at("2026-12-05T19:00:00Z")).issue.period).toBe("d");
    // Before the first issue: none, the next is the first, which is also reported as the first.
    const early = db.digestIssue(at("2026-12-04T07:09:59Z"));
    expect(early.issue).toBeNull();
    expect(early.next).toEqual({ date: "2026-12-04", saved_at: "2026-12-04T07:10:00+00:00" });
    expect(early.first).toEqual({ date: "2026-12-04", saved_at: "2026-12-04T07:10:00+00:00" });
    // The row without a page is never the next issue either.
    expect(db.digestIssue(at("2026-12-05T19:09:00Z")).next).toBeNull();
  });

  it("reads no issue from a database that holds none, or one that was never seeded", () => {
    const none = { issue: null, next: null, first: null };
    expect(tenantDb().db.digestIssue({ at: 0 })).toEqual(none);
    const { db } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
    expect(db.digestIssue({ at: Date.now() / 1000 })).toEqual(none);
  });

  it("counts a table whatever its name, and runs nothing a name holds", () => {
    const { db } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query("INSERT INTO sources (name, url) VALUES (?, ?)", ["A", "https://a.test/feed"]);
    // Tables the tenant's container could create in its own database.
    const names = ['x"; DROP TABLE sources; --', 'a""b', "with space", "'single'"];
    for (const name of names) {
      db.query(`CREATE TABLE ${quotedName(name)} (v)`);
      db.query(`INSERT INTO ${quotedName(name)} VALUES (1)`);
    }

    const tables = db.tables();

    for (const name of names) expect(tables[name], name).toBe(1);
    expect(tables.sources).toBe(1);
    expect(db.query("SELECT count(*) AS n FROM sources").rows[0].n).toBe(1);
  });

  it("leaves out the object's own tables and SQLite's", () => {
    expect(["_cf_KV", "_cf_METADATA", "sqlite_sequence", "digests"].filter(isTenantTable)).toEqual(["digests"]);
  });

  it("erases every table, its queues and any the container made included, and answers what it held", async () => {
    const { db } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
    db.query("INSERT INTO sources (name, url) VALUES (?, ?)", ["A", "https://a.test/feed"]);
    db.query(`CREATE TABLE ${quotedName('x"; DROP TABLE sources; --')} (v)`);
    const held = db.tables();

    const erased = await db.erase();

    expect(erased).toEqual({ tables: held });
    expect(held).toMatchObject({ sources: 1, newsletters: 0, hosted_votes: 0, hosted_pages: 0 });
    expect(db.tables()).toEqual({});
    expect(await db.erase()).toEqual({ tables: {} });
  });

  it("refuses every write once erased, so a mail, a vote or a query that comes late leaves no table", async () => {
    const { db, sql } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
    db.query("INSERT INTO sources (name, url) VALUES (?, ?)", ["A", "https://a.test/feed"]);
    await db.erase();

    expect(db.receiveNewsletter("nl:1", NEWSLETTER)).toEqual({ refused: "this tenant was deleted" });
    expect(db.recordVote({ url: "https://a.test/1", vote: "up" })).toEqual({ refused: "this tenant was deleted", status: 410 });
    expect(() => db.query("CREATE TABLE notes (v)")).toThrow("this tenant was deleted");
    expect(() => db.pollRss()).toThrow("this tenant was deleted");
    expect(db.restoreDump(new Uint8Array())).toEqual({ refused: "was deleted" });
    expect(db.saveSettings([["general.timezone", "UTC"]])).toMatchObject({ refused: "not_seeded" });
    expect(db.tables()).toEqual({});
    expect(allTables(sql)).toEqual(["_cf_KV"]);
  });

  it("still refuses once evicted, from the marker its erase left, and erasing it again keeps the marker", async () => {
    const storage = objectStorage();
    const first = new TenantDb(objectContext(storage), {});
    first.query(HOSTED_SCHEMA_SQL);
    await first.erase();

    const again = new TenantDb(objectContext(storage), {});
    await built();
    expect(again.receiveNewsletter("nl:1", NEWSLETTER)).toEqual({ refused: "this tenant was deleted" });
    expect(await again.erase()).toEqual({ tables: {} });

    const third = new TenantDb(objectContext(storage), {});
    await built();
    expect(() => third.query("CREATE TABLE notes (v)")).toThrow("this tenant was deleted");
    expect(allTables(storage.sql)).toEqual(["_cf_KV"]);
  });
});

describe("TenantDbGateway", () => {
  it("answers its own tenant from that tenant's object, placed in the container's region", async () => {
    const { gateway: alpha, TENANT_DB } = gateway({ tenant: "alpha" });

    const response = await alpha.fetch(query("alpha", { sql: "SELECT 1 AS one", params: [] }));

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ rows: [{ one: 1 }], changes: 0 });
    expect(TENANT_DB.gets).toEqual([{ name: "alpha", options: { locationHint: LOCATION_HINT } }]);
  });

  it("refuses its run's query once the tenant's object is erased, and the query creates nothing", async () => {
    const { gateway: alpha, TENANT_DB } = gateway({ tenant: "alpha" });
    const object = TENANT_DB.getByName("alpha");
    object.query(SCHEMA_SQL);
    await object.erase();

    const response = await alpha.fetch(query("alpha", { sql: "CREATE TABLE notes (v)", params: [] }));

    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ errors: [{ message: "this tenant was deleted" }] });
    expect(object.tables()).toEqual({});
  });

  it("refuses another tenant with 403, before any object is reached", async () => {
    const { gateway: alpha, TENANT_DB } = gateway({ tenant: "alpha" });

    const response = await alpha.fetch(query("bravo", { sql: "SELECT * FROM settings", params: [] }));

    expect(response.status).toBe(403);
    expect(await response.json()).toEqual({ errors: [{ message: "tenant bravo is not this run's" }] });
    expect(TENANT_DB.gets).toEqual([]);
  });

  it("keeps two tenants' rows apart", async () => {
    const TENANT_DB = namespace();
    const each = {
      alpha: gateway({ tenant: "alpha" }, TENANT_DB).gateway,
      bravo: gateway({ tenant: "bravo" }, TENANT_DB).gateway,
    };
    for (const [tenant, door] of Object.entries(each)) {
      await door.fetch(query(tenant, { sql: "CREATE TABLE digests (date TEXT, period TEXT)" }));
      await door.fetch(query(tenant, { sql: "INSERT INTO digests VALUES (?, ?)", params: [tenant, "morning"] }));
    }

    for (const [tenant, door] of Object.entries(each)) {
      const response = await door.fetch(query(tenant, { sql: "SELECT date FROM digests", params: [] }));
      expect((await response.json()).rows).toEqual([{ date: tenant }]);
    }
  });

  it("refuses every tenant when it was registered without one", async () => {
    for (const props of [undefined, {}, { tenant: "" }]) {
      const { gateway: door, TENANT_DB } = gateway(props);
      expect((await door.fetch(query("alpha", { sql: "SELECT 1" }))).status).toBe(403);
      expect(TENANT_DB.gets).toEqual([]);
    }
  });

  it("answers only POST /t/<tenant>/query, and refuses every other request with 403", async () => {
    const { gateway: alpha, TENANT_DB } = gateway({ tenant: "alpha" });
    for (const request of [
      new Request(`http://${DB_HOST}/t/alpha/query`),
      new Request(`http://${DB_HOST}/t/alpha`, { method: "POST", body: "{}" }),
      new Request(`http://${DB_HOST}/t/alpha/query/more`, { method: "POST", body: "{}" }),
      new Request(`http://${DB_HOST}/`, { method: "POST", body: "{}" }),
    ]) {
      expect((await alpha.fetch(request)).status).toBe(403);
    }
    expect(TENANT_DB.gets).toEqual([]);
  });

  it("answers 403 to anything aimed at the operator's registry, and never reaches it", async () => {
    // The gateway runs with the Worker's whole env, the registry's binding included, so this
    // holds a registry with a tenant in it beside the tenant databases and watches both.
    const REGISTRY = registryNamespace();
    await tenantRegistry({ REGISTRY }).register("alpha");
    REGISTRY.gets.length = 0;
    const TENANT_DB = namespace();
    const alpha = new TenantDbGateway({ props: { tenant: "alpha" } }, { TENANT_DB, REGISTRY });
    const tenantsTable = { sql: "SELECT id, status FROM tenants", params: [] };
    const post = (path, body = tenantsTable) =>
      new Request(`http://${DB_HOST}${path}`, { method: "POST", body: JSON.stringify(body) });

    for (const request of [
      post(`/t/${REGISTRY_NAME}/query`),
      post(`/t/${encodeURIComponent(REGISTRY_NAME)}/query`),
      post("/t/registry/query"),
      post("/registry/query"),
      post("/registry/tenants"),
      post("/t/alpha/register"),
      post("/t/alpha/tenants"),
      post("/t/alpha/query/../../registry/query"),
      new Request(`http://${DB_HOST}/registry/tenants`),
      new Request(`http://${DB_HOST}/t/${REGISTRY_NAME}/query`),
    ]) {
      const response = await alpha.fetch(request);
      expect(response.status, request.url).toBe(403);
    }
    expect(REGISTRY.gets).toEqual([]);
    expect(TENANT_DB.gets).toEqual([]);

    // Its own tenant's query reaches its own database only: the registry's tables are not there.
    const own = await alpha.fetch(post("/t/alpha/query"));
    expect(own.status).toBe(400);
    expect((await own.json()).errors[0].message).toMatch(/no such table: tenants/);
    expect(REGISTRY.gets).toEqual([]);
    expect(TENANT_DB.gets.map((get) => get.name)).toEqual(["alpha"]);
  });

  it("answers a body it cannot read, and a statement SQLite refuses, with 400 and the reason", async () => {
    const { gateway: alpha } = gateway({ tenant: "alpha" });

    const unreadable = new Request(`http://${DB_HOST}/t/alpha/query`, { method: "POST", body: "{" });
    const malformed = await alpha.fetch(unreadable);
    const shapeless = await alpha.fetch(query("alpha", { sql: 7 }));
    const refused = await alpha.fetch(query("alpha", { sql: "SELECT * FROM nowhere", params: [] }));

    expect([malformed.status, shapeless.status, refused.status]).toEqual([400, 400, 400]);
    expect((await refused.json()).errors[0].message).toMatch(/no such table: nowhere/);
  });

  it("answers an object the runtime says can be retried with 503, which the client retries", async () => {
    const reset = Object.assign(new Error("Durable Object reset because its code was updated."), {
      retryable: true,
    });
    const TENANT_DB = { getByName: () => ({ query: () => Promise.reject(reset) }) };
    const { gateway: alpha } = gateway({ tenant: "alpha" }, TENANT_DB);

    expect((await alpha.fetch(query("alpha", { sql: "SELECT 1" }))).status).toBe(503);
  });

  it("answers an overloaded object with 429, which the client does not retry", async () => {
    // Whatever `retryable` says: a retry adds to the load that refused the query.
    for (const retryable of [true, false, undefined]) {
      const message = "Durable Object is overloaded. Too many requests queued.";
      const overloaded = Object.assign(new Error(message), { overloaded: true, retryable });
      const TENANT_DB = { getByName: () => ({ query: () => Promise.reject(overloaded) }) };
      const { gateway: alpha } = gateway({ tenant: "alpha" }, TENANT_DB);

      const response = await alpha.fetch(query("alpha", { sql: "SELECT 1" }));

      expect(response.status).toBe(429);
      expect((await response.json()).errors[0].message).toMatch(/overloaded/);
    }
  });
});

describe("failureStatus", () => {
  it("is 429 for an overloaded object, 503 for one that can be retried, else 400", () => {
    expect(failureStatus({ overloaded: true, retryable: true })).toBe(429);
    expect(failureStatus({ retryable: true })).toBe(503);
    expect(failureStatus(new Error("no such table: nowhere"))).toBe(400);
    expect(failureStatus("a thrown string")).toBe(400);
  });
});

describe("the Worker's own reads of a tenant", () => {
  it("are rows, or null with a warning naming the tenant", async () => {
    const TENANT_DB = namespace();
    const read = tenantRows({ TENANT_DB }, "alpha");

    expect(await read("SELECT 2 AS two", [], "schedule")).toEqual([{ two: 2 }]);
    expect(await read("SELECT key FROM settings", [], "schedule")).toBeNull();
  });
});
