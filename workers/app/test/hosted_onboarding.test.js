import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import HEADLINES from "../../../src/cyris/onboarding_headlines.json" with { type: "json" };
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import ZH_HANT from "../../../src/cyris/locales/zh-Hant.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import worker from "../src/hosted.js";
import { CARDS_TOTAL, ONBOARDING_PAGE, firstIssueKey } from "../src/hosted_onboarding.js";
import { returnTo } from "../src/hosted_login.js";
import { seedTenant } from "../src/hosted_seed.js";
import { FORM_TOKEN_HEADER, SESSION_COOKIE, formToken } from "../src/hosted_session.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter, withoutFeedback } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// The onboarding wizard on the hosted Worker (ADR-0064): an address the operator invited with no
// tenant signs in, its tenant is made and set up, and the wizard the local edition serves is served
// to it, built per catalog, with its routes answered over the tenant's own object.

const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const originOf = (path) => `https://${path.startsWith("/hosted/") ? OPERATOR_DOMAIN : DOMAIN}`;
const AT = new Date("2026-12-02T06:00:00Z");

let bound;
let ctx;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  const TENANT_RUN = { getByName: () => ({ startRun: async () => ({ started: true }) }) };
  bound = { TENANT_DB: namespace(), TENANT_RUN, MAIL };
  bound.REGISTRY = registryNamespace(bound);
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.team.example`,
    CYRIS_ACCESS_AUD: "AUD-ONBOARDING",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN,
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  // A feed is never fetched by the wizard's sources step: a fetch fails the test.
  vi.stubGlobal("fetch", async (url) => {
    throw new Error(`fetched ${url}`);
  });
  vi.spyOn(console, "log").mockImplementation(() => {});
  // The type size a served issue gets, as the runtime's rewriter adds it.
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

// A write with a session carries that session's form token and the page's Origin, as the wizard
// sends it, unless `headers` names its own.
async function call(path, { method = "GET", session, headers = {}, body, raw } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  if (session && method !== "GET" && !sent.has(FORM_TOKEN_HEADER)) sent.set(FORM_TOKEN_HEADER, await formToken(session));
  if (method !== "GET" && !sent.has("Origin")) sent.set("Origin", ORIGIN);
  let payload = raw;
  if (body !== undefined) {
    sent.set("Content-Type", "application/json");
    payload = JSON.stringify(body);
  }
  const response = await worker.fetch(new Request(`${originOf(path)}${path}`, { method, headers: sent, body: payload }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

// The address asks for a link at /login and opens it, as an invited reader does.
async function signIn(email) {
  const form = { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" };
  await call("/login", { method: "POST", headers: form, raw: new URLSearchParams({ email }).toString() });
  const token = /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text)[1];
  const confirmed = await call("/login/confirm", { method: "POST", headers: form, raw: new URLSearchParams({ token }).toString() });
  return new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(confirmed.headers.get("Set-Cookie"))[1];
}

// A new reader: invited with no tenant, signed in, their tenant made and set up.
async function newReader(email = "dee@example.com") {
  await tenantRegistry(env).inviteAddress(email);
  const session = await signIn(email);
  const [{ tenant_id: tenant }] = bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec("SELECT tenant_id FROM members WHERE email = ?", email).toArray();
  return { session, tenant, db: bound.TENANT_DB.getByName(tenant) };
}

const json = async (response) => ({ status: response.status, body: await response.json() });
const FORM_META = /<meta name="cyris-form-token" content="([0-9a-f]{64})">\n/;
const TOKEN_META = /<meta name="cyris-vote-token" content="([^"]+)">\n<\/head>/;
const untokened = (html) => withoutFeedback(html).replace(FORM_META, "").replace(TOKEN_META, "</head>");
// The catalog's entry as the wizard posts it to /api/sources: less the list's own topics.
const pick = (name) => {
  const { topics: _topics, ...source } = FEED_CATALOG.feeds.find((feed) => feed.name === name);
  return source;
};
const ISSUE = "INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES (?, ?, '{}', 0, ?)";

describe("where a new reader lands", () => {
  it("sends them from / to the wizard while their tenant has no issue, and keeps the wizard's way back to sign-in", async () => {
    const { session } = await newReader();

    const landing = await call("/", { session });

    expect(landing.status).toBe(302);
    expect(landing.headers.get("Location")).toBe(ONBOARDING_PAGE);
    expect(returnTo(ONBOARDING_PAGE, ORIGIN)).toBe(ONBOARDING_PAGE);
    const signedOut = await call(ONBOARDING_PAGE);
    expect(signedOut.headers.get("Location")).toBe(`/login?next=${encodeURIComponent(ONBOARDING_PAGE)}`);
  });

  it("sends /settings to the wizard while the tenant has no source, but not from the wizard's own Finish", async () => {
    const { session } = await newReader();

    const settings = await call("/settings", { session });
    const finished = await call("/settings?from=onboarding", { session });

    expect(settings.status).toBe(302);
    expect(settings.headers.get("Location")).toBe(ONBOARDING_PAGE);
    expect(finished.status).toBe(200);
    expect(await finished.text()).toContain("settings-nav");
  });

  it("leaves / and /settings to a tenant with an issue and a source", async () => {
    const { session, db } = await newReader();
    await call("/api/sources", { method: "POST", session, body: pick("Hacker News") });
    db.query(ISSUE, ["2026-12-01", "morning", "2026-12-01T08:05:00+00:00"]);
    db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES ('/2026-12-01-morning.html', '<html>issue</html>', 'text/html', ?)", ["2026-12-01T08:05:00+00:00"]);

    expect((await call("/", { session })).status).toBe(200);
    expect((await call("/settings", { session })).status).toBe(200);
  });
});

describe("GET /onboarding", () => {
  it("is the wizard TriageServer renders, built per catalog without the operator's steps, with the session's form token", async () => {
    const { session } = await newReader();

    const response = await call(ONBOARDING_PAGE, { session });
    const html = await response.text();

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBe("text/html; charset=utf-8");
    expect(untokened(html)).toBe(BUILT.onboarding.en.html);
    expect(FORM_META.exec(html)[1]).toBe(await formToken(session));
    expect([...html.matchAll(/<li class="label" data-step="([^"]+)">/g)].map((m) => m[1])).toEqual(["basics", "sources", "votes", "first-issue"]);
    const policy = response.headers.get("Content-Security-Policy");
    for (const hash of [...BUILT.onboarding.en.script_hashes, ...BUILT.onboarding.en.style_hashes]) expect(policy).toContain(`'${hash}'`);
    expect(policy).toContain("form-action 'none'");
  });

  it("is worded in the catalog the tenant's output language reaches", async () => {
    const { session, db } = await newReader();
    await db.saveSettings([["digest.output_language", "zh-Hant"]]);

    expect(untokened(await (await call(ONBOARDING_PAGE, { session })).text())).toBe(BUILT.onboarding["zh-Hant"].html);
  });

  it("serves the wizard's script from the build", async () => {
    const { session } = await newReader();

    const script = await call("/static/onboarding.js", { session });

    expect(script.status).toBe(200);
    expect(await script.text()).toBe(BUILT.files["/static/onboarding.js"].body);
  });
});

describe("the wizard's sources step", () => {
  it("is offered the catalog and its topics, in the tenant's words, until the tenant's first issue, whether or not it has a source", async () => {
    const { session, db } = await newReader();

    const before = await json(await call("/api/onboarding/feeds", { session }));
    await call("/api/sources", { method: "POST", session, body: pick("Hacker News") });
    const held = await json(await call("/api/onboarding/feeds", { session }));
    db.query(ISSUE, ["2026-12-01", "morning", "2026-12-01T08:05:00+00:00"]);
    const after = await json(await call("/api/onboarding/feeds", { session }));

    const offered = {
      topics: FEED_CATALOG.topics.map(({ id }) => ({ id, label: EN[`onboarding_topic.${id}`] })),
      feeds: FEED_CATALOG.feeds,
    };
    expect(before).toEqual({ status: 200, body: { awaiting: true, ...offered } });
    expect(held).toEqual({ status: 200, body: { awaiting: false, ...offered } });
    expect(after).toEqual({ status: 200, body: { awaiting: false, topics: [], feeds: [] } });
  });

  it("is offered the catalog after the first issue too while the tenant has no source left, which sends it back to the wizard", async () => {
    const { session, db } = await newReader();
    db.query(ISSUE, ["2026-12-01", "morning", "2026-12-01T08:05:00+00:00"]);

    expect((await json(await call("/api/onboarding/feeds", { session }))).body).toMatchObject({ awaiting: true, feeds: FEED_CATALOG.feeds });
  });

  it("saves a pick with the catalog's own tags and language, as the operator's seed saves one", async () => {
    const { session, db } = await newReader();
    const entry = pick("中央社即時新聞 科技新聞");

    const saved = await json(await call("/api/sources", { method: "POST", session, body: entry }));

    expect(saved).toMatchObject({ status: 200, body: { ok: true, name: entry.name } });
    const [{ config }] = db.query("SELECT config FROM sources WHERE name = ?", [entry.name]).rows;
    const { name: _name, url: _url, ...catalogConfig } = entry;
    expect(JSON.parse(config)).toEqual(catalogConfig);
  });

  it("still refuses tags on a feed the catalog does not list, or other tags on one it does", async () => {
    const { session } = await newReader();

    const own = await json(await call("/api/sources", { method: "POST", session, body: { name: "Mine", url: "https://mine.example.org/feed", tags: ["news"] } }));
    const retagged = await json(await call("/api/sources", { method: "POST", session, body: { ...pick("Hacker News"), tags: ["mine"] } }));

    expect(own).toMatchObject({ status: 400, body: { field: "tags" } });
    expect(retagged).toMatchObject({ status: 400, body: { field: "tags" } });
  });

  it("checks a pasted feed by the Sources tab's rules, fetches nothing, and names it by its host apart from every taken name", async () => {
    const { session } = await newReader();
    const check = (url, taken = []) => call("/api/onboarding/feed-check", { method: "POST", session, body: { url, taken } });

    const fresh = await json(await check(" https://blog.example.org/feed.xml "));
    const clash = await json(await check("https://blog.example.org/feed.xml", [{ name: "blog.example.org", url: "https://other.example/feed" }]));
    const again = await json(await check("https://blog.example.org/feed.xml", [{ name: "Blog", url: "https://blog.example.org/feed.xml" }]));
    const local = await json(await check("http://localhost/feed"));
    const notUrl = await json(await check("feed please"));

    expect(fresh).toEqual({ status: 200, body: { ok: true, name: "blog.example.org", url: "https://blog.example.org/feed.xml" } });
    expect(clash.body).toMatchObject({ ok: true, name: "blog.example.org 2" });
    expect(again).toEqual({ status: 409, body: { ok: false, error: EN["feed_check.already_listed"].replace("{$name}", "Blog"), name: "Blog" } });
    expect(local).toMatchObject({ status: 422, body: { ok: false, error: EN["hosted_settings.refused_url_local"] } });
    expect(notUrl).toMatchObject({ status: 422, body: { ok: false, error: EN["feed_check.not_a_url"] } });
  });

  it("checks no feed once the tenant has its first issue: onboarding is over, and the settings page adds one", async () => {
    const { session, db } = await newReader();
    db.query(ISSUE, ["2026-12-01", "morning", "2026-12-01T08:05:00+00:00"]);

    const checked = await json(await call("/api/onboarding/feed-check", { method: "POST", session, body: { url: "https://blog.example.org/feed.xml", taken: [] } }));

    expect(checked).toEqual({ status: 409, body: { ok: false, error: EN["onboarding_api.onboarding_done"] } });
  });

  it("answers the opening's sample headlines", async () => {
    const { session } = await newReader();

    expect(await json(await call("/api/onboarding/headlines", { session }))).toEqual({ status: 200, body: { headlines: HEADLINES.headlines } });
  });
});

describe("the first issue's key", () => {
  // A local time and the hours, as the wizard's last step reads them.
  const key = (local, hours) => firstIssueKey({ date: local.slice(0, 10), hour: Number(local.slice(11, 13)) }, hours);

  it("is today's morning once a tenant's one hour has begun, else yesterday's, so no tick today stores over it", () => {
    expect(key("2026-12-02T08:00", ["08:00"])).toEqual({ date: "2026-12-02", period: "morning" });
    expect(key("2026-12-02T23:00", ["08:00"])).toEqual({ date: "2026-12-02", period: "morning" });
    expect(key("2026-12-02T07:00", ["08:00"])).toEqual({ date: "2026-12-01", period: "morning" });
    expect(key("2026-12-01T00:00", ["00:00"])).toEqual({ date: "2026-12-01", period: "morning" });
    expect(key("2026-03-01T05:00", ["06:00"])).toEqual({ date: "2026-02-28", period: "morning" });
  });

  it("is ADR-0020's own rule for the two hours an operator may allow", () => {
    expect(key("2026-12-02T20:00", ["07:00", "19:00"])).toEqual({ date: "2026-12-02", period: "evening" });
    expect(key("2026-12-02T08:00", ["07:00", "19:00"])).toEqual({ date: "2026-12-02", period: "morning" });
    expect(key("2026-12-02T06:00", ["07:00", "19:00"])).toEqual({ date: "2026-12-01", period: "evening" });
  });
});

describe("the wizard's first-issue step", () => {
  it("names the key, the hours and zone, and what the tenant holds, in the registry's zone", async () => {
    const { session, tenant, db } = await newReader();
    await tenantRegistry(env).setSchedule(tenant, { times: ["15:00"], timeZone: "Asia/Taipei" });

    // 06:00 UTC is 14:00 in Taipei, before the hour: yesterday's morning.
    const before = await json(await call("/api/onboarding/first-issue", { session }));
    await call("/api/sources", { method: "POST", session, body: pick("Hacker News") });
    vi.setSystemTime(new Date("2026-12-02T07:00:00Z"));
    db.query(ISSUE, ["2026-12-02", "morning", "2026-12-02T07:00:00+00:00"]);
    db.query("INSERT INTO digest_runs (finished_at, status, period, dry_run, fetched, summary) VALUES (?, 'ok', 'morning', 0, 3, ?)", [
      "2026-12-02T07:00:00+00:00",
      JSON.stringify({ digest_url: `${ORIGIN}/20261202-1`, failed_sources: ["Gone"] }),
    ]);
    db.query("INSERT INTO digest_runs (finished_at, status, period, dry_run, fetched, summary) VALUES (?, 'ok', 'morning', 1, 3, '{}')", ["2026-12-02T07:01:00+00:00"]);
    const after = await json(await call("/api/onboarding/first-issue", { session }));

    expect(before).toEqual({
      status: 200,
      body: { ok: true, date: "2026-12-01", period: "morning", today: "2026-12-02", published: false, sources: 0, timezone: "Asia/Taipei", hours: ["15:00"], run: null },
    });
    expect(after.body).toEqual({
      ok: true,
      date: "2026-12-02",
      period: "morning",
      today: "2026-12-02",
      published: true,
      sources: 1,
      timezone: "Asia/Taipei",
      hours: ["15:00"],
      run: { id: 1, finished_at: "2026-12-02T07:00:00+00:00", status: "ok", period: "morning", digest_url: `${ORIGIN}/20261202-1`, error: null, failed_sources: ["Gone"] },
    });
  });

  it("tells a reader of a failed run a catalog line, and logs nothing on a read (ADR-0035)", async () => {
    const { session, tenant, db } = await newReader();
    await tenantRegistry(env).setSchedule(tenant, { times: ["15:00"], timeZone: "Asia/Taipei" });
    await db.saveSettings([["digest.output_language", "zh-Hant"]]);
    const raw = "401 invalid x-api-key sk-ant-operator-secret";
    db.query("INSERT INTO digest_runs (finished_at, status, period, dry_run, fetched, summary) VALUES (?, 'error', 'morning', 0, 3, ?)", [
      "2026-12-02T07:00:00+00:00",
      JSON.stringify({ error: raw }),
    ]);
    const logs = ["log", "warn", "error"].map((level) => vi.spyOn(console, level).mockImplementation(() => {}));

    const { body } = await json(await call("/api/onboarding/first-issue", { session }));

    expect(body.run.error).toBe(ZH_HANT["onboarding_api.run_failed"].text);
    expect(JSON.stringify(body)).not.toContain("sk-ant");
    expect(logs.flatMap((spy) => spy.mock.calls.flat()).join(" ")).not.toContain("sk-ant");
    logs.forEach((spy) => spy.mockRestore());
  });

  it("starts the first issue as a run the registry queues, with the key the step names, while the tenant has no issue", async () => {
    const { session, tenant } = await newReader();
    await tenantRegistry(env).setSchedule(tenant, { times: ["08:00"], timeZone: "UTC" });
    await call("/api/sources", { method: "POST", session, body: pick("Hacker News") });
    const { body: plan } = await json(await call("/api/onboarding/first-issue", { session }));

    const started = await json(await call(`/run?period=${plan.period}&date=${plan.date}`, { method: "POST", session }));
    const twice = await json(await call(`/run?period=${plan.period}&date=${plan.date}`, { method: "POST", session }));

    expect(started).toMatchObject({ status: 202, body: { ok: true, started: true, queued: { tenant_id: tenant, period: "morning", date: "2026-12-01", origin: "onboarding" } } });
    expect(twice).toEqual({ status: 409, body: { ok: false, error: EN["onboarding_api.run_live"] } });
    expect((await tenantRegistry(env).runs(tenant)).map((run) => run.origin)).toEqual(["onboarding"]);
  });

  it("starts none once the tenant has an issue, for a date that is not today or yesterday, or without the page's form token", async () => {
    const { session, tenant, db } = await newReader();
    await tenantRegistry(env).setSchedule(tenant, { times: ["08:00"], timeZone: "UTC" });
    const start = (query, headers) => call(`/run?${query}`, { method: "POST", session, headers });

    const stale = await json(await start("period=morning&date=2026-11-29"));
    const noPeriod = await json(await start("period=noon&date=2026-12-02"));
    const noToken = await json(await start("period=morning&date=2026-12-02", { [FORM_TOKEN_HEADER]: "0".repeat(64) }));
    const elsewhere = await json(await start("period=morning&date=2026-12-02", { Origin: "https://evil.example" }));
    db.query(ISSUE, ["2026-12-01", "morning", "2026-12-01T08:05:00+00:00"]);
    const made = await json(await start("period=morning&date=2026-12-01"));

    expect(stale).toEqual({ status: 400, body: { ok: false, error: EN["onboarding_api.run_stale"] } });
    expect(noPeriod).toEqual({ status: 400, body: { ok: false, error: EN["onboarding_api.run_stale"] } });
    expect(noToken).toMatchObject({ status: 403, body: { ok: false, reason: "form_token" } });
    expect(elsewhere).toMatchObject({ status: 403, body: { ok: false, reason: "cross_origin" } });
    expect(made).toEqual({ status: 409, body: { ok: false, error: EN["onboarding_api.first_issue_made"] } });
    expect(await tenantRegistry(env).runs(tenant)).toEqual([]);
  });

  it("words its refusals in the tenant's catalog", async () => {
    const { session, tenant, db } = await newReader();
    await db.saveSettings([["digest.output_language", "zh-Hant"]]);
    await tenantRegistry(env).setSchedule(tenant, { times: ["08:00"], timeZone: "UTC" });

    const stale = await json(await call("/run?period=morning&date=2026-11-29", { method: "POST", session }));

    expect(stale.body.error).toBe(ZH_HANT["onboarding_api.run_stale"].text);
  });
});

// A feed's XML: one item per `[slug, age in days]`, dated that long before now.
function rss(feed, items) {
  const entries = items
    .map(
      ([slug, days]) =>
        `<item><title>${feed} ${slug}</title><link>https://${feed}.example/${slug}</link>` +
        `<guid>${feed}-${slug}</guid><pubDate>${new Date(Date.now() - days * 86400_000).toUTCString()}</pubDate>` +
        `<description>&lt;p&gt;${feed} ${slug} body&lt;/p&gt;</description></item>`,
    )
    .join("");
  return `<?xml version="1.0"?><rss version="2.0"><channel><title>${feed}</title>${entries}</channel></rss>`;
}

// The tenant's three own feeds, each served by host: north six items, south two, east none.
const FEEDS = { north: [6, 5, 4, 3, 2, 1], south: [2, 1], east: [] };
function serveFeeds(feeds = FEEDS) {
  const fetched = [];
  vi.stubGlobal("fetch", async (url) => {
    const host = new URL(url).hostname.split(".")[0];
    fetched.push(host);
    return new Response(rss(host, (feeds[host] ?? []).map((days, i) => [`item${i}`, days])));
  });
  return fetched;
}
const addFeed = (session, host) =>
  call("/api/sources", { method: "POST", session, body: { name: `${host} news`, url: `https://${host}.example/feed`, tags: [] } });

describe("the wizard's votes step", () => {
  it("polls the tenant's own feeds now and deals each one's older half, three a feed at most, alternating feeds", async () => {
    const { session } = await newReader();
    for (const host of Object.keys(FEEDS)) await addFeed(session, host);
    const fetched = serveFeeds();

    const dealt = await json(await call("/api/onboarding/cards", { method: "POST", session, body: {} }));

    expect(fetched.sort()).toEqual(["east", "north", "south"]);
    const card = (host, i, days) => ({
      url: `https://${host}.example/item${i}`,
      title: `${host} item${i}`,
      source: `${host} news`,
      excerpt: `${host} item${i} body`,
      published_at: new Date(Date.now() - days * 86400_000).toISOString(),
    });
    expect(dealt).toEqual({
      status: 200,
      body: {
        ok: true,
        sources: 3,
        // north's oldest three of six, south's oldest one of two, alternating; east had none.
        cards: [card("north", 0, 6), card("south", 0, 2), card("north", 1, 5), card("north", 2, 4)],
        empty: ["east news"],
        poll_error: null,
      },
    });
  });

  it("polls no feed it polled in the last ten minutes, and polls again for one added since", async () => {
    const { session } = await newReader();
    await addFeed(session, "north");
    const fetched = serveFeeds();
    const deal = () => call("/api/onboarding/cards", { method: "POST", session, body: {} });

    await deal();
    vi.setSystemTime(new Date(AT.getTime() + 9 * 60_000));
    await deal();
    await addFeed(session, "south");
    await deal();
    vi.setSystemTime(new Date(AT.getTime() + 30 * 60_000));
    await deal();

    expect(fetched).toEqual(["north", "north", "south", "north", "south"]);
  });

  it("deals from what the buffer holds when the poll fails, tells a catalog line and logs the raw error (ADR-0035)", async () => {
    const { session, db } = await newReader();
    await addFeed(session, "north");
    await db.saveSettings([["digest.output_language", "zh-Hant"]]);
    const raw = "fetch https://user:feed-secret@north.example/rss failed";
    vi.spyOn(db, "pollRss").mockImplementation(() => {
      throw new Error(raw);
    });
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});

    const dealt = await json(await call("/api/onboarding/cards", { method: "POST", session, body: {} }));

    expect(dealt.body).toMatchObject({ ok: true, sources: 1, cards: [], empty: ["north news"], poll_error: ZH_HANT["onboarding_api.poll_failed"].text });
    expect(JSON.stringify(dealt.body)).not.toContain("feed-secret");
    expect(warn.mock.calls.flat().join(" ")).toContain(raw);
    warn.mockRestore();
  });

  it("queues a vote on each marked card, which no run has stored yet, and names the cards gone from the buffer", async () => {
    const { session, db } = await newReader();
    for (const host of ["north", "south"]) await addFeed(session, host);
    serveFeeds();
    const { body: dealt } = await json(await call("/api/onboarding/cards", { method: "POST", session, body: {} }));
    const [first, second] = dealt.cards.map((one) => one.url);
    const gone = "https://north.example/gone";

    const voted = await json(
      await call("/api/onboarding/votes", {
        method: "POST",
        session,
        body: { votes: [{ url: first, vote: "up" }, { url: second, vote: "down" }, { url: gone, vote: "up" }] },
      }),
    );

    expect(voted).toEqual({ status: 200, body: { ok: true, accepted: [first], rejected: [second], missing: [gone] } });
    expect(db.query("SELECT url, vote FROM hosted_votes ORDER BY id").rows).toEqual([
      { url: first, vote: "up" },
      { url: second, vote: "down" },
    ]);
    expect(db.query("SELECT count(*) AS n FROM stored_articles").rows[0].n).toBe(0);
  });

  it("refuses votes none of which is in the buffer, and a body that is not a list of distinct votes", async () => {
    const { session, db } = await newReader();
    const vote = (body) => call("/api/onboarding/votes", { method: "POST", session, body });
    const url = "https://north.example/gone";

    const allGone = await json(await vote({ votes: [{ url, vote: "up" }] }));
    const twice = await json(await vote({ votes: [{ url, vote: "up" }, { url, vote: "down" }] }));
    const empty = await json(await vote({ votes: [] }));
    const deep = await json(await vote({ votes: [{ url, vote: "deep" }] }));

    expect(allGone).toEqual({ status: 409, body: { ok: false, error: EN["onboarding_api.votes_gone"], missing: [url] } });
    for (const refusal of [twice, empty, deep]) expect(refusal).toEqual({ status: 400, body: { ok: false, error: EN["onboarding_api.votes_refused"] } });
    expect(db.query("SELECT count(*) AS n FROM hosted_votes").rows[0].n).toBe(0);
  });

  it("refuses more votes than one deal has cards, and queues none of them", async () => {
    const { session, db } = await newReader();
    const votes = Array.from({ length: CARDS_TOTAL + 1 }, (_, i) => ({ url: `https://north.example/item${i}`, vote: "up" }));

    const voted = await json(await call("/api/onboarding/votes", { method: "POST", session, body: { votes } }));

    expect(voted).toEqual({ status: 400, body: { ok: false, error: EN["onboarding_api.votes_refused"] } });
    expect(db.query("SELECT count(*) AS n FROM hosted_votes").rows[0].n).toBe(0);
  });

  it("deals no cards and queues no vote once the tenant has its first issue: its issues take the votes", async () => {
    const { session, db } = await newReader();
    await addFeed(session, "north");
    const fetched = serveFeeds();
    const { body: dealt } = await json(await call("/api/onboarding/cards", { method: "POST", session, body: {} }));
    fetched.length = 0;
    db.query(ISSUE, ["2026-12-01", "morning", "2026-12-01T08:05:00+00:00"]);

    const cards = await json(await call("/api/onboarding/cards", { method: "POST", session, body: {} }));
    const votes = await json(await call("/api/onboarding/votes", { method: "POST", session, body: { votes: [{ url: dealt.cards[0].url, vote: "up" }] } }));

    for (const refused of [cards, votes]) expect(refused).toEqual({ status: 409, body: { ok: false, error: EN["onboarding_api.onboarding_done"] } });
    expect(fetched).toEqual([]);
    expect(db.query("SELECT count(*) AS n FROM hosted_votes").rows[0].n).toBe(0);
  });

  it("leaves a page's vote held to the tenant's stored articles: only the votes step queues a buffered one", async () => {
    const { session, db } = await newReader();
    await addFeed(session, "north");
    serveFeeds();
    const { body: dealt } = await json(await call("/api/onboarding/cards", { method: "POST", session, body: {} }));
    const [card] = dealt.cards;

    expect(db.recordVote({ url: card.url, vote: "up" })).toMatchObject({ status: 404 });
    expect(db.recordVote({ url: card.url, vote: "up" }, { buffered: true })).toEqual({ queued: true });
  });

  it("refuses both routes without the page's form token, or from another site", async () => {
    const { session } = await newReader();

    for (const path of ["/api/onboarding/cards", "/api/onboarding/votes"]) {
      const noToken = await json(await call(path, { method: "POST", session, body: {}, headers: { [FORM_TOKEN_HEADER]: "0".repeat(64) } }));
      const elsewhere = await json(await call(path, { method: "POST", session, body: {}, headers: { Origin: "https://evil.example" } }));
      expect(noToken.body, path).toMatchObject({ ok: false, reason: "form_token" });
      expect(elsewhere.body, path).toMatchObject({ ok: false, reason: "cross_origin" });
    }
  });
});

describe("going through the wizard again", () => {
  it("makes no second tenant and no second database, whatever it saves again", async () => {
    const { session, tenant } = await newReader();
    const objects = () => [...bound.TENANT_DB.objects.keys()].sort();
    const tenants = async () => (await tenantRegistry(env).tenants()).map((row) => row.id);
    const walk = async () => {
      await call(ONBOARDING_PAGE, { session });
      await call("/api/settings/values", { method: "POST", session, body: { values: { "digest.output_language": "en" } } });
      await call("/api/settings/schedule", { method: "POST", session, body: { times: ["09:00"] } });
      await call("/api/onboarding/feeds", { session });
      await call("/api/sources", { method: "POST", session, body: pick("Hacker News") });
      await call("/api/onboarding/first-issue", { session });
    };

    await walk();
    const once = { objects: objects(), tenants: await tenants() };
    vi.setSystemTime(new Date(AT.getTime() + 2 * 60_000));
    await signIn("dee@example.com");
    await walk();

    expect(once).toEqual({ objects: [tenant], tenants: [tenant] });
    expect({ objects: objects(), tenants: await tenants() }).toEqual(once);
    expect(bound.TENANT_DB.getByName(tenant).query("SELECT count(*) AS n FROM sources").rows[0].n).toBe(1);
  });
});

describe("a tenant whose deletion is pending", () => {
  it("is refused every wizard route, as the settings routes refuse it", async () => {
    const { session, tenant } = await newReader();
    const registry = bound.REGISTRY.getByName(REGISTRY_NAME);
    registry.ctx.storage.sql.exec("UPDATE tenants SET status = 'pending_deletion', status_before_deletion = 'active', deletion_due_at = '2026-12-16T06:00:00+00:00' WHERE id = ?", tenant);

    for (const [path, method] of [["/api/onboarding/feeds", "GET"], ["/api/onboarding/first-issue", "GET"], ["/run?period=morning&date=2026-12-02", "POST"]]) {
      const answer = await json(await call(path, { method, session }));
      expect(answer, path).toMatchObject({ status: 409, body: { ok: false, reason: "deletion_pending" } });
    }
  });
});

// The operator's seeded tenants are untouched by any of it: they have sources and issues.
describe("an operator's seeded tenant", () => {
  it("is offered no catalog once it has an issue, and its first issue is no reader's to start once it has one", async () => {
    await tenantRegistry(env).register("alpha");
    const db = bound.TENANT_DB.getByName("alpha");
    await seedTenant({ db, tenant: "alpha", schemaSql: SCHEMA_SQL, hostedSchemaSql: HOSTED_SCHEMA_SQL, startingValues: STARTING_VALUES, seed: SEED, catalog: FEED_CATALOG, schedule: { times: ["08:00"], timeZone: "UTC" } });
    await tenantRegistry(env).invite("alpha", "ana@example.com");
    const session = await signIn("ana@example.com");
    db.query(ISSUE, ["2026-12-01", "morning", "2026-12-01T08:05:00+00:00"]);

    expect((await json(await call("/api/onboarding/feeds", { session }))).body).toEqual({ awaiting: false, topics: [], feeds: [] });
  });
});
