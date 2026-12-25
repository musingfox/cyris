import assert from "node:assert/strict";
import { test } from "node:test";

import { pollFeeds } from "../src/buffer.js";

// D1's documented single-row limit; the fake throws as D1 does when a batch holds a row past it.
const D1_ROW_LIMIT = 2_000_000;
const rowBytes = (args) =>
  args.reduce((sum, v) => sum + (typeof v === "string" ? Buffer.byteLength(v, "utf8") : 0), 0);

// Each db.batch is one transaction: one row past the limit loses the whole batch.
function fakeDb() {
  const articles = [];
  const health = [];
  const db = {
    articles,
    health,
    prepare(sql) {
      const stmt = {
        sql,
        args: [],
        bind: (...args) => ({ ...stmt, args }),
        run: async () => ({ meta: { changes: 0 } }),
      };
      return stmt;
    },
    async batch(stmts) {
      for (const s of stmts) {
        if (rowBytes(s.args) > D1_ROW_LIMIT) throw new Error("D1_ERROR: string or blob too big: SQLITE_TOOBIG");
      }
      return stmts.map((s) => {
        if (s.sql.includes("INTO articles")) articles.push(s.args);
        else health.push(s.args[0]);
        return { meta: { changes: 1 } };
      });
    },
  };
  return db;
}

const item = (n, title, body) =>
  `<item><title>${title}</title><link>https://x.test/${n}</link><guid>${n}</guid>` +
  `<pubDate>${new Date().toUTCString()}</pubDate><description>${body}</description></item>`;
const rss = (items) => `<?xml version="1.0"?><rss version="2.0"><channel><title>F</title>${items.join("")}</channel></rss>`;

async function poll(feedXml, db) {
  const feeds = Object.keys(feedXml).map((name) => ({ name, url: `https://${name}.test/feed` }));
  const warnings = [];
  const saved = { fetch: globalThis.fetch, log: console.log, warn: console.warn };
  globalThis.fetch = async (url) => new Response(feedXml[new URL(url).hostname.split(".")[0]]);
  console.log = () => {};
  console.warn = (...args) => warnings.push(args.join(" "));
  try {
    await pollFeeds(db, feeds);
  } finally {
    Object.assign(globalThis, { fetch: saved.fetch });
    console.log = saved.log;
    console.warn = saved.warn;
  }
  return warnings;
}

const COL = { url: 0, title: 2, content: 3 };

test("an oversized entry is stored without content and the rest of the poll still lands", async () => {
  const db = fakeDb();
  const big = "a".repeat(2_300_000);
  const warnings = await poll(
    {
      alpha: rss([item("a1", "A one", "small a")]),
      bigfeed: rss([item("b1", "Huge post", big), item("b2", "B two", "small b")]),
      gamma: rss([item("g1", "G one", "small g")]),
    },
    db
  );
  assert.equal(db.articles.length, 4);
  const huge = db.articles.find((r) => r[COL.url] === "https://x.test/b1");
  assert.equal(huge[COL.content], "");
  assert.equal(huge[COL.title], "Huge post");
  for (const url of ["a1", "b2", "g1"]) {
    const row = db.articles.find((r) => r[COL.url] === `https://x.test/${url}`);
    assert.match(row[COL.content], /^small/);
  }
  assert.deepEqual([...db.health].sort(), ["alpha", "bigfeed", "gamma"]);
  assert.equal(warnings.filter((w) => w.includes("bigfeed")).length, 1);
  assert.ok(warnings.every((w) => !w.includes("aaaa")));
});

test("an entry whose title alone is over the limit is skipped with a warning", async () => {
  const db = fakeDb();
  const warnings = await poll(
    {
      alpha: rss([item("a1", "A one", "small a")]),
      bigfeed: rss([item("b1", "t".repeat(1_100_000), "body"), item("b2", "B two", "small b")]),
    },
    db
  );
  assert.deepEqual(
    db.articles.map((r) => r[COL.url]).sort(),
    ["https://x.test/a1", "https://x.test/b2"]
  );
  assert.deepEqual([...db.health].sort(), ["alpha", "bigfeed"]);
  const mine = warnings.filter((w) => w.includes("bigfeed"));
  assert.equal(mine.length, 1);
  assert.ok(mine[0].includes("https://x.test/b1"));
  assert.ok(!mine[0].includes("tttt"));
});

test("an oversized entry in the second batch leaves the first batch and the health record written", async () => {
  const db = fakeDb();
  const items = [];
  for (let i = 0; i < 60; i++) items.push(item(`n${i}`, `N ${i}`, i === 55 ? "z".repeat(2_300_000) : "small"));
  await poll({ many: rss(items), other: rss([item("o1", "O", "small")]) }, db);
  assert.equal(db.articles.length, 61);
  assert.equal(db.articles.find((r) => r[COL.url] === "https://x.test/n55")[COL.content], "");
  assert.deepEqual([...db.health].sort(), ["many", "other"]);
});
