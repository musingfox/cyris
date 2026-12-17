import { describe, it, expect, vi, afterEach } from "vitest";
import LISTED from "../../../src/cyris/adapters/store/migrations.json";
import { TenantDb } from "../src/tenant_db.js";
import { MIGRATIONS, migrateTenant } from "../src/tenant_migrations.js";
import { dumpObject } from "../src/sqlite_dump.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, objectContext, objectStorage, sqlStorage, tenantDb } from "./sql_storage.js";

const STAMP = "2026-12-02T08:00:00+00:00";

// One newsletter as the email() handler hands it to a tenant's object.
const NEWSLETTER = {
  from: "letter@news.example",
  subject: "Issue 12",
  html: "",
  text: "This week's letter.",
  date: "Tue, 02 Dec 2026 06:00:00 +0000",
  headers: [],
  raw_size: 100,
};

// A tenant an older build seeded and ran: both schemas as they were before the steps renamed
// `source_tier` and added `image_url` and the newsletter queue's two columns, no step recorded,
// and a source and an article in the lane names of then.
function oldTenant(storage = objectStorage()) {
  const sql = storage.sql;
  sql.exec(SCHEMA_SQL);
  sql.exec(HOSTED_SCHEMA_SQL);
  sql.exec("ALTER TABLE stored_articles DROP COLUMN image_url");
  sql.exec("ALTER TABLE stored_articles RENAME COLUMN source_lane TO source_tier");
  sql.exec("ALTER TABLE newsletters DROP COLUMN held_reason");
  sql.exec("ALTER TABLE newsletters DROP COLUMN skipped_attachments");
  sql.exec("INSERT INTO sources (name, url, type, config) VALUES ('A', 'https://a.test/feed', 'rss', ?)", '{"tier":"filter"}');
  sql.exec(
    "INSERT INTO stored_articles (url, published_at, source_name, source_tier, first_seen_at) VALUES (?, ?, 'A', 'filter', ?)",
    "https://a.test/1",
    STAMP,
    STAMP,
  );
  return storage;
}

const recorded = (sql) => sql.exec("SELECT id FROM schema_migrations ORDER BY rowid").toArray().map((row) => row.id);
const columns = (sql, table) => sql.exec(`PRAGMA table_info(${table})`).toArray().map((row) => row.name).sort();
const tableNames = (sql) =>
  sql
    .exec("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' ORDER BY name")
    .toArray()
    .map((row) => row.name);

// Every table's columns: what an old database and a fresh one must agree on once migrated.
const shape = (sql) => Object.fromEntries(tableNames(sql).map((name) => [name, columns(sql, name)]));

// A fresh tenant as this build seeds one: both schemas, nothing else.
function freshShape() {
  const sql = sqlStorage();
  sql.exec(SCHEMA_SQL);
  sql.exec(HOSTED_SCHEMA_SQL);
  return shape(sql);
}

// A tenant whose first step cannot run: `stored_articles` has both the old column, so the step is
// due, and the new one, so its rename fails.
function stuckTenant() {
  const storage = oldTenant();
  storage.sql.exec("ALTER TABLE stored_articles ADD COLUMN source_lane TEXT");
  return storage;
}

afterEach(() => vi.restoreAllMocks());

describe("a hosted tenant's schema, brought to this build's as its object wakes", () => {
  it("runs the one list of steps the run's boot runs", () => {
    expect(MIGRATIONS).toEqual(LISTED.steps);
    expect(MIGRATIONS.map((step) => step.id)).toEqual([
      "0001_tier_to_lane",
      "0002_stored_articles_image_url",
      "0003_drop_areas",
      "0004_blind_labels_title",
      "0005_blind_labels_source_name",
      "0006_blind_labels_content",
      "0007_blind_labels_backfill",
      "0008_newsletters_held_reason",
      "0009_newsletters_skipped_attachments",
    ]);
  });

  it("migrates an existing tenant's database before its first entry reads it, its rows rewritten", () => {
    const storage = oldTenant();

    const db = new TenantDb(objectContext(storage), {});

    // Read straight from storage, before any entry: the constructor has already done it.
    expect(recorded(storage.sql)).toEqual(MIGRATIONS.map((step) => step.id));
    expect(columns(storage.sql, "stored_articles")).toContain("image_url");
    expect(columns(storage.sql, "stored_articles")).toContain("source_lane");
    expect(storage.sql.exec("SELECT source_lane FROM stored_articles").one().source_lane).toBe("skim");
    expect(columns(storage.sql, "newsletters")).toEqual(expect.arrayContaining(["held_reason", "skipped_attachments"]));
    expect(db.sourceList()).toEqual([
      { name: "A", url: "https://a.test/feed", type: "rss", config: { lane: "skim" }, health: { consecutive_failures: 0, last_error: null, last_failed_at: null, last_ok_at: null, newest_article_at: STAMP } },
    ]);
  });

  it("ends an old database and a fresh one with the same tables and columns", () => {
    const storage = oldTenant();
    new TenantDb(objectContext(storage), {});

    expect(shape(storage.sql)).toEqual(freshShape());
  });

  it("gives a tenant seeded before a hosted table existed that table as it wakes", () => {
    const storage = objectStorage();
    storage.sql.exec(SCHEMA_SQL);

    new TenantDb(objectContext(storage), {});

    expect(tableNames(storage.sql)).toEqual(expect.arrayContaining(["articles", "hosted_pages", "hosted_votes", "newsletters", "reading_views"]));
  });

  it("leaves an object that holds no tenant's schema as it is: one never seeded, one erased", async () => {
    const empty = objectStorage();
    new TenantDb(objectContext(empty), {});
    expect(tableNames(empty.sql)).toEqual([]);

    const storage = oldTenant();
    const first = new TenantDb(objectContext(storage), {});
    await first.erase();
    new TenantDb(objectContext(storage), {});
    expect(tableNames(storage.sql)).toEqual([]);
  });

  it("runs each step once: a second wake runs none and writes nothing", () => {
    const storage = oldTenant();
    new TenantDb(objectContext(storage), {});
    const before = recorded(storage.sql);
    const exec = vi.spyOn(storage.sql, "exec");

    new TenantDb(objectContext(storage), {});

    expect(recorded(storage.sql)).toEqual(before);
    expect(exec.mock.calls.map(([sql]) => sql).filter((sql) => /^\s*(UPDATE|ALTER|DROP|INSERT)/i.test(sql))).toEqual([]);
  });

  it("migrates a dump restored from an older build before the next entry reads it", async () => {
    const old = oldTenant();
    const bytes = await dumpObject(objectContext(old));
    const { db, sql } = tenantDb();

    await db.restoreDump(bytes);
    db.query("SELECT 1");

    expect(recorded(sql)).toEqual(MIGRATIONS.map((step) => step.id));
    expect(shape(sql)).toEqual(freshShape());
  });
});

describe("migrateTenant", () => {
  it("runs a step this build adds on a tenant every earlier step has reached, once", () => {
    const storage = objectStorage();
    storage.sql.exec(SCHEMA_SQL);
    migrateTenant(storage);
    const added = {
      id: "9999_test_add_detail",
      statements: ["ALTER TABLE usage_log ADD COLUMN detail TEXT"],
      requires: { table: "usage_log", column: "detail", present: false },
    };

    expect(migrateTenant(storage, [...MIGRATIONS, added])).toEqual(["9999_test_add_detail"]);
    expect(migrateTenant(storage, [...MIGRATIONS, added])).toEqual([]);
    expect(columns(storage.sql, "usage_log")).toContain("detail");
    expect(recorded(storage.sql).filter((id) => id === added.id)).toHaveLength(1);
  });

  it("records a step whose precondition shows it is not needed, and runs none of its SQL", () => {
    const storage = objectStorage();
    storage.sql.exec(SCHEMA_SQL);
    const needless = { id: "9998_needless", statements: ["DROP TABLE settings"], requires: { table: "settings", column: "key", present: false } };

    expect(migrateTenant(storage, [needless])).toEqual(["9998_needless"]);
    expect(tableNames(storage.sql)).toContain("settings");
  });

  it("stops at a step that fails, records neither it nor any after it, and keeps none of its writes", () => {
    const storage = objectStorage();
    storage.sql.exec(SCHEMA_SQL);
    const failing = { id: "9997_half", statements: ["CREATE TABLE half (v)", "SELECT * FROM nope"] };
    const after = { id: "9998_after", statements: ["CREATE TABLE after_it (v)"] };

    expect(() => migrateTenant(storage, [failing, after])).toThrow(/^migration 9997_half failed: .*nope/);
    expect(recorded(storage.sql)).toEqual([]);
    expect(tableNames(storage.sql)).not.toContain("half");
    expect(tableNames(storage.sql)).not.toContain("after_it");
  });

  it("leaves an id it does not know alone", () => {
    const storage = objectStorage();
    storage.sql.exec(SCHEMA_SQL);
    storage.sql.exec("INSERT INTO schema_migrations (id) VALUES ('0000_from_a_later_build')");

    migrateTenant(storage);

    expect(recorded(storage.sql)).toEqual(["0000_from_a_later_build", ...MIGRATIONS.map((step) => step.id)]);
  });
});

describe("a tenant whose migration failed", () => {
  it("refuses every entry that reads or writes its tables with the step's reason, and runs nothing", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const storage = stuckTenant();
    const db = new TenantDb(objectContext(storage), {});
    const reason = /^migration 0001_tier_to_lane failed/;

    expect(recorded(storage.sql)).toEqual([]);
    expect(() => db.query("SELECT 1")).toThrow(reason);
    expect(() => db.pollRss()).toThrow(reason);
    expect(() => db.settings()).toThrow(reason);
    expect(() => db.saveSettings([["general.timezone", "UTC"]])).toThrow(reason);
    expect(() => db.sourceList()).toThrow(reason);
    expect(() => db.saveSource({ name: "B", url: "https://b.test/feed", type: "rss", config: {} }, 30)).toThrow(reason);
    expect(() => db.setSourceReview("A", "keep")).toThrow(reason);
    expect(() => db.sourceReviews()).toThrow(reason);
    expect(() => db.deleteSource("A")).toThrow(reason);
    expect(() => db.inbox(20)).toThrow(reason);
    expect(db.recordVote({ url: "https://a.test/1", vote: "up" })).toMatchObject({ refused: expect.stringMatching(reason), status: 503 });
    expect(storage.sql.exec("SELECT count(*) AS n FROM hosted_votes").one().n).toBe(0);
  });

  it("still stores the newsletters mailed to it, without the columns no step added, so no mail is lost", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const storage = stuckTenant();
    const db = new TenantDb(objectContext(storage), {});

    expect(db.receiveNewsletter("nl:1", { ...NEWSLETTER, skipped_attachments: ["application/pdf"] })).toEqual({ stored: true });
    expect(storage.sql.exec("SELECT id, sender FROM newsletters").toArray()).toEqual([{ id: "nl:1", sender: "letter@news.example" }]);
    expect(columns(storage.sql, "newsletters")).not.toContain("skipped_attachments");
    expect(recorded(storage.sql)).toEqual([]);
  });

  it("is safe to store mail in while a step changes the newsletter queue only by adding a column", () => {
    for (const step of MIGRATIONS) {
      if (!/\bnewsletters\b/.test(step.statements.join("\n")) && step.requires?.table !== "newsletters") continue;
      const [statement, ...rest] = step.statements;
      expect(rest, step.id).toEqual([]);
      expect(statement, step.id).toMatch(new RegExp(`^ALTER TABLE newsletters ADD COLUMN ${step.requires.column} TEXT$`));
      expect(step.requires, step.id).toMatchObject({ table: "newsletters", present: false });
    }
  });

  it("still answers the report's table counts, the backup's export and the operator's erase", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const storage = stuckTenant();
    const db = new TenantDb(objectContext(storage), {});

    expect(db.tables()).toMatchObject({ sources: 1, stored_articles: 1 });
    expect((await db.exportDump()).byteLength).toBeGreaterThan(0);
    expect(await db.erase()).toMatchObject({ tables: { sources: 1 } });
  });

  it("tries again at its next entry, and answers once the step can run", () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    const storage = stuckTenant();
    const db = new TenantDb(objectContext(storage), {});
    expect(logged.mock.calls[0].join(" ")).toMatch(/0001_tier_to_lane/);

    storage.sql.exec("ALTER TABLE stored_articles DROP COLUMN source_lane");

    expect(db.query("SELECT source_lane FROM stored_articles").rows).toEqual([{ source_lane: "skim" }]);
    expect(recorded(storage.sql)).toEqual(MIGRATIONS.map((step) => step.id));
  });
});
