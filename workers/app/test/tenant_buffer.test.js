import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { env } from "cloudflare:workers";
import worker from "../src/hosted.js";
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import POLICY from "../src/hosted_settings_policy.json" with { type: "json" };
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, drainAlarms, namespace, registryNamespace, tenantDb } from "./sql_storage.js";

// The hosted Worker's hourly tick, hosted.js itself, polling each tenant's feeds into its own
// buffer over real SQLite. Feeds are answered by a stub fetch; TENANT_RUN records each start, and
// how many buffer rows its tenant held at that moment.

const HOUR = 3600_000;
const DAY = 24 * HOUR;
const STAMP = "2026-11-18T00:00:00+00:00";
const DIGEST_HOUR = new Date("2026-11-18T08:00:00Z");

// A feed's XML: one item per `[slug, age in ms]`, dated that long before now.
function rss(feed, items) {
  const entries = items
    .map(
      ([slug, age]) =>
        `<item><title>${feed} ${slug}</title><link>https://${feed}.test/${slug}</link>` +
        `<guid>${feed}-${slug}</guid><pubDate>${new Date(Date.now() - age).toUTCString()}</pubDate>` +
        `<description>${feed} body</description></item>`,
    )
    .join("");
  return `<?xml version="1.0"?><rss version="2.0"><channel><title>${feed}</title>${entries}</channel></rss>`;
}

// `feeds` maps a feed's host name to the items it serves, or to an HTTP status it fails with.
function feedServer(feeds) {
  const fetched = [];
  const fetch = async (url) => {
    const host = new URL(url).hostname.split(".")[0];
    fetched.push(host);
    const answer = feeds[host];
    if (typeof answer === "number") return new Response("", { status: answer });
    return new Response(rss(host, answer ?? [["one", HOUR]]));
  };
  return { fetch, fetched };
}

function bindings() {
  const TENANT_DB = namespace();
  const starts = [];
  const TENANT_RUN = {
    getByName(tenant) {
      return {
        startRun: async (args) => {
          starts.push({ tenant, args, buffered: rows(TENANT_DB, tenant).length });
          return { started: true, tenant };
        },
      };
    },
  };
  const bound = { TENANT_DB, TENANT_RUN, starts };
  bound.REGISTRY = registryNamespace(bound);
  return bound;
}

// The tick, then the registry's alarm, which starts the runs the tick queued.
async function tick(bound) {
  await worker.scheduled();
  await drainAlarms(bound.REGISTRY.getByName(REGISTRY_NAME));
}

// A tenant's database as the seed leaves it: both schemas, a schedule due at 08:00 and 20:00 UTC,
// and an RSS source per feed host. `hostedSchema: false` is a tenant seeded before the buffer.
function seeded(TENANT_DB, tenant, feeds, { hostedSchema = true } = {}) {
  const db = TENANT_DB.getByName(tenant);
  db.query(SCHEMA_SQL);
  if (hostedSchema) db.query(HOSTED_SCHEMA_SQL);
  for (const [key, value] of [
    ["general.digest_schedule", ["08:00", "20:00"]],
    ["general.timezone", "UTC"],
  ]) {
    db.query("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)", [key, JSON.stringify(value), STAMP]);
  }
  for (const feed of feeds) {
    db.query("INSERT INTO sources (name, url, type, config) VALUES (?, ?, 'rss', '{}')", [
      `${feed} news`,
      `https://${feed}.test/feed`,
    ]);
  }
  return db;
}

const hasBuffer = (TENANT_DB, tenant) =>
  TENANT_DB.getByName(tenant)
    .query("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'articles'")
    .rows.length === 1;

// A tenant's buffer rows, oldest URL first; none when it has no buffer.
const rows = (TENANT_DB, tenant) =>
  hasBuffer(TENANT_DB, tenant)
    ? TENANT_DB.getByName(tenant).query("SELECT url, source_name, fetched_at FROM articles ORDER BY url").rows
    : [];

const urls = (TENANT_DB, tenant) => rows(TENANT_DB, tenant).map((row) => row.url);

describe("the hosted tick polls each tenant's feeds into its own buffer", () => {
  let bound;
  let logs;
  beforeEach(() => {
    bound = bindings();
    Object.assign(env, bound);
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(DIGEST_HOUR);
    logs = [];
    vi.spyOn(console, "log").mockImplementation((...args) => logs.push(args));
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    for (const key of Object.keys(env)) delete env[key];
  });

  // Registered, scheduled at 08:00 and 20:00 UTC unless `scheduled` is false, and with its one
  // reader invited unless `reader` is false.
  const register = async (tenant, status, { scheduled = true, reader = true } = {}) => {
    await tenantRegistry(env).register(tenant, { status });
    if (scheduled) await tenantRegistry(env).setSchedule(tenant, { times: ["08:00", "20:00"], timeZone: "UTC", maxDigestTimes: 2 });
    if (reader) await tenantRegistry(env).invite(tenant, `reader@${tenant}.example`);
  };
  const serve = (feeds) => {
    const server = feedServer(feeds);
    vi.stubGlobal("fetch", server.fetch);
    return server;
  };

  it("gives two tenants with different feeds only their own feeds' entries", async () => {
    await register("alpha");
    await register("bravo");
    seeded(bound.TENANT_DB, "alpha", ["north", "east"]);
    seeded(bound.TENANT_DB, "bravo", ["south"]);
    serve({});

    await tick(bound);

    expect(urls(bound.TENANT_DB, "alpha")).toEqual(["https://east.test/one", "https://north.test/one"]);
    expect(urls(bound.TENANT_DB, "bravo")).toEqual(["https://south.test/one"]);
    expect(rows(bound.TENANT_DB, "alpha").map((row) => row.source_name)).toEqual(["east news", "north news"]);
  });

  it("gives two tenants subscribed to one feed each its entries, fetched once per tenant", async () => {
    await register("alpha");
    await register("bravo");
    seeded(bound.TENANT_DB, "alpha", ["shared", "north"]);
    seeded(bound.TENANT_DB, "bravo", ["shared"]);
    const server = serve({});

    await tick(bound);

    expect(urls(bound.TENANT_DB, "alpha")).toEqual(["https://north.test/one", "https://shared.test/one"]);
    expect(urls(bound.TENANT_DB, "bravo")).toEqual(["https://shared.test/one"]);
    expect(server.fetched.filter((host) => host === "shared")).toHaveLength(2);
  });

  it("polls neither a paused tenant nor one the registry never heard of", async () => {
    await register("alpha");
    await register("paused", "paused");
    seeded(bound.TENANT_DB, "alpha", ["north"]);
    seeded(bound.TENANT_DB, "paused", ["quiet"]);
    seeded(bound.TENANT_DB, "stranger", ["unasked"]);
    const server = serve({});

    await tick(bound);

    expect(server.fetched).toEqual(["north"]);
    expect(rows(bound.TENANT_DB, "paused")).toEqual([]);
    expect(rows(bound.TENANT_DB, "stranger")).toEqual([]);
    expect(bound.starts.map((start) => start.tenant)).toEqual(["alpha"]);
  });

  it("leaves the other tenant's buffer filled and its run started when one tenant's poll fails", async () => {
    await register("alpha");
    await register("broken");
    await register("unseeded", undefined, { scheduled: false });
    seeded(bound.TENANT_DB, "alpha", ["north"]);
    seeded(bound.TENANT_DB, "broken", ["east"]);
    bound.TENANT_DB.getByName("broken").pollRss = async () => {
      throw new Error("the object was reset");
    };
    serve({});

    await tick(bound);

    expect(urls(bound.TENANT_DB, "alpha")).toEqual(["https://north.test/one"]);
    const failed = logs.filter(([line]) => line === "rss poll failed").map(([, detail]) => detail);
    expect(failed).toEqual(
      expect.arrayContaining([
        { tenant: "broken", error: "the object was reset" },
        { tenant: "unseeded", error: expect.stringContaining("could not read sources") },
      ]),
    );
    // A failed poll still lets its tenant's run start, on what its buffer already holds; an
    // unseeded tenant has no schedule in the registry, so it starts nothing, and no table was made for it.
    expect(bound.starts.map((start) => start.tenant).sort()).toEqual(["alpha", "broken"]);
    expect(hasBuffer(bound.TENANT_DB, "unseeded")).toBe(false);
  });

  it("records a failing feed in that tenant's feed_health, and only there", async () => {
    await register("alpha");
    await register("bravo");
    seeded(bound.TENANT_DB, "alpha", ["north", "down"]);
    seeded(bound.TENANT_DB, "bravo", ["south"]);
    serve({ down: 503 });

    await tick(bound);

    const health = (tenant) =>
      bound.TENANT_DB.getByName(tenant)
        .query("SELECT name, consecutive_failures, last_error FROM feed_health ORDER BY name").rows;
    expect(health("alpha")).toEqual([
      { name: "down news", consecutive_failures: 1, last_error: "HTTP 503" },
      { name: "north news", consecutive_failures: 0, last_error: null },
    ]);
    expect(health("bravo")).toEqual([{ name: "south news", consecutive_failures: 0, last_error: null }]);
    expect(urls(bound.TENANT_DB, "alpha")).toEqual(["https://north.test/one"]);
  });

  it("polls before it starts a run, so the run that tick starts sees the hour's entries", async () => {
    await register("alpha");
    seeded(bound.TENANT_DB, "alpha", ["north"]);
    serve({ north: [["first", HOUR], ["second", 2 * HOUR]] });

    await tick(bound);

    expect(bound.starts).toEqual([{ tenant: "alpha", args: { period: "morning", date: "2026-11-18", run: { id: 1, attempt: 1 } }, buffered: 2 }]);
    // Stamped when the poll started, which is before the run's window closes.
    expect(rows(bound.TENANT_DB, "alpha").map((row) => row.fetched_at)).toEqual([
      DIGEST_HOUR.toISOString(),
      DIGEST_HOUR.toISOString(),
    ]);
  });

  it("polls off the digest hours too, and starts nothing then", async () => {
    await register("alpha");
    seeded(bound.TENANT_DB, "alpha", ["north"]);
    serve({});
    vi.setSystemTime(new Date("2026-11-18T13:00:00Z"));

    await tick(bound);

    expect(urls(bound.TENANT_DB, "alpha")).toEqual(["https://north.test/one"]);
    expect(bound.starts).toEqual([]);
  });

  it("queues no run for a scheduled tenant with no source, which waits for onboarding, and still runs one with sources", async () => {
    await register("alpha");
    await register("waiting");
    seeded(bound.TENANT_DB, "alpha", ["north"]);
    seeded(bound.TENANT_DB, "waiting", []);
    serve({});

    await tick(bound);

    expect(bound.starts.map((start) => start.tenant)).toEqual(["alpha"]);
    expect(logs).toContainEqual(["waiting for onboarding: no source, so no run is queued", { tenant: "waiting" }]);
    expect(logs.filter(([line]) => line === "rss poll").map(([, detail]) => detail.tenant).sort()).toEqual(["alpha", "waiting"]);
  });

  it("queues no run for a tenant whose poll failed when it has no source, or its sources cannot be read either", async () => {
    await register("alpha");
    await register("waiting");
    await register("unreadable");
    seeded(bound.TENANT_DB, "alpha", ["north"]);
    seeded(bound.TENANT_DB, "waiting", []);
    seeded(bound.TENANT_DB, "unreadable", ["east"]);
    for (const tenant of ["alpha", "waiting", "unreadable"]) {
      bound.TENANT_DB.getByName(tenant).pollRss = async () => {
        throw new Error("the object was reset");
      };
    }
    bound.TENANT_DB.getByName("unreadable").query = () => {
      throw new Error("the object was reset");
    };
    serve({});

    await tick(bound);

    // alpha's sources are read once its poll fails, and its run starts on its buffer as before.
    expect(bound.starts.map((start) => start.tenant)).toEqual(["alpha"]);
    expect(logs).toContainEqual(["waiting for onboarding: no source, so no run is queued", { tenant: "waiting" }]);
    expect(logs).toContainEqual(["sources not read after a failed poll; nothing queued", { tenant: "unreadable" }]);
  });

  it("polls a tenant with no reader and queues none of its runs, as once its reader is revoked, and runs it again once one is invited", async () => {
    await register("alpha");
    await register("orphan");
    seeded(bound.TENANT_DB, "alpha", ["north"]);
    seeded(bound.TENANT_DB, "orphan", ["south"]);
    await tenantRegistry(env).revoke("orphan", "reader@orphan.example");
    serve({});

    await tick(bound);

    expect(bound.starts.map((start) => start.tenant)).toEqual(["alpha"]);
    expect(urls(bound.TENANT_DB, "orphan")).toEqual(["https://south.test/one"]);
    expect(logs).toContainEqual(["no reader: polled, no run queued", { tenant: "orphan" }]);

    await tenantRegistry(env).invite("orphan", "new@orphan.example");
    vi.setSystemTime(new Date(DIGEST_HOUR.getTime() + 12 * HOUR));
    await tick(bound);
    expect(bound.starts.map((start) => start.tenant)).toContain("orphan");
  });

  it("counts a tenant with newsletter sources alone as one that has sources", async () => {
    await register("letters");
    const db = seeded(bound.TENANT_DB, "letters", []);
    db.query("INSERT INTO sources (name, url, type, config) VALUES ('Letter', NULL, 'newsletter', ?)", [JSON.stringify({ lane: "read", email_match: "from:letter@news.example" })]);
    serve({});

    await tick(bound);

    expect(bound.starts.map((start) => start.tenant)).toEqual(["letters"]);
  });

  it("gives a tenant seeded before the buffer existed its table at the next tick", async () => {
    await register("alpha");
    seeded(bound.TENANT_DB, "alpha", ["north"], { hostedSchema: false });
    expect(hasBuffer(bound.TENANT_DB, "alpha")).toBe(false);
    serve({});

    await tick(bound);

    expect(urls(bound.TENANT_DB, "alpha")).toEqual(["https://north.test/one"]);
  });

  it("gives a tenant seeded before the reading record existed its reading_views table at the next tick", async () => {
    await register("alpha");
    const db = seeded(bound.TENANT_DB, "alpha", ["north"]);
    db.query("DROP TABLE reading_views");
    const held = () => db.query("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'reading_views'").rows.length === 1;
    expect(held()).toBe(false);
    serve({});

    await tick(bound);

    expect(held()).toBe(true);
  });

  it("gives a removed feed's row to the feed that carries the entry now, and a kept feed's to no other", async () => {
    await register("alpha");
    const db = seeded(bound.TENANT_DB, "alpha", ["north", "south"]);
    const iso = (ms) => new Date(ms).toISOString();
    const carried = ({ url }) => url.startsWith("https://north.test/");
    const at = iso(DIGEST_HOUR.getTime() - HOUR);
    const seed = "INSERT INTO articles (url, title, content, published_at, source_name, fetched_at) VALUES (?, '', '', ?, ?, ?)";
    db.query(seed, ["https://north.test/was-removed", at, "a removed feed", at]);
    db.query(seed, ["https://north.test/is-kept", at, "south news", at]);
    serve({ north: [["was-removed", HOUR], ["is-kept", HOUR]] });

    await tick(bound);

    expect(rows(bound.TENANT_DB, "alpha").filter(carried)).toEqual([
      { url: "https://north.test/is-kept", source_name: "south news", fetched_at: at },
      { url: "https://north.test/was-removed", source_name: "north news", fetched_at: at },
    ]);
  });

  it("keeps workers/rss's rules: the retention window, one row a URL and the prune", async () => {
    await register("alpha");
    const db = seeded(bound.TENANT_DB, "alpha", ["north"]);
    const iso = (ms) => new Date(ms).toISOString();
    const now = DIGEST_HOUR.getTime();
    const seed = "INSERT INTO articles (url, title, content, published_at, source_name, fetched_at) VALUES (?, '', '', ?, 'north news', ?)";
    db.query(seed, ["https://north.test/stale", iso(now - DAY), iso(now - 9 * DAY)]);
    db.query(seed, ["https://north.test/late", iso(now - 10 * DAY), iso(now - DAY)]);
    serve({ north: [["new", HOUR], ["history", 9 * DAY]] });

    await tick(bound);
    vi.setSystemTime(new Date(now + HOUR));
    await tick(bound);

    // The feed's 9-day-old entry never entered; the row buffered 9 days ago was pruned; the
    // row its feed dated 10 days back but buffered yesterday stays; the new entry, seen twice,
    // is one row stamped by the first poll.
    expect(rows(bound.TENANT_DB, "alpha")).toEqual([
      { url: "https://north.test/late", source_name: "north news", fetched_at: iso(now - DAY) },
      { url: "https://north.test/new", source_name: "north news", fetched_at: iso(now) },
    ]);
    const polls = logs.filter(([line]) => line === "rss poll").map(([, detail]) => detail);
    expect(polls.map((poll) => poll.written)).toEqual([1, 0]);
  });

  describe("the archive's content", () => {
    const iso = (ms) => new Date(ms).toISOString();
    const now = DIGEST_HOUR.getTime();
    const archive = (db, url, { age, triaged = null, content = "the full feed text" }) =>
      db.query(
        "INSERT INTO stored_articles (url, title, content, published_at, source_name, source_lane, first_seen_at, triaged_at) VALUES (?, ?, ?, ?, 'north news', 'read', ?, ?)",
        [url, `title of ${url}`, content, iso(now - age), iso(now - age), triaged],
      );
    const stored = (db) => db.query("SELECT url, title, content, triaged_at FROM stored_articles ORDER BY url").rows;

    it("clears the content of an untriaged row first seen over 30 days ago, and nothing else of it", async () => {
      await register("alpha");
      const db = seeded(bound.TENANT_DB, "alpha", ["north"]);
      archive(db, "https://north.test/old", { age: 31 * DAY });
      archive(db, "https://north.test/old-human", { age: 31 * DAY, triaged: iso(now - 20 * DAY) });
      archive(db, "https://north.test/young", { age: 29 * DAY });
      serve({});

      await tick(bound);

      expect(stored(db)).toEqual([
        { url: "https://north.test/old", title: "title of https://north.test/old", content: "", triaged_at: null },
        { url: "https://north.test/old-human", title: "title of https://north.test/old-human", content: "the full feed text", triaged_at: iso(now - 20 * DAY) },
        { url: "https://north.test/young", title: "title of https://north.test/young", content: "the full feed text", triaged_at: null },
      ]);
      expect(logs.filter(([line]) => line === "rss poll").map(([, detail]) => detail.content_cleared)).toEqual([1]);
    });

    it("clears at most one batch a poll, oldest first, and finishes the rest at the next", async () => {
      await register("alpha");
      const db = seeded(bound.TENANT_DB, "alpha", ["north"]);
      const batch = LEGAL.content_clear_batch;
      for (let i = 0; i < batch + 2; i++) archive(db, `https://north.test/old-${String(i).padStart(4, "0")}`, { age: 60 * DAY - i * HOUR });
      serve({});
      const left = () => db.query("SELECT count(*) AS n FROM stored_articles WHERE content != ''").rows[0].n;

      await tick(bound);
      expect(left()).toBe(2);
      // The two it left are the newest of the old rows.
      expect(db.query("SELECT url FROM stored_articles WHERE content != '' ORDER BY url").rows.map((row) => row.url)).toEqual([
        `https://north.test/old-${String(batch).padStart(4, "0")}`,
        `https://north.test/old-${String(batch + 1).padStart(4, "0")}`,
      ]);

      vi.setSystemTime(new Date(now + HOUR));
      await tick(bound);
      expect(left()).toBe(0);
    });

    it("takes its age and its batch from content_kept_days and content_clear_batch in hosted_legal.json", async () => {
      await register("alpha");
      const db = seeded(bound.TENANT_DB, "alpha", ["north"]);
      for (const age of [12, 11, 9]) archive(db, `https://north.test/${age}-days`, { age: age * DAY });
      serve({});
      const { content_kept_days: days, content_clear_batch: batch } = LEGAL;
      const cleared = () => db.query("SELECT url FROM stored_articles WHERE content = '' ORDER BY url").rows.map((row) => row.url);

      try {
        LEGAL.content_kept_days = 10;
        LEGAL.content_clear_batch = 1;
        await tick(bound);
        // One row a poll, the oldest first, and never one younger than ten days.
        expect(cleared()).toEqual(["https://north.test/12-days"]);
        vi.setSystemTime(new Date(now + HOUR));
        await tick(bound);
        vi.setSystemTime(new Date(now + 2 * HOUR));
        await tick(bound);
        expect(cleared()).toEqual(["https://north.test/11-days", "https://north.test/12-days"]);
      } finally {
        Object.assign(LEGAL, { content_kept_days: days, content_clear_batch: batch });
      }
    });
  });

  it("logs one measurement line per tick: feeds, feed requests and its own object calls", async () => {
    await register("alpha");
    await register("bravo");
    seeded(bound.TENANT_DB, "alpha", ["north", "east", "west"]);
    seeded(bound.TENANT_DB, "bravo", ["south"]);
    serve({ west: 500 });

    await tick(bound);

    const ticks = logs.filter(([line]) => line === "hosted tick").map(([, detail]) => detail);
    expect(ticks).toEqual([
      {
        tenants: 2,
        polled: 2,
        failed_polls: 0,
        queued: 2,
        feeds: 4,
        feed_fetches: 4,
        max_tenant_fetches: 3,
        written: 3,
        // The registry, then per tenant its poll, the date's issues and its queued run; the schedule
        // is the registry row's, and a digest hour reads no digest_runs.
        object_calls: 1 + 2 * 3,
        wall_ms: expect.any(Number),
      },
    ]);
    const polls = logs.filter(([line]) => line === "rss poll").map(([, detail]) => detail);
    expect(polls).toContainEqual({ tenant: "alpha", feeds: 3, fetches: 3, entries: 2, fresh: 2, written: 2, failed_feeds: 1, skipped_feeds: 0, content_cleared: 0 });
  });
});

// The poll's own hold on a tenant's feeds (tenant_buffer.js `heldPoll`, ADR-0040), on one
// tenant's object: what each feed URL answers is `routes[url]`, a feed's XML, a status, or
// `{ redirect: location }`; every request is kept with the options it was made with.
describe("a hosted tenant's poll holds each feed to the source rules", () => {
  const OWN = "cyris-hosted.example.workers.dev";
  let requests;

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(DIGEST_HOUR);
    vi.spyOn(console, "log").mockImplementation(() => {});
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  function serve(routes) {
    requests = [];
    vi.stubGlobal("fetch", async (url, init) => {
      requests.push({ url: String(url), redirect: init?.redirect });
      const answer = routes[String(url)];
      if (answer === undefined) return new Response("", { status: 404 });
      if (typeof answer === "number") return new Response("", { status: answer });
      if (answer.redirect) return new Response(null, { status: 302, headers: { Location: answer.redirect } });
      if (answer.stream) return new Response(answer.stream);
      return new Response(answer);
    });
  }

  function tenantWith(urls) {
    const { db } = tenantDb();
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
    urls.forEach((url, i) =>
      db.query("INSERT INTO sources (name, url, type, config) VALUES (?, ?, 'rss', '{}')", [`feed ${String(i).padStart(2, "0")}`, url]),
    );
    return db;
  }

  const feed = (host) => rss(host, [["one", HOUR]]);

  it("follows a feed's redirects by hand, each one asked only after its URL passes", async () => {
    serve({
      "https://old.example/feed": { redirect: "https://new.example/feed" },
      "https://new.example/feed": { redirect: "/rss" },
      "https://new.example/rss": feed("new"),
    });
    const db = tenantWith(["https://old.example/feed"]);

    const polled = await db.pollRss({ ownHosts: [OWN] });

    expect(polled.failures).toEqual([]);
    expect(polled.written).toBe(1);
    expect(requests.map((r) => [r.url, r.redirect])).toEqual([
      ["https://old.example/feed", "manual"],
      ["https://new.example/feed", "manual"],
      ["https://new.example/rss", "manual"],
    ]);
  });

  it.each([
    ["the metadata address", "http://169.254.169.254/latest/meta-data"],
    ["localhost", "http://localhost:8080/admin"],
    ["the hosted Worker itself", `https://${OWN}/hosted/spend`],
    ["another workers.dev name", "https://cyris-rss.someone.workers.dev/articles"],
    ["a non-http scheme", "file:///etc/passwd"],
  ])("never asks a redirect to %s", async (_name, target) => {
    serve({ "https://feed.example/rss": { redirect: target } });
    const db = tenantWith(["https://feed.example/rss"]);

    const polled = await db.pollRss({ ownHosts: [OWN] });

    expect(polled.failures).toHaveLength(1);
    expect(requests.map((r) => r.url)).toEqual(["https://feed.example/rss"]);
  });

  it("never asks a stored URL the write rules refuse, whoever wrote the row", async () => {
    serve({ "https://ok.example/feed": feed("ok") });
    const db = tenantWith(["http://10.0.0.1/feed", "https://ok.example/feed", `https://${OWN}/t/bravo/`]);

    const polled = await db.pollRss({ ownHosts: [OWN] });

    expect(requests.map((r) => r.url)).toEqual(["https://ok.example/feed"]);
    expect(polled.failures).toHaveLength(2);
  });

  it("fails a feed that redirects more than the policy's hops", async () => {
    const hops = POLICY.poll.max_redirects;
    const routes = {};
    for (let i = 0; i <= hops; i++) routes[`https://hop.example/${i}`] = { redirect: `https://hop.example/${i + 1}` };
    routes[`https://hop.example/${hops + 1}`] = feed("hop");
    serve(routes);
    const within = { ...routes, [`https://hop.example/${hops}`]: feed("hop") };

    const over = await tenantWith(["https://hop.example/0"]).pollRss();
    serve(within);
    const at = await tenantWith(["https://hop.example/0"]).pollRss();

    expect(over.failures).toHaveLength(1);
    expect(over.failures[0]).toContain(`more than ${hops} redirects`);
    expect(at.failures).toEqual([]);
  });

  it("fails a feed whose body passes the policy's bytes, declared or not, reading no further", async () => {
    const max = POLICY.poll.max_feed_bytes;
    let pulled = 0;
    const endless = new ReadableStream({
      pull(controller) {
        pulled += 1 << 20;
        controller.enqueue(new Uint8Array(1 << 20).fill(32));
      },
    });
    serve({ "https://big.example/feed": { stream: endless }, "https://ok.example/feed": feed("ok") });

    const polled = await tenantWith(["https://big.example/feed", "https://ok.example/feed"]).pollRss();

    expect(polled.failures).toEqual([`feed 00: Error: feed over ${max} bytes`]);
    expect(polled.written).toBe(1);
    expect(pulled).toBeLessThanOrEqual(max + 2 * (1 << 20));
  });

  it("polls the first feeds by name up to the policy's cap, and logs the ones it skipped", async () => {
    const warn = vi.mocked(console.warn);
    const count = POLICY.max_sources + 2;
    const urls = Array.from({ length: count }, (_, i) => `https://f${i}.example/feed`);
    serve(Object.fromEntries(urls.map((url, i) => [url, feed(`f${i}`)])));

    const polled = await tenantWith(urls).pollRss();

    expect(requests).toHaveLength(POLICY.max_sources);
    expect(polled.fetches).toBe(POLICY.max_sources);
    expect(polled.skipped).toBe(2);
    expect(warn).toHaveBeenCalledWith("rss poll skipped feeds past the source cap", {
      cap: POLICY.max_sources,
      skipped: [`feed ${POLICY.max_sources}`, `feed ${POLICY.max_sources + 1}`],
    });
  });
});
