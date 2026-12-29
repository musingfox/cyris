import assert from "node:assert/strict";
import { test } from "node:test";

import { pollFeeds } from "../src/buffer.js";
import { d1Sqlite } from "./d1-sqlite.js";

// Feeds are built from bytes: no non-UTF-8 text is written in this file.
const NI_HAO_BIG5 = [0xa7, 0x41, 0xa6, 0x6e]; // 你好
const NI_HAO = "\u4f60\u597d";

function database() {
  const DB = d1Sqlite();
  DB.raw.exec(
    "CREATE TABLE articles (url TEXT PRIMARY KEY, guid TEXT, title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', author TEXT, published_at TEXT NOT NULL, source_name TEXT NOT NULL, fetched_at TEXT NOT NULL, image_url TEXT);" +
      "CREATE TABLE feed_health (name TEXT PRIMARY KEY, consecutive_failures INTEGER NOT NULL DEFAULT 0, last_error TEXT, last_failed_at TEXT, last_ok_at TEXT);"
  );
  return DB;
}

const ascii = (s) => [...Buffer.from(s, "latin1")];

// A one-entry feed whose title is `title` bytes, behind `declaration`.
const feed = (declaration, title, prefix = []) =>
  Buffer.from([
    ...prefix,
    ...ascii(`${declaration}<rss version="2.0"><channel><title>F</title><item><title>`),
    ...title,
    ...ascii(
      `</title><link>https://x.test/p</link><guid>p</guid><pubDate>${new Date().toUTCString()}</pubDate></item></channel></rss>`
    ),
  ]);

async function titleOf(body, contentType, held) {
  const saved = { fetch: globalThis.fetch, log: console.log, warn: console.warn };
  globalThis.fetch = async () => new Response(body, contentType ? { headers: { "Content-Type": contentType } } : {});
  console.log = console.warn = () => {};
  try {
    const DB = database();
    const result = await pollFeeds(DB, [{ name: "F", url: "https://x.test/feed" }], held ? { held } : {});
    assert.deepEqual(result.failures, []);
    assert.equal(result.written, 1);
    return DB.raw.prepare("SELECT title FROM articles").get().title;
  } finally {
    Object.assign(globalThis, { fetch: saved.fetch });
    Object.assign(console, { log: saved.log, warn: saved.warn });
  }
}

const held = { maxRedirects: 1, maxBytes: 4096, refuse: () => null };

test("a Big5 feed declared by its Content-Type is decoded as Big5", async () => {
  const body = feed('<?xml version="1.0"?>', NI_HAO_BIG5);
  assert.equal(await titleOf(body, "application/rss+xml; charset=big5"), NI_HAO);
});

test("a Big5 feed declared only in its XML declaration is decoded as Big5", async () => {
  const body = feed('<?xml version="1.0" encoding="Big5"?>', NI_HAO_BIG5);
  assert.equal(await titleOf(body, "application/rss+xml"), NI_HAO);
});

test("a Big5 feed on the held path is decoded as Big5", async () => {
  const body = feed('<?xml version="1.0" encoding="big5"?>', NI_HAO_BIG5);
  assert.equal(await titleOf(body, "text/xml", held), NI_HAO);
});

test("an encoding name the runtime does not know falls back to UTF-8 without an error", async () => {
  const utf8 = [...Buffer.from(NI_HAO, "utf8")];
  const body = feed('<?xml version="1.0" encoding="no-such-charset"?>', utf8);
  assert.equal(await titleOf(body, "application/rss+xml"), NI_HAO);
  assert.equal(await titleOf(body, "text/xml", held), NI_HAO);
  assert.equal(await titleOf(feed('<?xml version="1.0"?>', utf8), "text/xml; charset=no-such-charset"), NI_HAO);
});

test("a UTF-8 byte-order mark is not part of the text", async () => {
  const utf8 = [...Buffer.from(NI_HAO, "utf8")];
  const body = feed('<?xml version="1.0"?>', utf8, [0xef, 0xbb, 0xbf]);
  assert.equal(await titleOf(body, "application/rss+xml"), NI_HAO);
  assert.equal(await titleOf(body, "application/rss+xml", held), NI_HAO);
});

test("an XML declaration of utf-16 over bytes that are ASCII-readable is read as UTF-8", async () => {
  const utf8 = [...Buffer.from(NI_HAO, "utf8")];
  const body = feed('<?xml version="1.0" encoding="utf-16"?>', utf8);
  assert.equal(await titleOf(body, "application/rss+xml"), NI_HAO);
  assert.equal(await titleOf(body, "application/rss+xml", held), NI_HAO);
});
