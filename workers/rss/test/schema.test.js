import assert from "node:assert/strict";
import { test } from "node:test";

import worker from "../src/index.js";
import { d1Sqlite } from "./d1-sqlite.js";

const AUTH = { Authorization: "Bearer t" };

// The shape `articles` had before `image_url`, as production's buffer still holds it.
const OLD_ARTICLES = `CREATE TABLE articles (url TEXT PRIMARY KEY, guid TEXT,
  title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', author TEXT,
  published_at TEXT NOT NULL, source_name TEXT NOT NULL, fetched_at TEXT NOT NULL)`;

function columns(DB) {
  return DB.raw
    .prepare("PRAGMA table_info('articles')")
    .all()
    .map((c) => c.name);
}

// The schema is applied once per isolate, and node --test runs each file in its own process, so
// this file's one test is the first to reach it. A fresh module through a query-string import
// would do the same, but node's coverage then counts that instance as a separate file and
// reports one of them at random.

test("a buffer created before image_url gains the column and keeps its rows", async () => {
  const DB = d1Sqlite();
  DB.raw.exec(OLD_ARTICLES);
  DB.raw.exec(
    `INSERT INTO articles VALUES ('https://e.test/1', NULL, 'kept', '', NULL,
      '2026-10-01T00:00:00.000Z', 'Feed', '2026-10-01T00:00:00.000Z')`
  );
  const response = await worker.fetch(
    new Request(
      "https://rss.example/articles?after=2026-09-30T00:00:00.000Z&before=2026-10-02T00:00:00.000Z",
      { headers: AUTH }
    ),
    { DB, RSS_TOKEN: "t" }
  );
  assert.equal(response.status, 200);
  assert.ok(columns(DB).includes("image_url"));
  assert.deepEqual(
    (await response.json()).map((r) => [r.title, r.image_url]),
    [["kept", null]]
  );
});
