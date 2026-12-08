// The hosted Worker's daily copy of readings (hosted_reading_export.js): at the backup's hour, after
// the backup, the readings every tenant's reader opened a day or more ago go, de-identified, to one
// object of the R2 bucket READING. Over real SQLite; R2 is a map, and the feeds and the operator's
// webhook are a stub fetch.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { env } from "cloudflare:workers";
import worker from "../src/hosted.js";
import { OPERATOR_WEBHOOK } from "../src/hosted_alerts.js";
import { BACKUP_HOUR_UTC } from "../src/hosted_backup.js";
import { copyReadings, dailyReadingCopy, shuffled } from "../src/hosted_reading_export.js";
import { migrateTenant } from "../src/tenant_migrations.js";
import { readingCopy } from "../src/tenant_reads.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

const HOOK = "https://discord.com/api/webhooks/1/operator";
const DAY = "2026-11-22";
const TICK = new Date(`${DAY}T0${BACKUP_HOUR_UTC}:00:00Z`);
const HOUR = 60 * 60 * 1000;
const FIELDS = ["channel", "clicks", "hours_after_issue", "layers", "opened_date", "opened_hour", "visible_minutes"];

// R2 as the binding answers: put() keeps the bytes and its options; `refuse` makes it throw.
function r2({ refuse = false } = {}) {
  const objects = new Map();
  const bucket = {
    objects,
    refuse,
    async put(key, value, options) {
      if (bucket.refuse) throw new Error("R2 put failed: 500 internal error");
      objects.set(key, { text: String(value), options });
      return { key };
    },
    async get(key) {
      const object = objects.get(key);
      return object ? { arrayBuffer: async () => new TextEncoder().encode(object.text).buffer } : null;
    },
    async head(key) {
      return objects.has(key) ? { key } : null;
    },
  };
  return bucket;
}

function bindings({ READING = r2(), BACKUP = r2() } = {}) {
  const TENANT_DB = namespace();
  const TENANT_RUN = { getByName: () => ({ startRun: async () => ({ started: true }) }) };
  const bound = { TENANT_DB, TENANT_RUN, BACKUP, READING, [OPERATOR_WEBHOOK]: HOOK };
  bound.REGISTRY = registryNamespace(bound);
  return bound;
}

// A tenant registered with `status` and `timezone`, its database seeded as a deployed tenant's is.
async function tenant(bound, id, { status = "active", timezone = null } = {}) {
  await tenantRegistry(env).register(id, { status });
  if (timezone) tenantRegistry(env).ctx.storage.sql.exec("UPDATE tenants SET timezone = ? WHERE id = ?", timezone, id);
  const db = bound.TENANT_DB.getByName(id);
  db.query(SCHEMA_SQL);
  db.query(HOSTED_SCHEMA_SQL);
  migrateTenant(db.ctx.storage);
  return db;
}

// A reading of `db`'s tenant opened `hoursAgo` hours before the tick, of an issue saved `issueHours`
// hours before it was opened.
let counter = 0;
function reading(db, { hoursAgo = 30, issueHours = 3, visibleMs = 125_000, clicks = 2, layers = '{"x":1}', channel = "page" } = {}) {
  const opened = new Date(TICK.getTime() - hoursAgo * HOUR);
  const saved = new Date(opened.getTime() - issueHours * HOUR - 17 * 60 * 1000);
  const id = `view-secret-${(counter += 1)}`;
  db.query(
    "INSERT INTO reading_views (id, channel, issue_date, issue_period, issue_saved_at, opened_at, visible_ms, clicks, layers, updated_at) " +
      "VALUES (?, ?, '2026-10-01', 'morning', ?, ?, ?, ?, ?, ?)",
    [id, channel, saved.toISOString(), opened.toISOString(), visibleMs, clicks, layers, opened.toISOString()],
  );
  return id;
}

const copied = (db) => db.query("SELECT id, copied_at FROM reading_views ORDER BY id").rows;
const lines = (object) => object.text.trimEnd().split("\n").map((line) => JSON.parse(line));

describe("the daily copy of readings", () => {
  let bound;
  let logs;
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(TICK);
    logs = [];
    vi.spyOn(console, "log").mockImplementation((...args) => logs.push(args));
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });
  const start = (options) => {
    bound = bindings(options);
    Object.assign(env, bound);
  };
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    for (const key of Object.keys(env)) delete env[key];
  });

  it("writes one object for every tenant, one line a reading, with the seven fields and no more", async () => {
    start();
    const alpha = await tenant(bound, "alpha", { timezone: "Asia/Taipei" });
    const beta = await tenant(bound, "beta");
    const paused = await tenant(bound, "paused-one", { status: "paused" });
    reading(alpha, { hoursAgo: 30, issueHours: 5, visibleMs: 125_000, clicks: 4, layers: '{"summary":2}' });
    reading(alpha, { hoursAgo: 50 });
    reading(beta);
    reading(paused);

    const done = await copyReadings(env, { now: TICK });

    expect(done).toMatchObject({ rows: 4, failed: 0 });
    expect([...bound.READING.objects.keys()]).toEqual([done.key]);
    const rows = lines(bound.READING.objects.get(done.key));
    expect(rows).toHaveLength(4);
    for (const row of rows) expect(Object.keys(row).sort()).toEqual(FIELDS);
    // 30 h before the tick is 2026-11-20T22:00Z: Taipei's 06:00 on the 21st.
    const first = rows.find((row) => row.clicks === 4);
    expect(first).toEqual({
      opened_date: "2026-11-21",
      opened_hour: 6,
      hours_after_issue: 5,
      visible_minutes: 2,
      channel: "page",
      layers: { summary: 2 },
      clicks: 4,
    });
  });

  it("gives the day and the hour on the tenant's clock, and UTC for a tenant with no zone", async () => {
    start();
    const taipei = await tenant(bound, "taipei", { timezone: "Asia/Taipei" });
    const none = await tenant(bound, "none");
    // 32 h before the tick is 2026-11-20T20:00Z: Taipei's 04:00 on the 21st, UTC's 20:00 on the 20th.
    reading(taipei, { hoursAgo: 8 + 24 });
    reading(none, { hoursAgo: 8 + 24 });

    const done = await copyReadings(env, { now: TICK });

    expect(lines(bound.READING.objects.get(done.key)).map((row) => [row.opened_date, row.opened_hour]).sort()).toEqual([
      ["2026-11-20", 20],
      ["2026-11-21", 4],
    ]);
  });

  it("copies only a reading open a full day and not copied before, and marks it copied", async () => {
    start();
    const alpha = await tenant(bound, "alpha");
    const exactly = reading(alpha, { hoursAgo: 24 });
    const nearly = reading(alpha, { hoursAgo: 23.99 });
    const old = reading(alpha, { hoursAgo: 100 });

    const done = await copyReadings(env, { now: TICK });

    expect(done.rows).toBe(2);
    expect(Object.fromEntries(copied(alpha).map((row) => [row.id, row.copied_at !== null]))).toEqual({
      [exactly]: true,
      [nearly]: false,
      [old]: true,
    });
  });

  it("copies a row at most once: a second run writes none, and a row whose write failed is not retried", async () => {
    start();
    const alpha = await tenant(bound, "alpha");
    reading(alpha);
    await copyReadings(env, { now: TICK });
    expect(bound.READING.objects.size).toBe(1);

    const again = await copyReadings(env, { now: new Date(TICK.getTime() + HOUR) });
    expect(again).toMatchObject({ rows: 0, key: null });
    expect(bound.READING.objects.size).toBe(1);

  });

  it("does not repeat a row whose write failed: it was marked first, so a rerun finds none", async () => {
    start({ READING: r2({ refuse: true }) });
    const alpha = await tenant(bound, "alpha");
    reading(alpha);

    const failed = await copyReadings(env, { now: TICK });
    expect(failed).toMatchObject({ rows: 0, failed: 1, key: null });
    expect(logs.some(([line, detail]) => line === "hosted reading copy failed" && detail.step === "write" && detail.lost === 1)).toBe(true);
    bound.READING.refuse = false;
    const after = await copyReadings(env, { now: TICK });

    expect(after).toMatchObject({ rows: 0, key: null });
    expect(bound.READING.objects.size).toBe(0);
    expect(copied(alpha)[0].copied_at).not.toBeNull();
  });

  it("writes nothing when no tenant has a reading due", async () => {
    start();
    const alpha = await tenant(bound, "alpha");
    reading(alpha, { hoursAgo: 2 });
    await tenant(bound, "empty");

    const done = await copyReadings(env, { now: TICK });

    expect(done).toEqual({ rows: 0, failed: 0, key: null });
    expect(bound.READING.objects.size).toBe(0);
  });

  it("names the object at random and puts no tenant, address, issue, row id or instant in its name, content or metadata", async () => {
    start();
    const alpha = await tenant(bound, "alpha-tenant", { timezone: "Asia/Taipei" });
    const beta = await tenant(bound, "beta-tenant");
    const ids = [reading(alpha), reading(beta)];
    await tenantRegistry(env).ctx.storage.sql.exec("UPDATE tenants SET updated_at = updated_at");

    const first = await copyReadings(env, { now: TICK });
    reading(alpha);
    const second = await copyReadings(env, { now: TICK });

    expect(first.key).toMatch(/^[0-9a-f-]{36}\.ndjson$/);
    expect(second.key).not.toBe(first.key);
    const object = bound.READING.objects.get(first.key);
    expect(object.options).toEqual({ httpMetadata: { contentType: "application/x-ndjson" } });
    const everything = `${first.key}\n${JSON.stringify(object.options)}\n${object.text}`;
    for (const secret of ["alpha", "beta", "tenant", "morning", "2026-10-01", ...ids]) {
      expect(everything).not.toContain(secret);
    }
    expect(everything).not.toMatch(/\d{2}:\d{2}/);
  });

  it("leaves a tenant pending deletion or deleted out, and never opens a deleted one's object", async () => {
    start();
    const alpha = await tenant(bound, "alpha");
    const pending = await tenant(bound, "leaving");
    const gone = await tenant(bound, "gone");
    reading(alpha);
    reading(pending);
    reading(gone);
    tenantRegistry(env).ctx.storage.sql.exec("UPDATE tenants SET status = 'pending_deletion' WHERE id = 'leaving'");
    await tenantRegistry(env).deleteTenant("gone");
    bound.TENANT_DB.gets.length = 0;

    const done = await copyReadings(env, { now: TICK });

    expect(done.rows).toBe(1);
    expect(bound.TENANT_DB.gets.map((get) => get.name)).toEqual(["alpha"]);
    expect(copied(pending)[0].copied_at).toBeNull();
    expect(copied(gone)[0].copied_at).toBeNull();
  });

  it("logs a tenant that fails and goes on with the others", async () => {
    start();
    const alpha = await tenant(bound, "alpha");
    const broken = await tenant(bound, "broken");
    reading(alpha);
    reading(broken);
    vi.spyOn(broken, "takeReadings").mockRejectedValue(new Error("object reset"));

    const done = await copyReadings(env, { now: TICK });

    expect(done).toMatchObject({ rows: 1, failed: 1 });
    expect(logs.find(([line, detail]) => line === "hosted reading copy failed" && detail.tenant === "broken")[1].error).toBe("object reset");
    expect(lines(bound.READING.objects.get(done.key))).toHaveLength(1);
  });

  it("does nothing without a READING binding, and marks nothing copied", async () => {
    start({ READING: undefined });
    const alpha = await tenant(bound, "alpha");
    reading(alpha);
    delete env.READING;

    expect(await copyReadings(env, { now: TICK })).toEqual({ unbound: "no READING binding" });
    expect(copied(alpha)[0].copied_at).toBeNull();
  });

  it("shuffles the day's rows together, so the object's order is not the tenants' grouping", () => {
    const rows = ["a1", "a2", "a3", "b1", "b2", "b3"];
    const reversed = shuffled(rows, (n) => 0);
    expect(reversed).not.toEqual(rows);
    expect([...reversed].sort()).toEqual(rows);
    expect(rows).toEqual(["a1", "a2", "a3", "b1", "b2", "b3"]);
    expect(new Set(Array.from({ length: 20 }, () => shuffled(rows).join())).size).toBeGreaterThan(1);
  });

  it("is made only at the backup's hour, in the tick after the backup, and a failure of it leaves the backup written", async () => {
    start();
    const alpha = await tenant(bound, "alpha");
    reading(alpha);
    vi.stubGlobal("fetch", async (input) => {
      const url = String(input instanceof Request ? input.url : input);
      return url === HOOK ? new Response(null, { status: 204 }) : new Response(`<?xml version="1.0"?><rss version="2.0"><channel><title>f</title></channel></rss>`);
    });

    expect(await dailyReadingCopy(env, { now: new Date(`${DAY}T05:00:00Z`) })).toBeNull();
    expect(copied(alpha)[0].copied_at).toBeNull();

    bound.READING.refuse = true;
    await worker.scheduled({ scheduledTime: TICK.getTime() });
    expect([...bound.BACKUP.objects.keys()]).toEqual([`${DAY}/alpha.jsonl.gz`, `${DAY}/_registry.jsonl.gz`]);

    bound.READING.refuse = false;
    reading(alpha, { hoursAgo: 40 });
    await worker.scheduled({ scheduledTime: TICK.getTime() });
    expect(bound.READING.objects.size).toBe(1);
  });
});

describe("one row as the copy holds it", () => {
  const row = { channel: "page", issue_saved_at: "2026-11-21T00:00:00+00:00", opened_at: "2026-11-21T09:30:00.000Z", visible_ms: 89_999, clicks: 1, layers: "{}" };

  it("rounds the minutes, floors the hours since the issue, and never goes negative", () => {
    expect(readingCopy(row, null)).toMatchObject({ visible_minutes: 1, hours_after_issue: 9, opened_hour: 9 });
    expect(readingCopy({ ...row, visible_ms: 30_000 }, null).visible_minutes).toBe(1);
    expect(readingCopy({ ...row, visible_ms: 29_999 }, null).visible_minutes).toBe(0);
    expect(readingCopy({ ...row, issue_saved_at: "2026-11-22T00:00:00+00:00" }, null).hours_after_issue).toBe(0);
  });

  it("falls back to UTC for a zone the runtime does not know", () => {
    expect(readingCopy(row, "Not/AZone")).toEqual(readingCopy(row, null));
  });
});
