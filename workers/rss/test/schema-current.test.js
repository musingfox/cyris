import assert from "node:assert/strict";
import { test } from "node:test";

import worker from "../src/index.js";
import { d1Sqlite } from "./d1-sqlite.js";

// The schema is applied once per isolate, and node --test runs each file in its own process, so
// this file's one test is the first to reach it. A fresh module through a query-string import
// would do the same, but node's coverage then counts that instance as a separate file and
// reports one of them at random.

// Every table and index an earlier isolate left, `articles` in the shape it has had since
// `image_url`: the schema is applied over them.
const CURRENT_SCHEMA = `
  CREATE TABLE articles (url TEXT PRIMARY KEY, guid TEXT,
    title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', author TEXT,
    published_at TEXT NOT NULL, source_name TEXT NOT NULL, fetched_at TEXT NOT NULL, image_url TEXT);
  CREATE INDEX idx_articles_published_at ON articles(published_at);
  CREATE INDEX idx_articles_fetched_at ON articles(fetched_at);
  CREATE TABLE feed_health (name TEXT PRIMARY KEY, consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT, last_failed_at TEXT, last_ok_at TEXT);`;

function columns(DB) {
  return DB.raw
    .prepare("PRAGMA table_info('articles')")
    .all()
    .map((c) => c.name);
}

test("a buffer that already has image_url is left as it is", async () => {
  const DB = d1Sqlite();
  DB.raw.exec(CURRENT_SCHEMA);
  const before = columns(DB);
  const response = await worker.fetch(
    new Request("https://rss.example/stats", { headers: { Authorization: "Bearer t" } }),
    { DB, RSS_TOKEN: "t" }
  );
  assert.equal(response.status, 200);
  assert.deepEqual(columns(DB), before);
});
