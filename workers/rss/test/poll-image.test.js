import assert from "node:assert/strict";
import { test } from "node:test";

import worker from "../src/index.js";
import { d1Sqlite } from "./d1-sqlite.js";

const AUTH = { Authorization: "Bearer t" };

// The schema is applied once per isolate, and node --test runs each file in its own process, so
// this file's one test is the first to reach it. A fresh module through a query-string import
// would do the same, but node's coverage then counts that instance as a separate file and
// reports one of them at random.

test("a poll stores the image its feed names for an entry", async () => {
  const DB = d1Sqlite();
  DB.raw.exec("CREATE TABLE sources (name TEXT, url TEXT, type TEXT)");
  DB.raw.exec("INSERT INTO sources VALUES ('Pics', 'https://pics.test/feed', 'rss')");
  const feed = `<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>
    <item><title>P</title><link>https://pics.test/1</link><pubDate>${new Date().toUTCString()}</pubDate>
    <media:thumbnail url="https://pics.test/1.jpg"/></item></channel></rss>`;
  const saved = { fetch: globalThis.fetch, log: console.log };
  globalThis.fetch = async () => new Response(feed);
  console.log = () => {};
  try {
    await worker.fetch(
      new Request("https://rss.example/poll", { method: "POST", headers: AUTH }),
      { DB, RSS_TOKEN: "t" }
    );
  } finally {
    globalThis.fetch = saved.fetch;
    console.log = saved.log;
  }
  const rows = DB.raw.prepare("SELECT url, image_url FROM articles").all();
  assert.deepEqual(
    rows.map((r) => [r.url, r.image_url]),
    [["https://pics.test/1", "https://pics.test/1.jpg"]]
  );
});
