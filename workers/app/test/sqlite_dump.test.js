// The dump the daily backup exports of each hosted database (sqlite_dump.js), over real SQLite: a
// seeded tenant's every table, exported and loaded into an empty object, comes back row for row.
import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import { DUMP_FORMAT, DUMP_VERSION, MAX_DUMP_BYTES, PAGE_ROWS, dumpLimit, dumpObject } from "../src/sqlite_dump.js";
import { isTenantTable, quotedName } from "../src/tenant_db.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, registryObject, tenantDb } from "./sql_storage.js";

const STAMP = "2026-11-22T04:00:00+00:00";

const gunzip = async (bytes) =>
  new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
const gzip = async (text) =>
  new Uint8Array(await new Response(new Blob([text]).stream().pipeThrough(new CompressionStream("gzip"))).arrayBuffer());

// Every schema entry and every row of every table the tenant owns, with each value's SQLite type,
// in rowid order, read straight from SQLite rather than through the dump.
function contents(sql) {
  const db = sql.db;
  const schema = db
    .prepare("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name")
    .all()
    .filter((row) => isTenantTable(row.name))
    .map((row) => ({ ...row }));
  const tables = {};
  for (const { name, sql: create } of schema.filter((row) => row.type === "table")) {
    const columns = db.prepare(`PRAGMA table_info(${quotedName(name)})`).all().map((column) => column.name);
    const types = columns.map((column) => `typeof(${quotedName(column)})`).join(", ");
    const order = /WITHOUT ROWID/i.test(create) ? "" : " ORDER BY rowid";
    const select = db.prepare(`SELECT ${columns.map(quotedName).join(", ")}, ${types} FROM ${quotedName(name)}${order}`);
    select.setReturnArrays(true);
    tables[name] = select.all();
  }
  return { schema, tables };
}

// A tenant as a year of use leaves it: both schemas, and rows in every shape SQLite stores,
// across more than one page.
function seededTenant() {
  const { db, sql } = tenantDb();
  db.query(SCHEMA_SQL);
  db.query(HOSTED_SCHEMA_SQL);
  db.query("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)", ["general.timezone", '"Asia/Taipei"', STAMP]);
  db.query("INSERT INTO sources (name, url, type, config) VALUES (?, ?, 'rss', '{}')", ["A news", "https://a.test/feed"]);
  // A row whose foreign key names one with a later id, which the restore inserts after it.
  db.query("CREATE TABLE parents (id INTEGER PRIMARY KEY, name TEXT NOT NULL, parent INTEGER REFERENCES parents(id))");
  db.query("INSERT INTO parents (id, name) VALUES (2, 'New')");
  db.query("INSERT INTO parents (id, name, parent) VALUES (1, 'Old', 2)");
  const page = `<html><body>${"一則新聞 \"quoted\" \n".repeat(4000)}</body></html>`;
  db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, ?)", [
    "/2026-11-22-morning.html",
    page,
    "text/html",
    STAMP,
  ]);
  for (let i = 0; i < 2 * PAGE_ROWS + 7; i++) {
    db.query(
      "INSERT INTO articles (url, guid, title, content, published_at, source_name, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
      [`https://a.test/${i}`, i % 3 ? `g${i}` : null, `Title ${i}`, `body\n${i}`, STAMP, "A news", STAMP],
    );
  }
  // A gap in the rowids, as deleted rows leave.
  db.query("DELETE FROM articles WHERE url = ?", ["https://a.test/5"]);
  // Tables the tenant's container could make, of any name and any value type.
  db.query(`CREATE TABLE ${quotedName('x"; DROP TABLE sources; --')} (i INTEGER, r REAL, t TEXT, b BLOB, n)`);
  db.query(`INSERT INTO ${quotedName('x"; DROP TABLE sources; --')} VALUES (?, ?, ?, ?, ?)`, [
    2 ** 40,
    0.5,
    "",
    new Uint8Array([0, 1, 2, 255]),
    null,
  ]);
  // A whole number in a column with no type, which some runtimes bind as a REAL.
  db.query(`INSERT INTO ${quotedName('x"; DROP TABLE sources; --')} VALUES (2, 1.5, 't', NULL, 42)`);
  // A REAL with no fraction, which JSON alone would bring back as an INTEGER, in a column with no type.
  db.query(`INSERT INTO ${quotedName('x"; DROP TABLE sources; --')} VALUES (1, 3.0, 'x', X'', CAST(7 AS REAL))`);
  db.query("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID");
  for (const k of ["b", "a", "c"]) db.query("INSERT INTO kv VALUES (?, ?)", [k, k.toUpperCase()]);
  db.query("CREATE VIEW article_titles AS SELECT title FROM articles");
  db.query("CREATE TABLE audit (url TEXT)");
  db.query("CREATE TRIGGER articles_audit AFTER INSERT ON articles BEGIN INSERT INTO audit VALUES (new.url); END");
  db.query("CREATE VIRTUAL TABLE notes USING fts5(body)");
  db.query("INSERT INTO notes (body) VALUES (?), (?)", ["first note", "second note"]);
  return { db, sql };
}

// Replaces CompressionStream with one that reports `whileWriting` bytes of output after its first
// write, or `atClose` bytes as it is closed, and nothing else, so each of the two limit checks in
// gzipLines can be reached on its own and without making any data: the dump is refused on the
// size the compressor reports. A write or the close returns once the reader has taken the chunk,
// so what the writer sees does not depend on timing.
function stubCompressor({ whileWriting = 0, atClose = 0 }) {
  vi.stubGlobal(
    "CompressionStream",
    class {
      constructor() {
        const items = [];
        let wake = () => {};
        const push = (item) => {
          items.push(item);
          wake();
        };
        const take = async () => {
          while (!items.length) await new Promise((resolve) => (wake = resolve));
          return items.shift();
        };
        const emit = (byteLength) => new Promise((consumed) => push({ chunk: { byteLength }, consumed }));
        let wrote = false;
        this.readable = {
          async *[Symbol.asyncIterator]() {
            for (;;) {
              const item = await take();
              if (!item.chunk) return;
              yield item.chunk;
              item.consumed();
            }
          },
        };
        this.writable = {
          getWriter: () => ({
            write: async () => {
              if (whileWriting && !wrote) await emit(whileWriting);
              wrote = true;
            },
            close: async () => {
              if (atClose) await emit(atClose);
              push({});
            },
            abort: async () => push({}),
          }),
        };
      }
    },
  );
}

describe("a hosted database's dump", () => {
  // A tenant's export carries the pages of a window of days ending on its own date (ADR-0066): the
  // clock is the seeded page's day, so every page the seed writes is inside it.
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(STAMP));
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  // The dump itself, with nothing left out: what a tenant's export leaves out is its own tests'.
  it("restores into an empty object with every table's rows and every schema entry as they were", async () => {
    const source = seededTenant();
    const target = tenantDb();

    const answer = await target.db.restoreDump(await dumpObject(source.db.ctx));

    expect(contents(target.sql)).toEqual(contents(source.sql));
    expect(answer.restored.articles).toBe(2 * PAGE_ROWS + 6);
    expect(answer.restored.audit).toBe(0);
    // The restored trigger is there, and fired on none of the restored rows.
    target.db.query("INSERT INTO articles (url, published_at, source_name, fetched_at) VALUES ('https://a.test/new', ?, 'A', ?)", [STAMP, STAMP]);
    expect(target.db.query("SELECT url FROM audit").rows).toEqual([{ url: "https://a.test/new" }]);
    expect(target.db.query("SELECT body FROM notes WHERE notes MATCH 'second'").rows).toEqual([{ body: "second note" }]);
  });

  it("is the same bytes for the same data, its restored copy's included", async () => {
    const source = seededTenant();
    const first = await dumpObject(source.db.ctx);
    const target = tenantDb();
    await target.db.restoreDump(first);

    expect(await dumpObject(source.db.ctx)).toEqual(first);
    expect(await dumpObject(target.db.ctx)).toEqual(first);
    // A tenant's export, which leaves rows out, is the same bytes on the same day too.
    expect(await source.db.exportDump()).toEqual(await source.db.exportDump());
  });

  it("is JSON lines: a header, each table and its rows, the schema, then an end line that counts them", async () => {
    const { db } = tenantDb();
    db.query("CREATE TABLE b (v)");
    db.query("CREATE TABLE a (id INTEGER PRIMARY KEY, v)");
    db.query("CREATE INDEX a_v ON a(v)");
    db.query("INSERT INTO a (v) VALUES (?), (?)", ["one", 1.5]);
    db.query("INSERT INTO a (v) VALUES (CAST(7 AS REAL))");
    db.query("INSERT INTO b (v) VALUES (X'00ff')");

    const lines = (await gunzip(await db.exportDump())).split("\n");

    expect(lines.map((line) => (line ? JSON.parse(line) : line))).toEqual([
      { format: DUMP_FORMAT, version: DUMP_VERSION },
      { table: "a", sql: "CREATE TABLE a (id INTEGER PRIMARY KEY, v)", columns: ["id", "v"] },
      [1, "one"],
      [2, 1.5],
      [3, { real: 7 }],
      { table: "b", sql: "CREATE TABLE b (v)", columns: ["v"] },
      [{ blob: "AP8=" }],
      { schema: "index", name: "a_v", table: "a", sql: "CREATE INDEX a_v ON a(v)" },
      { end: { tables: 2, rows: 4 } },
      "",
    ]);
  });

  it("holds every other event back while it is read, so it is one moment's data", async () => {
    const { db } = seededTenant();
    const registry = registryObject();
    // A tenant's object holds events back once as it is built, to read its erase marker.
    const built = db.ctx.blocked;

    await db.exportDump();
    await registry.exportDump();

    expect(db.ctx.blocked - built).toBe(1);
    expect(registry.ctx.blocked).toBe(1);
  });

  it("is refused past its limit compressed, without resetting the object, which keeps its rows", async () => {
    const { db, sql } = tenantDb();
    db.query("CREATE TABLE noise (b BLOB)");
    // Random bytes do not compress, so this many KiB of them is a dump past a limit of 16 KiB.
    // The limit is passed in, as MAX_DUMP_BYTES would take tens of MiB of data to pass.
    const maxBytes = 16 * 1024;
    const rows = 4 * PAGE_ROWS;
    for (let i = 0; i < rows; i++) sql.exec("INSERT INTO noise VALUES (?)", randomBytes(2 ** 10));
    const built = db.ctx.blocked;

    // Refused while it is written, or, if the compressor had not yet given its output, at its end.
    await expect(db.exportDump({ maxBytes })).rejects.toThrow(
      new RegExp(`^the dump (passed ${maxBytes} bytes compressed|is \\d+ bytes compressed, over ${maxBytes})$`),
    );

    expect(db.ctx.blocked - built).toBe(1);
    expect(db.ctx.resets).toBe(0);
    expect(db.tables()).toEqual({ noise: rows });
    // Under the default limit the same rows are a dump, so only the limit refused them.
    expect((await db.exportDump()).byteLength).toBeGreaterThan(maxBytes);
  });

  it("takes a limit below MAX_DUMP_BYTES, and no other", () => {
    expect(dumpLimit(1024)).toBe(1024);
    expect(dumpLimit(undefined)).toBe(MAX_DUMP_BYTES);
    for (const raised of [MAX_DUMP_BYTES + 1, 2 * MAX_DUMP_BYTES, Infinity, NaN, null, "1024"]) {
      expect(dumpLimit(raised)).toBe(MAX_DUMP_BYTES);
    }
  });

  it("is refused as soon as a write takes the output past the limit", async () => {
    const maxBytes = 1024;
    stubCompressor({ whileWriting: maxBytes + 1 });
    const { db } = seededTenant();

    await expect(db.exportDump({ maxBytes })).rejects.toThrow(`the dump passed ${maxBytes} bytes compressed`);

    expect(db.ctx.resets).toBe(0);
  });

  it("is refused when only the end of the output takes it past the limit", async () => {
    const maxBytes = 1024;
    stubCompressor({ atClose: maxBytes + 1 });
    const { db } = seededTenant();

    await expect(db.exportDump({ maxBytes })).rejects.toThrow(
      `the dump is ${maxBytes + 1} bytes compressed, over ${maxBytes}`,
    );

    expect(db.ctx.resets).toBe(0);
  });

  it("is refused past MAX_DUMP_BYTES however high the caller sets its limit", async () => {
    stubCompressor({ whileWriting: MAX_DUMP_BYTES + 1 });
    const { db } = seededTenant();
    for (const maxBytes of [2 * MAX_DUMP_BYTES, Infinity]) {
      await expect(db.exportDump({ maxBytes })).rejects.toThrow(`the dump passed ${MAX_DUMP_BYTES} bytes compressed`);
    }
    expect(db.ctx.resets).toBe(0);
  });

  it("throws a failed read only once the object is unblocked, so the object is not reset", async () => {
    const registry = registryObject();
    const exec = registry.ctx.storage.sql.exec;
    registry.ctx.storage.sql.exec = (statement, ...params) => {
      if (statement.startsWith("PRAGMA table_info")) throw new Error("SQLITE_IOERR: disk I/O error");
      return exec(statement, ...params);
    };

    await expect(registry.exportDump()).rejects.toThrow("SQLITE_IOERR");

    expect(registry.ctx.resets).toBe(0);
  });

  it("carries the registry's tables, which load into an empty object as they were", async () => {
    const registry = registryObject();
    registry.register("alpha", { now: new Date(STAMP) });
    registry.invite("alpha", "reader@example.com", { now: new Date(STAMP) });
    const target = tenantDb();

    await target.db.restoreDump(await registry.exportDump());

    expect(contents(target.sql)).toEqual(contents(registry.ctx.storage.sql));
    expect(target.db.query("SELECT id, status FROM tenants").rows).toEqual([{ id: "alpha", status: "active" }]);
  });

  it("is refused by an object that already holds a table, which keeps its own rows", async () => {
    const source = seededTenant();
    const target = tenantDb();
    target.db.query("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)");
    target.db.query("INSERT INTO settings VALUES ('mine', '1')");

    const answer = await target.db.restoreDump(await source.db.exportDump());

    expect(answer.refused).toMatch(/already holds 1 table/);
    expect(target.db.tables()).toEqual({ settings: 1 });
  });

  it("writes nothing when the dump is cut short or is not a dump", async () => {
    const text = await gunzip(await seededTenant().db.exportDump());
    const cut = text.split("\n").slice(0, 20).join("\n");
    const target = tenantDb();

    await expect(target.db.restoreDump(await gzip(cut))).rejects.toThrow(/cut short/);
    await expect(target.db.restoreDump(await gzip('{"format":"other","version":1}\n'))).rejects.toThrow(/not a cyris-sqlite-dump/);
    await expect(target.db.restoreDump(await gzip(text.replace('"rows":', '"rows":1')))).rejects.toThrow(/end line counts/);

    expect(target.db.tables()).toEqual({});
  });

  it("leaves out the rows a caller names, in either way a table is paged, and counts them in its end line", async () => {
    const { db } = tenantDb();
    db.query("CREATE TABLE a (id INTEGER PRIMARY KEY, v)");
    db.query("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID");
    db.query("CREATE TABLE whole (v)");
    for (let i = 1; i <= 2 * PAGE_ROWS + 3; i++) db.query("INSERT INTO a (id, v) VALUES (?, ?)", [i, i % 2 ? "drop" : null]);
    for (let i = 0; i < PAGE_ROWS + 3; i++) db.query("INSERT INTO kv VALUES (?, ?)", [`k${String(i).padStart(3, "0")}`, i % 3 ? "x" : "drop"]);
    db.query("INSERT INTO whole VALUES ('drop')");
    const drop = { where: "v = ?", params: ["drop"] };

    const bytes = await dumpObject(db.ctx, { leaveOut: { a: drop, kv: drop, missing: drop } });
    const lines = (await gunzip(bytes)).trim().split("\n").map((line) => JSON.parse(line));
    const target = tenantDb();
    const answer = await target.db.restoreDump(bytes);

    // A row the condition is NULL for, as for `v` NULL, is carried.
    const keptA = PAGE_ROWS + 1;
    const keptKv = (PAGE_ROWS + 3) - Math.ceil((PAGE_ROWS + 3) / 3);
    expect(lines.at(-1)).toEqual({ end: { tables: 3, rows: keptA + keptKv + 1, left_out: { a: PAGE_ROWS + 2, kv: Math.ceil((PAGE_ROWS + 3) / 3) } } });
    expect(answer.left_out).toEqual({ a: PAGE_ROWS + 2, kv: Math.ceil((PAGE_ROWS + 3) / 3) });
    expect(target.db.query("SELECT count(*) AS n, count(v) AS v FROM a").rows).toEqual([{ n: keptA, v: 0 }]);
    expect(target.db.query("SELECT count(*) AS n FROM kv WHERE v = 'drop'").rows).toEqual([{ n: 0 }]);
    expect(target.db.query("SELECT count(*) AS n FROM kv").rows).toEqual([{ n: keptKv }]);
    expect(target.db.query("SELECT v FROM whole").rows).toEqual([{ v: "drop" }]);
  });

  it("of a tenant leaves out the pages of issues older than its window, and keeps every other page and every issue", async () => {
    const { db } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
    const now = new Date("2026-12-04T04:00:00Z");
    const dayBefore = (days) => new Date(now.getTime() - days * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
    const first = dayBefore(LEGAL.exported_issue_days - 1);
    const older = dayBefore(LEGAL.exported_issue_days);
    const pages = {
      kept: [
        "/index.html",
        "/favicon.svg",
        "/interest.html",
        `/${dayBefore(0)}-morning.html`,
        `/${dayBefore(0)}-morning-raw.html`,
        `/${first}-evening.html`,
        `/${first}-evening-raw.html`,
        // A day ahead of UTC, as a tenant east of it dates an issue.
        "/2026-12-05-morning.html",
        // No issue of the site has this shape, so it is no issue's page.
        "/2026-01-02-noon.html",
      ],
      left: [`/${older}-morning.html`, `/${older}-morning-raw.html`, "/2026-01-02-evening.html", "/2026-01-02-evening-raw.html"],
    };
    for (const path of [...pages.left, ...pages.kept]) {
      db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, 'text/html', ?)", [path, `<p>${path}</p>`, STAMP]);
    }
    for (const date of [older, "2026-01-02", first]) {
      db.query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES (?, 'evening', '{}', 1, ?)", [date, STAMP]);
    }

    const bytes = await db.exportDump({ now });
    const end = JSON.parse((await gunzip(bytes)).trim().split("\n").at(-1)).end;
    const target = tenantDb();
    const answer = await target.db.restoreDump(bytes);

    expect(end.left_out).toEqual({ articles: 0, hosted_pages: pages.left.length });
    expect(answer.left_out).toEqual({ articles: 0, hosted_pages: pages.left.length });
    expect(answer.restored.hosted_pages).toBe(pages.kept.length);
    const paths = target.db.query("SELECT path FROM hosted_pages ORDER BY path").rows.map((row) => row.path);
    expect(paths).toEqual([...pages.kept].sort());
    expect(target.db.query("SELECT date FROM digests ORDER BY date").rows.map((row) => row.date)).toEqual(["2026-01-02", older, first]);
    // The source keeps every page: the window is the export's, never the tenant's.
    expect(db.query("SELECT count(*) AS n FROM hosted_pages").rows).toEqual([{ n: pages.kept.length + pages.left.length }]);
    // A day later the window has moved on by one day, and the same tenant's export says so.
    const later = await db.exportDump({ now: new Date(now.getTime() + 24 * 60 * 60 * 1000) });
    expect(JSON.parse((await gunzip(later)).trim().split("\n").at(-1)).end.left_out.hosted_pages).toBe(pages.left.length + 2);
  });

  it("of a tenant dates its window by the clock when it is given no day", async () => {
    const { db } = tenantDb();
    db.query(HOSTED_SCHEMA_SQL);
    db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES ('/2026-11-08-morning.html', 'p', 'text/html', ?)", [STAMP]);

    const end = async () => JSON.parse((await gunzip(await db.exportDump())).trim().split("\n").at(-1)).end;

    vi.setSystemTime(new Date("2026-11-21T23:59:59Z"));
    expect((await end()).left_out).toEqual({ articles: 0, hosted_pages: 0 });
    vi.setSystemTime(new Date("2026-11-22T00:00:00Z"));
    expect((await end()).left_out).toEqual({ articles: 0, hosted_pages: 1 });
  });

  it("of a tenant takes its window from exported_issue_days in hosted_legal.json", async () => {
    const { db } = tenantDb();
    db.query(HOSTED_SCHEMA_SQL);
    for (const date of ["2026-11-19", "2026-11-20"]) {
      db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, 'p', 'text/html', ?)", [`/${date}-morning.html`, STAMP]);
    }
    const kept = LEGAL.exported_issue_days;
    const leftOut = async () => JSON.parse((await gunzip(await db.exportDump())).trim().split("\n").at(-1)).end.left_out.hosted_pages;

    try {
      // STAMP is 2026-11-22: three days are the 20th to the 22nd, and four reach back to the 19th.
      LEGAL.exported_issue_days = 3;
      expect(await leftOut()).toBe(1);
      LEGAL.exported_issue_days = 4;
      expect(await leftOut()).toBe(0);
    } finally {
      LEGAL.exported_issue_days = kept;
    }
  });

  it("of a tenant carries its RSS buffer's table and none of its rows, and loads with that table empty", async () => {
    const source = seededTenant();
    const buffered = source.db.query("SELECT count(*) AS n FROM articles").rows[0].n;

    const bytes = await source.db.exportDump();
    const end = JSON.parse((await gunzip(bytes)).trim().split("\n").at(-1)).end;
    const target = tenantDb();
    const answer = await target.db.restoreDump(bytes);

    expect(buffered).toBe(2 * PAGE_ROWS + 6);
    expect(end.left_out).toEqual({ articles: buffered, hosted_pages: 0 });
    expect(answer.left_out).toEqual({ articles: buffered, hosted_pages: 0 });
    expect(answer.restored.articles).toBe(0);
    // Every other table, and every schema entry, the buffer's own index, view and trigger among
    // them, comes back as it was.
    const { tables: sourceTables, schema } = contents(source.sql);
    const { tables: targetTables, schema: targetSchema } = contents(target.sql);
    expect(targetSchema).toEqual(schema);
    expect(targetTables.articles).toEqual([]);
    expect({ ...targetTables, articles: [] }).toEqual({ ...sourceTables, articles: [] });
    // The next poll's rows go into the restored table, and its trigger fires on them.
    target.db.query("INSERT INTO articles (url, published_at, source_name, fetched_at) VALUES ('https://a.test/polled', ?, 'A', ?)", [STAMP, STAMP]);
    expect(target.db.query("SELECT url FROM audit").rows).toEqual([{ url: "https://a.test/polled" }]);
  });

  it("writes nothing when its end line counts rows left out of no table it carries, or no count", async () => {
    const text = await gunzip(await seededTenant().db.exportDump());
    const lines = text.trim().split("\n");
    const end = JSON.parse(lines.at(-1)).end;
    const target = tenantDb();
    for (const left_out of [{ nowhere: 1 }, { hosted_pages: -1 }, { hosted_pages: 0.5 }, [1], null]) {
      const changed = [...lines.slice(0, -1), JSON.stringify({ end: { ...end, left_out } })].join("\n");
      await expect(target.db.restoreDump(await gzip(changed))).rejects.toThrow(/left_out is not a row count/);
    }
    expect(target.db.tables()).toEqual({});
  });

  it("of the golden database is the golden file scripts/backup_to_sqlite.py is tested on", async () => {
    const { db } = tenantDb();
    for (const statement of GOLDEN_SQL) db.query(statement);

    const golden = readFileSync(new URL("./sqlite_dump_golden.jsonl", import.meta.url), "utf8");

    expect(await gunzip(await db.exportDump())).toBe(golden);
  });
});

// The golden database: a value of each kind SQLite stores, a quoted name, a foreign key named
// before its row, an index, a trigger and a view. tests/test_backup_to_sqlite.py loads its dump.
const GOLDEN_SQL = [
  "CREATE TABLE areas (id INTEGER PRIMARY KEY, name TEXT NOT NULL, merged_into INTEGER REFERENCES areas(id))",
  "INSERT INTO areas VALUES (2, 'New', NULL)",
  "INSERT INTO areas VALUES (1, 'Old', 2)",
  'CREATE TABLE "odd ""name""" (i INTEGER, r REAL, t TEXT, b BLOB, n)',
  `INSERT INTO "odd ""name""" VALUES (1099511627776, 0.25, 'line one
line "two" 一', X'00FF10', CAST(7 AS REAL))`,
  'INSERT INTO "odd ""name""" VALUES (NULL, 3.0, \'\', X\'\', 42)',
  "CREATE INDEX idx_areas_name ON areas(name)",
  "CREATE TABLE audit (id INTEGER)",
  "CREATE TRIGGER areas_audit AFTER INSERT ON areas BEGIN INSERT INTO audit VALUES (new.id); END",
  "CREATE VIEW area_names AS SELECT name FROM areas",
];
