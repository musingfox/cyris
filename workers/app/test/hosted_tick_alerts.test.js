// What the hosted tick tells the operator (ADR-0070): a tenant's poll, tick or migration that
// failed, at once, and once a day each tenant whose issue was due and did not come out. Through the
// Worker's own entry, over real SQLite; the operator's webhook is a stub fetch that records what it
// is sent. None of the alerts carries the failure's own text.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { env } from "cloudflare:workers";
import worker from "../src/hosted.js";
import WORDING from "../src/hosted_alerts.json" with { type: "json" };
import { OPERATOR_WEBHOOK } from "../src/hosted_alerts.js";
import { ISSUE_CHECK_HOUR_UTC } from "../src/hosted_issues.js";
import { TenantDb } from "../src/tenant_db.js";
import { migrateTenant } from "../src/tenant_migrations.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, objectContext, objectStorage, registryNamespace, tenantDb } from "./sql_storage.js";

const HOOK = "https://discord.com/api/webhooks/1/operator";
const DAY = "2026-12-02";
const at = (day, hour) => new Date(`${day}T${String(hour).padStart(2, "0")}:00:00Z`);

describe("the hosted tick tells the operator what failed, and which issue did not come out", () => {
  let bound;
  let sent;
  let logs;
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(at("2026-11-30", 12));
    logs = [];
    vi.spyOn(console, "log").mockImplementation((...args) => logs.push(args));
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    sent = [];
    vi.stubGlobal("fetch", async (input, init = {}) => {
      const request = input instanceof Request ? input : new Request(input, init);
      if (request.url === HOOK) {
        sent.push({ hour: new Date().getUTCHours(), day: new Date().toISOString().slice(0, 10), content: JSON.parse(await request.text()).content });
        return new Response(null, { status: 204 });
      }
      return new Response('<?xml version="1.0"?><rss version="2.0"><channel><title>f</title></channel></rss>');
    });
    const TENANT_DB = namespace();
    const TENANT_RUN = { getByName: () => ({ startRun: async () => ({ started: true }) }) };
    // The daily backup's bucket, which keeps what it is given, so its own alerts stay quiet.
    const objects = new Map();
    const BACKUP = { put: async (key, value) => objects.set(key, value), head: async (key) => (objects.has(key) ? { key } : null) };
    bound = { TENANT_DB, TENANT_RUN, BACKUP, [OPERATOR_WEBHOOK]: HOOK };
    bound.REGISTRY = registryNamespace(bound);
    Object.assign(env, bound);
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    for (const key of Object.keys(env)) delete env[key];
  });

  // A tenant as the seed leaves it, its one digest at 08:00 UTC, its reader invited and one RSS
  // source, each unless left out.
  async function tenant(id, { status, reader = true, source = true } = {}) {
    await tenantRegistry(env).register(id, { status });
    await tenantRegistry(env).setSchedule(id, { times: ["08:00"], timeZone: "UTC", maxDigestTimes: 1 });
    if (reader) await tenantRegistry(env).invite(id, `reader@${id}.example`);
    const db = bound.TENANT_DB.getByName(id);
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
    migrateTenant(db.ctx.storage);
    if (source) db.query("INSERT INTO sources (name, url, type, config) VALUES (?, ?, 'rss', '{}')", [`${id} news`, `https://${id}.test/feed`]);
    return db;
  }
  const published = (db, finishedAt, { status = "ok", dryRun = 0, period = "morning" } = {}) =>
    db.query("INSERT INTO digest_runs (finished_at, status, period, dry_run) VALUES (?, ?, ?, ?)", [finishedAt, status, period, dryRun]);

  async function tick(when) {
    vi.setSystemTime(when);
    await worker.scheduled({ scheduledTime: when.getTime() });
  }
  const told = (id) => sent.filter(({ content }) => content.startsWith(`[${id}] `));

  describe("a poll, a tick or a migration that failed", () => {
    it("names the tenant and the poll that failed, and not the error's own text", async () => {
      await tenant("alpha");
      await tenant("bravo");
      bound.TENANT_DB.getByName("alpha").pollRss = async () => {
        throw new Error("GET https://user:hunter2@feed.test/rss answered 500");
      };

      await tick(at(DAY, 3));

      expect(told("alpha")).toHaveLength(1);
      const { content } = told("alpha")[0];
      expect(content).toContain(WORDING.poll_failed);
      expect(content).toContain(`${WORDING.stage_label} poll`);
      expect(content).toContain(`${WORDING.error_label} Error`);
      expect(content).not.toMatch(/hunter2|feed\.test/);
      expect(told("bravo")).toEqual([]);
      expect(sent).toHaveLength(1);
    });

    it("names the tenant and the step of a migration that failed, and not the step's reason", async () => {
      const storage = objectStorage();
      storage.sql.exec(SCHEMA_SQL);
      storage.sql.exec(HOSTED_SCHEMA_SQL);
      // The first step is due, and the column it renames to is already there, so it fails.
      storage.sql.exec("ALTER TABLE stored_articles DROP COLUMN image_url");
      storage.sql.exec("ALTER TABLE stored_articles RENAME COLUMN source_lane TO source_tier");
      storage.sql.exec("ALTER TABLE stored_articles ADD COLUMN source_lane TEXT");
      await tenant("alpha");
      const stuck = new TenantDb(objectContext(storage), {});
      bound.TENANT_DB.objects.set("alpha", stuck);
      let reason;
      try {
        stuck.query("SELECT 1");
      } catch (error) {
        reason = error.message.split("failed: ")[1];
      }
      expect(reason).toContain("duplicate column");

      await tick(at(DAY, 3));

      expect(sent).toHaveLength(1);
      const { content } = told("alpha")[0];
      expect(content).toContain(WORDING.migration_failed);
      expect(content).toContain(`${WORDING.stage_label} migration`);
      expect(content).toContain(`${WORDING.step_label} 0001_tier_to_lane`);
      expect(content).not.toContain(reason);
    });

    it("names the tenant whose tick failed after its poll, and not the error's own text", async () => {
      await tenant("alpha");
      await tenant("bravo");
      const registry = bound.REGISTRY.getByName(REGISTRY_NAME);
      const queueRun = registry.queueRun.bind(registry);
      registry.queueRun = (id, ...rest) => {
        if (id === "alpha") throw new Error("SQLITE_BUSY: held by db 4417");
        return queueRun(id, ...rest);
      };

      await tick(at(DAY, 8));

      expect(sent).toHaveLength(1);
      const { content } = told("alpha")[0];
      expect(content).toContain(WORDING.tick_failed);
      expect(content).toContain(`${WORDING.stage_label} tick`);
      expect(content).not.toContain("4417");
    });

    it("tells the operator a tick that could not list the tenants, and still fails as it did", async () => {
      await tenant("alpha");
      const registry = bound.REGISTRY.getByName(REGISTRY_NAME);
      const tenants = registry.tenants.bind(registry);
      registry.tenants = (filter) => (filter?.status ? Promise.reject(new Error("registry overloaded")) : tenants(filter));
      vi.setSystemTime(at(DAY, 3));

      await expect(worker.scheduled({ scheduledTime: at(DAY, 3).getTime() })).rejects.toThrow("registry overloaded");

      expect(sent).toHaveLength(1);
      expect(sent[0].content).toContain(WORDING.tick_every_tenant);
      expect(sent[0].content).toContain(WORDING.tick_list_failed);
      expect(sent[0].content).not.toContain("overloaded");
    });

    it("sends nothing from a tick where every poll and run went through", async () => {
      await tenant("alpha");
      await tenant("bravo");
      for (const hour of [3, 8, 9]) await tick(at(DAY, hour));
      expect(sent).toEqual([]);
    });
  });

  describe("an issue that was due and did not come out", () => {
    // No wall-clock timeout (0 turns vitest's off): the day passes on the faked Date, and 24 ticks of
    // nine tenants are a fixed load of CPU that a loaded machine stretches past the 5 s default.
    it("tells the operator of each such tenant once on the day, in the check's hour only", async () => {
      await tenant("alpha");
      const bravo = await tenant("bravo");
      const charlie = await tenant("charlie");
      const delta = await tenant("delta");
      published(bravo, "2026-12-01T08:20:00+00:00");
      // A dry run and a failed run are not an issue.
      published(charlie, "2026-12-01T08:20:00+00:00", { dryRun: 1 });
      published(charlie, "2026-12-01T08:25:00+00:00", { status: "error" });
      // Last week's issue does not stand for yesterday's.
      published(delta, "2026-11-24T08:20:00+00:00");
      await tenant("no-source", { source: false });
      await tenant("no-reader", { reader: false });
      await tenant("paused", { status: "paused" });
      vi.setSystemTime(at("2026-12-01", 9));
      await tenant("newcomer");

      for (let hour = 0; hour < 24; hour++) await tick(at(DAY, hour));

      expect(sent.map(({ content }) => content.split(" ")[0]).sort()).toEqual(["[alpha]", "[charlie]", "[delta]"]);
      expect(new Set(sent.map(({ hour }) => hour))).toEqual(new Set([ISSUE_CHECK_HOUR_UTC]));
      const { content } = told("alpha")[0];
      expect(content).toContain(WORDING.issue_missing);
      expect(content).toContain("2026-12-01 morning");
    }, 0);

    it("takes the issue of an hour moved to later the same day for that hour's", async () => {
      const alpha = await tenant("alpha");
      published(alpha, "2026-12-01T04:20:00+00:00");
      published(alpha, "2026-12-01T08:20:00+00:00", { period: "evening" });

      for (let hour = 0; hour <= ISSUE_CHECK_HOUR_UTC; hour++) await tick(at(DAY, hour));

      expect(told("alpha")).toEqual([]);
    });

    it("tells a moved hour's missing issue from the evening's, with two hours a day", async () => {
      // 11:00 moved from 08:00: its issue is the evening's period, and 20:00's the third.
      const moved = async (id) => {
        const db = await tenant(id);
        await tenantRegistry(env).setSchedule(id, { times: ["11:00", "20:00"], timeZone: "UTC", maxDigestTimes: 2 });
        published(db, "2026-12-01T08:20:00+00:00");
        published(db, "2026-12-01T20:20:00+00:00", { period: "third" });
        return db;
      };
      published(await moved("alpha"), "2026-12-01T11:20:00+00:00", { period: "evening" });
      await moved("bravo");

      for (let hour = 0; hour <= ISSUE_CHECK_HOUR_UTC; hour++) await tick(at(DAY, hour));

      expect(told("alpha")).toEqual([]);
      expect(told("bravo")).toHaveLength(1);
      expect(told("bravo")[0].content).toContain("2026-12-01 morning");
      expect(told("bravo")[0].content).not.toContain("evening");
    });

    it("tells again the next day, for the next day's issue", async () => {
      await tenant("alpha");
      for (let hour = 0; hour < 24; hour++) await tick(at(DAY, hour));
      for (let hour = 0; hour <= ISSUE_CHECK_HOUR_UTC; hour++) await tick(at("2026-12-03", hour));

      expect(told("alpha").map(({ day }) => day)).toEqual([DAY, "2026-12-03"]);
      expect(told("alpha")[1].content).toContain("2026-12-02 morning");
    });

    // Berlin's clocks go forward on 2027-03-28, so its 05:00 of the 27th and of the 28th are 23 hours
    // apart, and one check sees both.
    it("does not take the next day's run for yesterday's across a clock change", async () => {
      const alpha = await tenant("alpha");
      await tenantRegistry(env).setSchedule("alpha", { times: ["05:00"], timeZone: "Europe/Berlin" });
      published(alpha, "2027-03-28T03:20:00+00:00");

      for (let hour = 4; hour <= ISSUE_CHECK_HOUR_UTC; hour++) await tick(at("2027-03-28", hour));

      expect(told("alpha")).toHaveLength(1);
      expect(told("alpha")[0].content).toContain("2027-03-27 morning");
      expect(told("alpha")[0].content).not.toContain("2027-03-28 morning");
    });

    it("sends nothing for a tenant whose issues all came out", async () => {
      const alpha = await tenant("alpha");
      published(alpha, "2026-12-01T08:20:00+00:00");
      published(alpha, "2026-12-02T08:20:00+00:00");

      // Through the backup's hours, whose own check is at the same hour.
      for (let hour = 4; hour <= ISSUE_CHECK_HOUR_UTC; hour++) await tick(at(DAY, hour));
      expect(sent).toEqual([]);
    });
  });
});
