import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import ZH_HANT from "../../../src/cyris/locales/zh-Hant.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import POLICY from "../src/hosted_settings_policy.json" with { type: "json" };
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import FONTS from "../src/shared_fonts.build.json" with { type: "json" };
import RULES from "../../../src/cyris/feed_health_rules.json" with { type: "json" };
import worker from "../src/hosted.js";
import { seedTenant } from "../src/hosted_seed.js";
import { QUIET_DAYS, UNHEALTHY_FAILURE_STREAK, findings } from "../src/hosted_feed_health.js";
import { refusalText, translator } from "../src/hosted_settings.js";
import { CHECK_DEADLINE_MS } from "../src/hosted_feed_check.js";
import { checkSettings } from "../src/hosted_settings_rules.js";
import { handleSharedSettings, hostedValues, isSharedPath, sharedPagePolicy } from "../src/hosted_shared_settings.js";
import { FORM_TOKEN_HEADER, SESSION_COOKIE, formToken, tokenHash } from "../src/hosted_session.js";
import { TenantDb } from "../src/tenant_db.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import CASES from "./shared_settings_cases.json" with { type: "json" };
import RULE_CASES from "./hosted_settings_cases.json" with { type: "json" };
import { ATOM_FEED, EMPTY_FEED, answer, fakeTimers, feedServer, hang, htmlPage, pastDeadline } from "./feed_server.js";
import { FakeHTMLRewriter, withoutFeedback } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace, tenantDb } from "./sql_storage.js";

// The shared settings page on the hosted Worker (ADR-0043): built from settings.html.j2, served
// to a session under its own policy, and answering the contract TriageServer answers, from the
// cases tests/test_shared_settings_cases.py runs against TriageServer.

// The hosted Worker's reader host, and its operator host, which serves only the operator's routes.
const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
// Where a request for `path` goes: an operator's /hosted/ route to the operator host, any other to
// the reader host.
const originOf = (path) => `https://${path.startsWith("/hosted/") ? OPERATOR_DOMAIN : DOMAIN}`;
const STATIC_DIR = new URL("../../../src/cyris/entrypoints/static/", import.meta.url);

let bound;
let ctx;
// The web a new feed's check reads: every address an empty feed, unless a test serves another.
let server;
const serve = (answers = {}) => {
  server = feedServer(answers);
  vi.stubGlobal("fetch", server.fetch);
};

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-24T06:00:00Z"));
  serve();
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL };
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.team.example`,
    CYRIS_ACCESS_AUD: "AUD-SHARED",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN,
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  // A page served to a session carries its vote token and the feedback link, which workerd's
  // HTMLRewriter puts in <head> and the site bar.
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
  const registry = tenantRegistry(env);
  for (const tenant of ["alpha", "bravo"]) {
    await registry.register(tenant);
    await seedTenant({
      db: bound.TENANT_DB.getByName(tenant),
      tenant,
      schemaSql: SCHEMA_SQL,
      hostedSchemaSql: HOSTED_SCHEMA_SQL,
      startingValues: STARTING_VALUES,
      seed: SEED,
      catalog: FEED_CATALOG,
      schedule: { times: ["08:00"], timeZone: "UTC" },
    });
    await registry.setSchedule(tenant, { times: ["07:00"], timeZone: "Asia/Taipei" });
  }
  await registry.invite("alpha", "ana@example.com");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  for (const key of Object.keys(env)) delete env[key];
});

// A write with a session carries that session's form token, as the page it was served sends it,
// unless `headers` names one of its own.
async function call(path, { method = "GET", session, headers = {}, body, raw } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  if (session && method !== "GET" && method !== "HEAD" && !sent.has(FORM_TOKEN_HEADER)) sent.set(FORM_TOKEN_HEADER, await formToken(session));
  let payload = raw;
  if (body !== undefined) {
    sent.set("Content-Type", "application/json");
    payload = JSON.stringify(body);
  }
  const response = await worker.fetch(new Request(`${originOf(path)}${path}`, { method, headers: sent, body: payload }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

async function signIn(email = "ana@example.com") {
  const form = { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" };
  await call("/login", { method: "POST", headers: form, raw: new URLSearchParams({ email }).toString() });
  const token = /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text)[1];
  const confirmed = await call("/login/confirm", { method: "POST", headers: form, raw: new URLSearchParams({ token }).toString() });
  return new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(confirmed.headers.get("Set-Cookie"))[1];
}

// A save from the page itself: a same-origin fetch, which carries the page's Origin.
const save = (session, body, headers = { Origin: ORIGIN }, path = "/api/settings/values") => call(path, { method: "POST", session, headers, body });
const SEEDS = "vote_similarity.max_seeds";
const ENABLED = "vote_similarity.enabled";
// The keys of the vote form a tenant writes, which only its route saves.
const VOTE_FORM = [ENABLED, SEEDS];
const saveHours = (session, body, headers = { Origin: ORIGIN }) => call("/api/settings/schedule", { method: "POST", session, headers, body });
const settingsOf = (tenant) => bound.TENANT_DB.getByName(tenant).settings();
const rowsOf = async (tenant) =>
  (await bound.TENANT_DB.getByName(tenant).query("SELECT key, value FROM settings ORDER BY key")).rows;
const sha256 = (text) => `sha256-${createHash("sha256").update(text, "utf8").digest("base64")}`;
// The page as served to a session, less the form and vote tokens the Worker puts in it, which is
// the build's.
const TOKEN_META = /<meta name="cyris-vote-token" content="([^"]+)">\n<\/head>/;
const FORM_META = /<meta name="cyris-form-token" content="([0-9a-f]{64})">\n/;
const untokened = (html) => withoutFeedback(html).replace(FORM_META, "").replace(TOKEN_META, "</head>");

describe("GET /settings", () => {
  it("is the page TriageServer renders, built per catalog, in the tenant's", async () => {
    const session = await signIn();

    const response = await call("/settings", { session });

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBe("text/html; charset=utf-8");
    expect(untokened(await response.text())).toBe(BUILT.pages.en.html);
    expect(Object.keys(BUILT.pages).sort()).toEqual(["en", "zh-Hant"]);
  });

  // So its capability probe is answered as a digest page's is, and the site bar shows a signed-in
  // reader its Archive and Settings links (the owner's rule, 2026-11-24).
  it("carries the session's vote token, as a page the run wrote does, and no request without a session gets one", async () => {
    const session = await signIn();

    const html = await (await call("/settings", { session })).text();
    const head = await call("/settings", { method: "HEAD", session });
    const signedOut = await call("/settings");

    const [, token] = TOKEN_META.exec(html) ?? [];
    expect(token).toBeTruthy();
    expect(html.match(/<meta name="cyris-vote-token" content=/g)).toHaveLength(1);
    expect(await tenantRegistry(env).voteSession(token)).toMatchObject({ tenant_id: "alpha" });
    expect(head.status).toBe(200);
    expect(signedOut.status).toBe(302);
    for (const response of [head, signedOut]) expect(await response.text()).not.toContain('<meta name="cyris-vote-token" content=');
    expect(BUILT.pages.en.html).not.toContain('<meta name="cyris-vote-token" content=');
  });

  it("is worded in the catalog the tenant's output language reaches", async () => {
    const session = await signIn();
    await bound.TENANT_DB.getByName("alpha").saveSettings([["digest.output_language", "zh-Hant"]]);

    const html = await (await call("/settings", { session })).text();

    expect(untokened(html)).toBe(BUILT.pages["zh-Hant"].html);
    expect(html).toContain('<html lang="zh-Hant">');
    expect(html).toContain('<meta name="i18n-catalog" content="/static/i18n/zh-Hant.json">');
  });

  it("runs under a policy of its own: this Worker's /static/ and the hashes of its own inline blocks", async () => {
    const session = await signIn();

    const response = await call("/settings", { session });
    const policy = response.headers.get("Content-Security-Policy");
    const html = await response.text();

    expect(policy).toBe(sharedPagePolicy(ORIGIN, BUILT.pages.en));
    expect(policy).not.toContain("sandbox");
    expect(policy).not.toContain("unsafe-inline");
    const directive = (name) => policy.split("; ").find((part) => part.startsWith(`${name} `));
    const inline = (tag) => [...html.matchAll(new RegExp(`<${tag}>([\\s\\S]*?)</${tag}>`, "g"))].map((match) => `'${sha256(match[1])}'`);
    expect(directive("script-src")).toBe(`script-src ${ORIGIN}/static/ ${inline("script").join(" ")}`);
    expect(directive("style-src")).toBe(`style-src ${ORIGIN}/static/ ${inline("style").join(" ")}`);
    expect(directive("font-src")).toBe(`font-src ${ORIGIN}/static/`);
    expect(policy).not.toContain("fonts.g");
    for (const fixed of ["default-src 'none'", "connect-src 'self'", "form-action 'none'", "base-uri 'none'", "frame-ancestors 'none'"]) {
      expect(policy.split("; ")).toContain(fixed);
    }
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(response.headers.get("Referrer-Policy")).toBe("no-referrer");
  });

  it("is served only after the session check, to the tenant the session names: none signs in first", async () => {
    const session = await signIn();
    await bound.TENANT_DB.getByName("bravo").saveSettings([["digest.output_language", "zh-Hant"]]);

    const signedOut = await call("/settings");
    const own = await call("/settings", { session });

    expect(signedOut.status).toBe(302);
    expect(signedOut.headers.get("Location")).toBe("/login?next=%2Fsettings");
    // bravo's language is not alpha's reader's: the page is alpha's.
    expect(untokened(await own.text())).toBe(BUILT.pages.en.html);
  });

  it("is the tenant's one settings page: the stub's path, the old page's routes and the old /t/<tenant>/ site are gone", async () => {
    const session = await signIn();
    const before = await stateOf("alpha");
    const sources = await sourceRows("alpha");
    const old = [
      ["/settings-next"],
      ["/settings/"],
      ["/t/alpha/settings"],
      ["/t/alpha/settings-next"],
      ["/t/alpha/api/settings", { "digest.style_prompt": "Old route" }],
      ["/t/alpha/api/sources", { name: "Old route", url: "https://old.example/feed" }],
      ["/t/alpha/api/sources/delete", { name: "Hacker News" }],
    ];

    for (const [path, body] of old) {
      // What any path no route serves answers, whatever the method.
      const read = await call(path, { session });
      expect(read.status, path).toBe(404);
      expect(await read.json(), path).toEqual({ error: "not found" });
      if (body) expect((await call(path, { method: "POST", session, headers: { Origin: ORIGIN }, body })).status, path).toBe(404);
    }
    expect(await stateOf("alpha")).toEqual(before);
    expect(await sourceRows("alpha")).toEqual(sources);
  });

  // The page's Sign out, which the probe opens for a signed-in hosted reader
  // (tests/test_local_pages.py runs the probe on this Worker's answer).
  it("links Sign out to the sign-out, which ends the session the page was served to", async () => {
    const session = await signIn();
    const page = `${ORIGIN}/settings`;
    const html = await (await call("/settings", { session })).text();

    const [, href, words] = /<a class="label signout-link" href="([^"]+)" hidden>([^<]+)<\/a>/.exec(html) ?? [];
    expect(words).toBe(EN["site.sign_out"]);
    const out = new URL(href, page).pathname;
    expect(await (await call(out, { session })).text()).toContain('<form method="post" action="/logout">');
    const ended = await call(out, { method: "POST", session, headers: { Origin: ORIGIN } });

    expect(ended.status).toBe(303);
    expect(ended.headers.get("Location")).toBe("/login");
    expect((await call("/settings", { session })).headers.get("Location")).toBe("/login?next=%2Fsettings");
  });

  // The two links of the site bar the run writes into a tenant's digest pages
  // (tests/test_html_digest.py holds the run's pages to them): Settings, and the archive.
  it("is where a digest page's Settings link leads, beside the archive its Archive link leads to", async () => {
    const session = await signIn();
    const db = dbOf("alpha");
    const bar = '<a class="label" href="/issues">Archive</a><a class="label settings-link" href="/settings">Settings</a>';
    const upsert = "INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, '')";
    await db.query(upsert, ["/2026-11-24-morning.html", `<!doctype html><html><body>${bar}</body></html>`, "text/html; charset=utf-8"]);
    await db.query(upsert, ["/index.html", "<!doctype html><html><body>the archive</body></html>", "text/html; charset=utf-8"]);
    const page = `${ORIGIN}/20261124-1`;
    const html = await (await call(new URL(page).pathname, { session })).text();
    const [archive, settings] = [...html.matchAll(/<a class="label[^"]*" href="([^"]+)">/g)].map(([, href]) => new URL(href, page).pathname);

    expect([archive, settings]).toEqual(["/issues", "/settings"]);
    expect(await (await call(archive, { session })).text()).toContain("the archive");
    expect(untokened(await (await call(settings, { session })).text())).toBe(BUILT.pages.en.html);
  });

  // The settings page's own links to the site, as the build drew them (scripts/build_shared_settings.py).
  it("links the archive, its brand and its icon at the reader site's root", async () => {
    const session = await signIn();
    const html = await (await call("/settings", { session })).text();
    const page = `${ORIGIN}/settings`;

    const [, archive] = /<a class="label archive-link" href="([^"]+)"/.exec(html);
    const [, brand] = /<a class="brand" data-gated-href="([^"]+)"/.exec(html);
    const [, icon] = /<link rel="icon" href="([^"]+)"/.exec(html);
    expect([archive, brand, icon].map((href) => new URL(href, page).pathname)).toEqual(["/issues", "/issues", "/favicon.svg"]);
  });
});

describe("the shared page's /static/ files", () => {
  // Each path the page names (its scripts, its style, its catalog file) and each module those import.
  const named = (html) => [
    ...[...html.matchAll(/<(?:script|link)\b[^>]*\b(?:src|href)="(\/static\/[^"]+)"/g)].map((match) => match[1]),
    /<meta name="i18n-catalog" content="([^"]+)">/.exec(html)[1],
  ];
  // Each font a stylesheet among them names.
  const fontsOf = (path) => [...BUILT.files[path].body.matchAll(/url\((\/static\/[^)]+)\)/g)].map((match) => match[1]);

  it("are every file each page loads, and every module those import, as the source holds them", async () => {
    const session = await signIn();
    const wanted = new Set([...Object.values(BUILT.pages), ...Object.values(BUILT.onboarding)].flatMap(({ html }) => named(html)));
    for (const path of [...wanted].filter((path) => path.endsWith(".css"))) fontsOf(path).forEach((font) => wanted.add(font));
    for (const path of Object.keys(BUILT.files).filter((path) => path.endsWith(".js"))) {
      for (const [, name] of BUILT.files[path].body.matchAll(/^\s*import\b[^;]*?\bfrom\s+["'](\.\/[^"']+)["']/gm)) {
        wanted.add(new URL(name, `${ORIGIN}${path}`).pathname);
      }
    }

    expect([...Object.keys(BUILT.files), ...Object.keys(FONTS.files)].sort()).toEqual([...wanted].sort());
    for (const path of wanted) {
      const response = await call(path, { session });
      expect(response.status, path).toBe(200);
      if (path.endsWith(".woff2")) {
        expect(response.headers.get("Content-Type"), path).toBe("font/woff2");
        expect(Buffer.from(await response.arrayBuffer()).equals(readFileSync(new URL(path.slice("/static/".length), STATIC_DIR))), path).toBe(true);
      } else if (!path.startsWith("/static/i18n/")) {
        expect(await response.text(), path).toBe(readFileSync(new URL(path.slice("/static/".length), STATIC_DIR), "utf8"));
      }
    }
    expect((await call("/static/settings.js", { session })).headers.get("Content-Type")).toBe("text/javascript; charset=utf-8");
    expect((await call("/static/style.css", { session })).headers.get("Content-Type")).toBe("text/css; charset=utf-8");
  });

  it("are kept by the browser and asked for again, and a match is answered 304", async () => {
    const session = await signIn();
    const first = await call("/static/settings.js", { session });

    const again = await call("/static/settings.js", { session, headers: { "If-None-Match": first.headers.get("ETag") } });

    expect(first.headers.get("Cache-Control")).toBe("private, no-cache");
    expect(again.status).toBe(304);
  });

  it("are served only to a session, and no other path under /static/ is", async () => {
    const session = await signIn();

    expect((await call("/static/settings.js")).status).toBe(302);
    // The labels page is the local edition's alone, so its script is no file the build holds.
    expect((await call("/static/labels.js", { session })).status).toBe(404);
    expect((await call("/static/../hosted.js", { session })).status).not.toBe(200);
  });
});

describe("the fonts", () => {
  // A sandboxed page asks with `Origin: null` and no cookie (ADR-0033).
  it("are served to a page with no origin and no session, and to no other method", async () => {
    for (const path of Object.keys(FONTS.files)) {
      const response = await call(path, { headers: { Origin: "null" } });
      expect(response.status, path).toBe(200);
      expect(response.headers.get("Access-Control-Allow-Origin"), path).toBe("*");
      expect((await call(path, { headers: { Origin: "null", "If-None-Match": response.headers.get("ETag") } })).headers.get("Access-Control-Allow-Origin")).toBe("*");
      expect((await call(path, { method: "POST" })).status, path).toBe(405);
    }
  });

  it("are all a session-less request reads under /static/", async () => {
    for (const path of Object.keys(BUILT.files)) {
      const response = await call(path, { headers: { Origin: "null" } });
      expect(response.status, path).toBe(302);
      expect(response.headers.get("Access-Control-Allow-Origin"), path).toBe(null);
    }
  });
});

describe("GET /api/settings on the hosted Worker", () => {
  it("answers TriageServer's shape, and the session's tenant's values", async () => {
    const session = await signIn();

    const data = await (await call("/api/settings", { session })).json();

    expect(Object.keys(data).sort()).toEqual(CASES.answer_keys);
    for (const provider of [...data.providers, ...data.embedding_providers]) {
      expect(Object.keys(provider).sort()).toEqual(CASES.provider_keys);
    }
    for (const field of Object.values(data.fields)) expect(Object.keys(field)).toEqual(expect.arrayContaining(CASES.field_keys));
    expect(data.languages).toEqual(BUILT.languages);
    expect(data.sent_as_shown).toEqual(BUILT.sent_as_shown);
    expect(data.writable).toBe(true);
  });

  it("names the address the session signed in with, each session its own", async () => {
    await tenantRegistry(env).invite("bravo", "bo@example.com");
    const ana = await signIn("ana@example.com");
    const bo = await signIn("bo@example.com");

    expect((await (await call("/api/settings", { session: ana })).json()).signed_in_as).toBe("ana@example.com");
    expect((await (await call("/api/settings", { session: bo })).json()).signed_in_as).toBe("bo@example.com");
  });

  it("locks every key no tenant writes, for the operator, and opens the policy's and the schedule", async () => {
    const session = await signIn();

    const data = await (await call("/api/settings", { session })).json();

    expect(data.locked).toEqual(CASES.editions.hosted.locked);
    for (const key of [...POLICY.writable_settings, "general.digest_schedule", "general.timezone"]) expect(data.locked).not.toHaveProperty(key);
    expect(data.missing.filter((key) => !(key in data.locked))).toEqual([]);
  });

  it("names the tenant's limits: the registry's most digest times, and the policy's article cap and caps", async () => {
    const session = await signIn();

    const one = await (await call("/api/settings", { session })).json();
    await tenantRegistry(env).setSchedule("alpha", { times: ["07:00"], timeZone: "Asia/Taipei", maxDigestTimes: 2 });
    const two = await (await call("/api/settings", { session })).json();

    expect(one.limits).toEqual(CASES.editions.hosted.limits);
    expect(one.limits.max_values).toEqual(POLICY.max_values);
    expect(two.limits).toEqual({ ...CASES.editions.hosted.limits, digest_times_max: 2 });
  });

  it("names a provider's key ready only when the operator set every variable its run is handed", async () => {
    const session = await signIn();
    const embedder = STARTING_VALUES["vote_similarity.provider"];
    const [llmVariable] = BUILT.key_env.providers[POLICY.provider];
    const embedderVariables = BUILT.key_env.embedding_providers[embedder];

    const unset = await (await call("/api/settings", { session })).json();
    Object.assign(env, { [llmVariable]: "sk-operator", [embedderVariables[0]]: "cf-operator" });
    const partly = await (await call("/api/settings", { session })).json();
    for (const variable of embedderVariables) env[variable] = "set";
    const set = await (await call("/api/settings", { session })).json();

    expect(unset.providers).toEqual([{ name: POLICY.provider, env_var: llmVariable, default_model: POLICY.model, configured: false }]);
    expect(unset.embedding_providers.map(({ env_var: name, configured }) => [name, configured])).toEqual([[embedderVariables[0], false]]);
    expect(partly.providers[0].configured).toBe(true);
    expect(partly.embedding_providers[0].configured).toBe(embedderVariables.length === 1);
    expect(set.embedding_providers[0].configured).toBe(true);
  });

  it("shows the provider, model and embedder the run is pinned to, and the registry's schedule", async () => {
    const session = await signIn();
    // Rows the tenant's own container could have written.
    const db = bound.TENANT_DB.getByName("alpha");
    await db.query("UPDATE settings SET value = ? WHERE key = ?", ['"gemini"', "llm_provider.provider"]);
    await db.query("UPDATE settings SET value = ? WHERE key = ?", ['"gemini"', "vote_similarity.provider"]);
    await db.query("UPDATE settings SET value = ? WHERE key = ?", ['"gemini-embedding-001"', "vote_similarity.model"]);

    const { values, providers, embedding_providers: embedders } = await (await call("/api/settings", { session })).json();

    expect(values["llm_provider.provider"]).toBe("anthropic");
    expect(values["llm_provider.model"]).toBe("claude-haiku-5-5");
    expect(providers.map((provider) => provider.name)).toEqual(["anthropic"]);
    expect(values["vote_similarity.provider"]).toBe(POLICY.embedding_provider);
    expect(values["vote_similarity.model"]).toBe(POLICY.embedding_model);
    expect(embedders.map((embedder) => embedder.name)).toEqual([POLICY.embedding_provider]);
    expect(values["general.digest_schedule"]).toEqual(["07:00"]);
    expect(values["general.timezone"]).toBe("Asia/Taipei");
  });

  it("shows every grade-D key the tenant's rows hold, not only the ones it writes", async () => {
    const session = await signIn();

    const { values, missing, embedding_providers: embedders } = await (await call("/api/settings", { session })).json();

    expect(values["digest.scoring_snippet_length"]).toBe(STARTING_VALUES["digest.scoring_snippet_length"]);
    expect(values["vote_similarity.provider"]).toBe(STARTING_VALUES["vote_similarity.provider"]);
    expect(embedders.map((embedder) => embedder.name)).toEqual([STARTING_VALUES["vote_similarity.provider"]]);
    // The keys no seed writes: an absent reasoning effort is the provider's default (ADR-0018), and
    // a tenant's feeds are polled by this Worker, so the local ingest window is never its own (ADR-0071).
    expect(missing).toEqual(["general.ingest_window_days", "llm_provider.reasoning_effort"]);
  });

  it("reads through TenantDb, which hands out no notify target whoever asks", async () => {
    const db = bound.TENANT_DB.getByName("alpha");
    await db.query("UPDATE settings SET value = ? WHERE key = ?", ['"reader@example.org"', "notify.email_to"]);

    const read = await db.settings(["notify.email_to", "digest.style_prompt", "no.such_key"]);

    expect(read).toEqual({ "digest.style_prompt": STARTING_VALUES["digest.style_prompt"] });
  });

  it("never reads a notify target out of the tenant's rows", async () => {
    const session = await signIn();
    await bound.TENANT_DB.getByName("alpha").query("UPDATE settings SET value = ? WHERE key = ?", [
      '"https://discord.com/api/webhooks/1/container-wrote-it"',
      "notify.discord_webhook_url",
    ]);

    const text = await (await call("/api/settings", { session })).text();

    expect(text).not.toContain("container-wrote-it");
    expect(JSON.parse(text).values["notify.discord_webhook_url"]).toBe("");
  });

  it("signs a request with no session in first, before any tenant is read", async () => {
    const response = await call("/api/settings");

    expect(response.status).toBe(302);
    expect(response.headers.get("Location")).toBe("/login");
  });

  it.each(CASES.pins)("pins as the run does: $name", ({ stored, shown }) => {
    const values = hostedValues(stored, null);

    expect(Object.fromEntries(Object.keys(shown).map((key) => [key, values[key]]))).toEqual(shown);
  });
});

// The registry's row of `tenant`, as a save could change it.
const registryOf = async (tenant) => {
  const { digest_times: times, timezone, daily_run_cap: cap, max_digest_times: most } = await tenantRegistry(env).tenant(tenant);
  return { times, timezone, cap, most };
};

// One case of the shared file against the hosted Worker: its status and answer, or the field a
// refusal names; nothing written when refused, and what it saved read back.
async function holdsTo(session, response, { status, answer, refuses, reads_back: readsBack = {} }, before) {
  const got = await response.json();
  expect(response.status, JSON.stringify(got)).toBe(status);
  if (refuses) expect(got).toMatchObject({ ok: false, field: refuses });
  else expect(got).toEqual(answer);
  if (status !== 200) {
    expect(await rowsOf("alpha")).toEqual(before.rows);
    expect(await registryOf("alpha")).toEqual(before.registry);
    return;
  }
  const { values } = await (await call("/api/settings", { session })).json();
  expect(Object.fromEntries(Object.keys(readsBack).map((key) => [key, values[key]]))).toEqual(readsBack);
}

const stateOf = async (tenant) => ({ rows: await rowsOf(tenant), registry: await registryOf(tenant) });

// The page's form token (ADR-0060): bound to the session the page was served to, so a page left
// open across a sign-out and another reader's sign-in in the same browser saves nothing.
describe("a settings write and the page's form token", () => {
  const formOf = async (session) => FORM_META.exec(await (await call("/settings", { session })).text())?.[1];
  const refusedForm = { ok: false, error: EN["hosted_settings.refused_form_token"], reason: "form_token" };
  // Every write the page makes, each from the page with the token it was served; the source ones
  // on a newsletter source both tenants hold.
  const LETTER = { name: "Letter", type: "newsletter", url: null, config: { lane: "read", email_match: "from:news@letter.example" } };
  const WRITES = [
    ["POST", "/api/settings/values", { values: { "digest.style_prompt": "From the old tab." } }],
    ["POST", "/api/settings/vote-similarity", { enabled: true, provider: POLICY.embedding_provider, model: POLICY.embedding_model, max_seeds: 7 }],
    ["POST", "/api/settings/schedule", { times: ["09:00"] }],
    ["POST", "/api/sources", { name: "Old tab", url: "https://old-tab.example/feed.xml", lane: "skim" }],
    ["DELETE", "/api/sources/Letter", undefined],
    ["POST", "/api/sources/Letter/review", { decision: "stop" }],
  ];
  // What any of WRITES could change of `tenant`.
  const everything = async (tenant) => ({ ...(await stateOf(tenant)), sources: await sourceRows(tenant) });
  beforeEach(async () => {
    for (const tenant of ["alpha", "bravo"]) await put(dbOf(tenant), LETTER);
  });

  it("is in the settings page, the session's own, and in no page served without a session", async () => {
    const session = await signIn();

    const token = await formOf(session);

    expect(token).toBe(await formToken(session));
    expect(token).not.toBe(await tokenHash(session));
    expect(await (await call("/settings")).text()).not.toContain("cyris-form-token");
    expect(BUILT.pages.en.html).not.toContain("cyris-form-token");
  });

  it.each(WRITES)("refuses %s %s with no token, or a token that is not the session's, writing nothing", async (method, path, body) => {
    const session = await signIn();
    const before = await everything("alpha");

    for (const token of ["", "0".repeat(64), (await formToken(session)).slice(0, 63)]) {
      const response = await call(path, { method, session, body, headers: { Origin: ORIGIN, [FORM_TOKEN_HEADER]: token } });
      expect(response.status, token).toBe(403);
      expect(await response.json()).toEqual(refusedForm);
    }
    expect(await everything("alpha")).toEqual(before);
  });

  it.each(WRITES)("refuses %s %s from A's old page once A signs out and B signs in on the same browser", async (method, path, body) => {
    await tenantRegistry(env).invite("bravo", "bea@example.com");
    const ana = await signIn("ana@example.com");
    const anaForm = await formOf(ana);
    expect((await call("/logout", { method: "POST", session: ana, headers: { Origin: ORIGIN } })).status).toBe(303);
    const bea = await signIn("bea@example.com");
    const [alpha, bravo] = [await everything("alpha"), await everything("bravo")];

    // A's tab, still open, saves with the cookie the browser now holds, B's.
    const stale = await call(path, { method, session: bea, body, headers: { Origin: ORIGIN, [FORM_TOKEN_HEADER]: anaForm } });

    expect(stale.status).toBe(403);
    expect(await stale.json()).toEqual(refusedForm);
    expect(await everything("bravo")).toEqual(bravo);
    expect(await everything("alpha")).toEqual(alpha);
    // B's own page, reloaded, saves to bravo, and to no other tenant.
    const own = await call(path, { method, session: bea, body, headers: { Origin: ORIGIN, [FORM_TOKEN_HEADER]: await formOf(bea) } });
    expect(own.status).toBe(200);
    expect(await everything("bravo")).not.toEqual(bravo);
    expect(await everything("alpha")).toEqual(alpha);
  });

  it("is what settings.js sends with every write, read from the page's <meta>", () => {
    const script = readFileSync(new URL("settings.js", STATIC_DIR), "utf8");

    expect(script).toContain(`document.querySelector('meta[name="cyris-form-token"]')?.content`);
    expect(script).toContain(`{"${FORM_TOKEN_HEADER}": formToken}`);
  });
});

describe("POST /api/settings/values on the hosted Worker", () => {
  it.each(CASES.writes)("gives TriageServer's answer: $name", async (written) => {
    const session = await signIn();
    const before = await stateOf("alpha");

    await holdsTo(session, await save(session, written.body, { Origin: ORIGIN }, written.path), written, before);
  });

  it.each(RULE_CASES.settings.accepted.filter(({ key }) => !VOTE_FORM.includes(key)))("takes $key = $value, as the hosted rules do", async ({ key, value }) => {
    const session = await signIn();

    const response = await save(session, { values: { [key]: value } });

    expect(response.status).toBe(200);
    expect((await response.json()).values).toEqual({ [key]: value });
  });

  it.each(RULE_CASES.settings.refused.filter(({ key }) => POLICY.writable_settings.includes(key) && !VOTE_FORM.includes(key)))(
    "refuses $key = $value, as the hosted rules do, in their words",
    async ({ key, value, reason }) => {
      const session = await signIn();
      const before = await rowsOf("alpha");
      const refusal = checkSettings({ [key]: value }).refused;

      const response = await save(session, { values: { [key]: value } });

      expect(refusal.reason).toBe(reason);
      expect(response.status).toBe(400);
      expect(await response.json()).toEqual({ ok: false, field: key, error: refusalText(translator("en"), refusal) });
      expect(await rowsOf("alpha")).toEqual(before);
    },
  );

  // The vote form's route, the only one that saves the switch and the seeds, held to the same rule
  // cases: the other keys of the form sent as the seeded tenant holds them, the embedder the
  // policy's, which the run is pinned to (ADR-0049).
  const HELD_FORM = { enabled: false, provider: POLICY.embedding_provider, model: POLICY.embedding_model, max_seeds: STARTING_VALUES[SEEDS] };
  const seedsForm = (value) => ({ ...HELD_FORM, max_seeds: value });
  const formWith = (key, value) => ({ ...HELD_FORM, [key.replace("vote_similarity.", "")]: value });

  it.each(RULE_CASES.settings.accepted.filter(({ key }) => VOTE_FORM.includes(key)))("takes $key = $value from the vote form", async ({ key, value }) => {
    const session = await signIn();

    const response = await save(session, formWith(key, value), { Origin: ORIGIN }, "/api/settings/vote-similarity");

    expect(response.status).toBe(200);
    expect((await response.json()).values[key]).toBe(value);
    expect((await settingsOf("alpha"))[key]).toBe(value);
  });

  it.each(RULE_CASES.settings.refused.filter(({ key }) => VOTE_FORM.includes(key)))("refuses $key = $value from the vote form, in the rule's words", async ({ key, value, reason }) => {
    const session = await signIn();
    const before = await rowsOf("alpha");
    const refusal = checkSettings({ [key]: value }).refused;

    const response = await save(session, formWith(key, value), { Origin: ORIGIN }, "/api/settings/vote-similarity");

    expect(refusal.reason).toBe(reason);
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ ok: false, field: key, error: refusalText(translator("en"), refusal) });
    expect(await rowsOf("alpha")).toEqual(before);
  });

  it("refuses a vote seeds save through the values route, which is not its form", async () => {
    const session = await signIn();

    const response = await save(session, { values: { [SEEDS]: 300 } });

    expect(response.status).toBe(400);
    expect((await response.json()).field).toBe(SEEDS);
  });

  it("turns vote similarity on from the vote form calling no embedder, and says whose the embedder is", async () => {
    const session = await signIn();
    const fetched = vi.fn(() => Promise.reject(new Error("no request leaves the Worker")));
    vi.stubGlobal("fetch", fetched);

    const response = await save(session, formWith(ENABLED, true), { Origin: ORIGIN }, "/api/settings/vote-similarity");

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({
      ok: true,
      values: { ...Object.fromEntries(Object.entries(HELD_FORM).map(([field, value]) => [`vote_similarity.${field}`, value])), [ENABLED]: true },
      detail: EN["settings_api.vote_operator_embedder"],
      note: EN["settings_api.saved_next_run"],
    });
    expect(fetched).not.toHaveBeenCalled();
    expect((await settingsOf("alpha"))[ENABLED]).toBe(true);
  });

  it("takes the vote form with the pinned embedder whatever embedder the tenant's rows name", async () => {
    const session = await signIn();
    // Rows the tenant's own container could have written.
    const db = bound.TENANT_DB.getByName("alpha");
    await db.query("UPDATE settings SET value = ? WHERE key = ?", ['"gemini"', "vote_similarity.provider"]);
    await db.query("UPDATE settings SET value = ? WHERE key = ?", ['"gemini-embedding-001"', "vote_similarity.model"]);

    const response = await save(session, formWith(ENABLED, true), { Origin: ORIGIN }, "/api/settings/vote-similarity");

    expect(response.status).toBe(200);
    expect((await settingsOf("alpha"))[ENABLED]).toBe(true);
  });

  it("refuses the vote form's embedder or model changed, and stores none of it", async () => {
    const session = await signIn();
    const before = await rowsOf("alpha");

    for (const changed of [{ provider: "gemini" }, { model: "other-model" }, { enabled: true, provider: "gemini" }]) {
      const response = await save(session, { ...seedsForm(300), ...changed }, { Origin: ORIGIN }, "/api/settings/vote-similarity");
      expect(response.status).toBe(400);
      expect((await response.json()).error).toContain("locked");
    }
    expect(await rowsOf("alpha")).toEqual(before);
  });

  it("takes no whole number past what JSON writes in full: a safe integer or none", async () => {
    const session = await signIn();
    const before = await rowsOf("alpha");

    for (const value of [Number.MAX_SAFE_INTEGER + 1, 1e21, Number.MAX_VALUE]) {
      const seeds = await save(session, seedsForm(value), { Origin: ORIGIN }, "/api/settings/vote-similarity");
      const snippet = await save(session, { values: { "digest.scoring_snippet_length": value } });
      expect(seeds.status).toBe(400);
      expect(snippet.status).toBe(400);
    }
    expect(await rowsOf("alpha")).toEqual(before);
    expect((await save(session, seedsForm(POLICY.max_values[SEEDS]), { Origin: ORIGIN }, "/api/settings/vote-similarity")).status).toBe(200);
  });

  it.each([
    ["no Origin", {}],
    ["Origin null", { Origin: "null" }],
    ["another site's Origin", { Origin: "https://evil.example" }],
    ["this Origin from another site", { Origin: ORIGIN, "Sec-Fetch-Site": "cross-site" }],
  ])("refuses the vote form's save with %s, writing nothing", async (_name, headers) => {
    const session = await signIn();
    const before = await stateOf("alpha");

    const response = await save(session, seedsForm(300), headers, "/api/settings/vote-similarity");

    expect(response.status).toBe(403);
    expect(await response.json()).toEqual({ ok: false, error: EN["hosted_settings.refused_cross_origin"], reason: "cross_origin" });
    expect(await stateOf("alpha")).toEqual(before);
  });

  it("refuses the vote form's save with no session, and writes the session's tenant's seeds only", async () => {
    const session = await signIn();
    const before = await stateOf("alpha");
    const bravo = await stateOf("bravo");

    expect((await save(undefined, seedsForm(300), { Origin: ORIGIN }, "/api/settings/vote-similarity")).status).toBe(401);
    expect(await stateOf("alpha")).toEqual(before);
    const named = await save(session, { ...seedsForm(300), tenant: "bravo" }, { Origin: ORIGIN }, "/api/settings/vote-similarity");

    expect(named.status).toBe(200);
    expect((await settingsOf("alpha"))[SEEDS]).toBe(300);
    expect(await stateOf("bravo")).toEqual(bravo);
  });

  it("refuses the reasoning effort as an operator's key, and a model's lock with it", async () => {
    const session = await signIn();

    const response = await save(session, { values: { "llm_provider.reasoning_effort": "high" } });

    expect(response.status).toBe(400);
    expect((await response.json()).field).toBe("llm_provider.reasoning_effort");
    expect(checkSettings({ "llm_provider.reasoning_effort": "high" }).refused.reason).toBe("operator_key");
  });

  it("takes JSON's own types only: a number or a switch in a string is refused", async () => {
    const session = await signIn();

    for (const [key, value] of [["digest.max_articles_per_digest", "5"], ["digest.rank_by_preference", "true"]]) {
      const response = await save(session, { values: { [key]: value } });
      expect(response.status).toBe(400);
      expect((await response.json()).field).toBe(key);
    }
  });

  it("refuses an article cap above the policy's, naming the field and its bounds", async () => {
    const session = await signIn();

    const response = await save(session, { values: { "digest.max_articles_per_digest": POLICY.max_articles_per_digest + 1 } });

    expect(response.status).toBe(400);
    expect((await response.json()).error).toBe(`${EN["settings_field.digest.max_articles_per_digest"]} is a whole number from 1 to ${POLICY.max_articles_per_digest}.`);
  });

  // The keys a tenant may never set, each locked for the operator: the provider, the model and the
  // notify targets.
  it.each(["llm_provider.provider", "llm_provider.model", "notify.email_to", "notify.discord_webhook_url"])(
    "refuses %s as locked for the operator, writing nothing",
    async (key) => {
      const session = await signIn();
      const before = await stateOf("alpha");
      const value = key === "llm_provider.provider" ? "gemini" : key.startsWith("notify.") ? "https://changed.example/x" : "changed-model";

      const response = await save(session, { values: { "digest.style_prompt": "x", [key]: value } });

      expect(response.status).toBe(400);
      const label = EN[`settings_field.${key}`];
      const error = EN["settings_api.locked"].replace("{$label}", label).replace("{$reason}", EN["lock_reason.operator-set"]);
      expect(await response.json()).toEqual({ ok: false, field: key, error });
      expect(await stateOf("alpha")).toEqual(before);
    },
  );

  it.each(["digest.colour", "__proto__", "constructor", "hasOwnProperty", "toString", "valueOf", "max_digest_times", "daily_run_cap", "monthly_ai_budget_usd"])(
    "refuses %s as no setting, writing nothing",
    async (key) => {
      const session = await signIn();
      const before = await stateOf("alpha");

      const response = await save(session, { values: { "digest.style_prompt": "x", [key]: 2 } });

      expect(response.status).toBe(400);
      expect(await response.json()).toEqual({ ok: false, error: `'${key}' is not a setting` });
      expect(await stateOf("alpha")).toEqual(before);
    },
  );

  it("refuses a body that names no values, or not as an object", async () => {
    const session = await signIn();

    for (const body of [{}, { values: null }, { values: [] }, { values: "x" }, { values: 5 }, { values: {} }]) {
      const response = await save(session, body);
      expect(response.status).toBe(400);
      expect(await response.json()).toEqual({ ok: false, error: EN["settings_api.values_empty"] });
    }
  });

  it("words a refusal in the tenant's own catalog", async () => {
    const session = await signIn();
    await save(session, { values: { "digest.output_language": "zh-Hant" } });

    const response = await save(session, { values: { "llm_provider.provider": "gemini" } });

    const label = ZH_HANT["settings_field.llm_provider.provider"].text;
    const reason = ZH_HANT["lock_reason.operator-set"].text;
    expect((await response.json()).error).toBe(ZH_HANT["settings_api.locked"].text.replace("{$label}", label).replace("{$reason}", reason));
  });

  it("writes the zone through the registry, keeps its hours and the operator's run cap, and copies it to the tenant", async () => {
    const session = await signIn();
    const held = await registryOf("alpha");

    const response = await save(session, { values: { "general.timezone": "Europe/Paris" } });

    expect(response.status).toBe(200);
    expect(await registryOf("alpha")).toEqual({ ...held, timezone: "Europe/Paris" });
    expect(await settingsOf("alpha")).toMatchObject({ "general.digest_schedule": ["07:00"], "general.timezone": "Europe/Paris" });
    expect((await registryOf("bravo")).timezone).toBe("Asia/Taipei");
  });

  it("refuses a zone the registry would not take, writing nothing", async () => {
    const session = await signIn();
    const before = await stateOf("alpha");

    const response = await save(session, { values: { "general.timezone": "+08:00", "digest.style_prompt": "Short." } });

    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ ok: false, field: "general.timezone", error: EN["hosted_settings.refused_time_zone"].replace("{$zone}", "+08:00") });
    expect(await stateOf("alpha")).toEqual(before);
  });

  it("names no tenant from the body but the session's", async () => {
    const session = await signIn();
    const bravo = await stateOf("bravo");

    const response = await save(session, { tenant: "bravo", values: { "digest.style_prompt": "From alpha" } });

    expect(response.status).toBe(200);
    expect((await settingsOf("alpha"))["digest.style_prompt"]).toBe("From alpha");
    expect(await stateOf("bravo")).toEqual(bravo);
  });

  it("writes the session's tenant's own settings, and no other's", async () => {
    const session = await signIn();
    const bravo = await rowsOf("bravo");

    await save(session, { values: { "digest.output_language": "zh-Hant" } });

    expect((await rowsOf("alpha")).find((row) => row.key === "digest.output_language").value).toBe('"zh-Hant"');
    expect(await rowsOf("bravo")).toEqual(bravo);
  });

  it("then serves the page in the language saved", async () => {
    const session = await signIn();

    await save(session, { values: { "digest.output_language": "zh-Hant" } });

    expect(untokened(await (await call("/settings", { session })).text())).toBe(BUILT.pages["zh-Hant"].html);
  });

  it("refuses a write from no page of this origin, and one with no session", async () => {
    const session = await signIn();
    const before = await rowsOf("alpha");
    const body = { values: { "digest.output_language": "zh-Hant" } };

    expect((await save(session, body, {})).status).toBe(403);
    expect((await save(session, body, { Origin: "https://elsewhere.example" })).status).toBe(403);
    expect((await save(undefined, body)).status).toBe(401);
    expect(await rowsOf("alpha")).toEqual(before);
  });

  it.each([
    ["no Origin", {}],
    ["Origin null", { Origin: "null" }],
    ["another site's Origin", { Origin: "https://evil.example" }],
    ["this Origin from another site", { Origin: ORIGIN, "Sec-Fetch-Site": "cross-site" }],
  ])("refuses a save with %s, saying why as TriageServer marks it, writing nothing", async (_name, headers) => {
    const session = await signIn();
    const before = await stateOf("alpha");

    for (const response of [
      await save(session, { values: { "digest.style_prompt": "Forged", "general.timezone": "Europe/Paris" } }, headers),
      await saveHours(session, { times: ["03:00"] }, headers),
    ]) {
      expect(response.status).toBe(403);
      expect(await response.json()).toEqual({ ok: false, error: EN["hosted_settings.refused_cross_origin"], reason: "cross_origin" });
    }
    expect(await stateOf("alpha")).toEqual(before);
  });

  it("refuses a body over the policy's size unread, and one that is not JSON", async () => {
    const session = await signIn();

    for (const path of ["/api/settings/values", "/api/settings/schedule"]) {
      const big = await call(path, { method: "POST", session, headers: { Origin: ORIGIN }, body: { values: { "digest.style_prompt": "x".repeat(POLICY.max_body_bytes) } } });
      const junk = await call(path, { method: "POST", session, headers: { Origin: ORIGIN }, raw: "digest.style_prompt=x" });

      expect(big.status).toBe(413);
      expect(junk.status).toBe(400);
      expect((await junk.json()).error).toBe(EN["hosted_settings.refused_body"]);
    }
  });

  it("refuses a value the run would refuse", async () => {
    const session = await signIn();

    const response = await save(session, { values: { "digest.output_language": "  " } });

    expect(response.status).toBe(400);
    expect((await response.json()).field).toBe("digest.output_language");
  });
});

describe("POST /api/settings/schedule on the hosted Worker", () => {
  it.each(CASES.schedules)("gives TriageServer's answer: $name", async (scheduled) => {
    await tenantRegistry(env).setSchedule("alpha", { times: ["07:00"], timeZone: "Asia/Taipei", maxDigestTimes: scheduled.max_digest_times });
    const session = await signIn();
    const before = await stateOf("alpha");

    await holdsTo(session, await saveHours(session, scheduled.body), scheduled, before);
  });

  it("writes the hours through the registry, keeps its zone and the operator's run cap, and copies them to the tenant", async () => {
    await tenantRegistry(env).setSchedule("alpha", { times: ["07:00"], timeZone: "Asia/Taipei", maxDigestTimes: 2, dailyRunCap: 6 });
    const session = await signIn();

    const response = await saveHours(session, { times: ["06:00", "18:00"] });

    expect(response.status).toBe(200);
    expect(await registryOf("alpha")).toEqual({ times: '["06:00","18:00"]', timezone: "Asia/Taipei", cap: 6, most: 2 });
    expect(await settingsOf("alpha")).toMatchObject({ "general.digest_schedule": ["06:00", "18:00"], "general.timezone": "Asia/Taipei" });
    expect((await registryOf("bravo")).times).toBe('["07:00"]');
  });

  it("takes one hour from a tenant allowed one, and refuses two, writing nothing; a reader cannot raise its maximum", async () => {
    const session = await signIn();

    const two = await saveHours(session, { times: ["06:00", "18:00"] });
    const kept = await registryOf("alpha");
    const one = await saveHours(session, { times: ["06:00"] });

    expect(two.status).toBe(400);
    expect(kept).toMatchObject({ times: '["07:00"]', most: 1 });
    expect(one.status).toBe(200);
    expect(await registryOf("alpha")).toMatchObject({ times: '["06:00"]', most: 1 });
    expect(await settingsOf("alpha")).toMatchObject({ "general.digest_schedule": ["06:00"] });
    expect((await save(session, { values: { max_digest_times: 2 } })).status).toBe(400);
    expect((await registryOf("alpha")).most).toBe(1);
  });

  it("refuses hours sent as a settings value, which have their own route", async () => {
    const session = await signIn();

    const response = await save(session, { values: { "general.digest_schedule": ["06:00"] } });

    expect(response.status).toBe(400);
    expect((await registryOf("alpha")).times).toBe('["07:00"]');
  });

  it("takes POST only", async () => {
    const session = await signIn();

    expect((await call("/api/settings/schedule", { session })).status).toBe(405);
  });
});

// A save straight to the shared settings handler over a seeded tenant's object, with a registry
// whose schedule writes the test sees and can refuse.
describe("a shared save that writes settings rows and the zone", () => {
  const SCHEDULE = { times: ["08:00", "20:00"], timeZone: "UTC" };
  const FORM = "f".repeat(64);
  const body = { values: { "digest.style_prompt": "Short.", "general.timezone": "Asia/Taipei" } };
  const post = (deps, path = "/api/settings/values", sent = body) =>
    handleSharedSettings(
      new Request(`${ORIGIN}${path}`, {
        method: "POST",
        headers: { Origin: ORIGIN, "Content-Type": "application/json", [FORM_TOKEN_HEADER]: FORM },
        body: JSON.stringify(sent),
      }),
      {
        path,
        formToken: FORM,
        registryRow: () => ({ digest_times: JSON.stringify(SCHEDULE.times), timezone: SCHEDULE.timeZone, max_digest_times: 2 }),
        ...deps,
      },
    );
  const seeded = async () => {
    const { db } = tenantDb();
    await seedTenant({ db, tenant: "alpha", schemaSql: SCHEMA_SQL, hostedSchemaSql: HOSTED_SCHEMA_SQL, startingValues: STARTING_VALUES, seed: SEED, catalog: FEED_CATALOG, schedule: SCHEDULE });
    return db;
  };
  const rows = (db) => db.query("SELECT key, value FROM settings ORDER BY key").rows;

  it("writes no row when the registry refuses the zone", async () => {
    const db = await seeded();
    const before = rows(db);

    const answer = await post({ db, setSchedule: async () => ({ refused: "alpha is not a registered tenant" }) });

    expect(answer.status).toBe(400);
    expect((await answer.json()).field).toBe("general.timezone");
    expect(rows(db)).toEqual(before);
  });

  it("puts the registry's schedule back when the rows are refused", async () => {
    const db = await seeded();
    const written = [];
    const refusing = { settings: (keys) => db.settings(keys), saveSettings: () => ({ refused: "not_seeded", status: 409 }) };

    const answer = await post({ db: refusing, setSchedule: async (schedule) => (written.push(schedule), {}) });

    expect(answer.status).toBe(409);
    expect(written).toEqual([{ times: SCHEDULE.times, timeZone: "Asia/Taipei" }, SCHEDULE]);
  });

  it("writes no schedule for a tenant never seeded", async () => {
    const written = [];
    const unseeded = { settings: () => null, saveSettings: () => ({ refused: "not_seeded", status: 409 }) };

    for (const [path, sent] of [["/api/settings/values", body], ["/api/settings/schedule", { times: ["06:00"] }]]) {
      const answer = await post({ db: unseeded, registryRow: () => ({}), setSchedule: async (schedule) => (written.push(schedule), {}) }, path, sent);
      expect(answer.status).toBe(409);
    }
    expect(written).toEqual([]);
  });

  it("puts the registry's schedule back when writing the rows throws", async () => {
    const db = await seeded();
    const written = [];
    const throwing = { settings: (keys) => db.settings(keys), saveSettings: () => { throw new Error("storage reset"); } };

    await expect(post({ db: throwing, setSchedule: async (schedule) => (written.push(schedule), {}) })).rejects.toThrow("storage reset");

    expect(written).toEqual([{ times: SCHEDULE.times, timeZone: "Asia/Taipei" }, SCHEDULE]);
  });

  // The route-level lock rule TriageServer's routes keep, on the routes this Worker answers.
  it.each(CASES.route_locks.filter(({ path }) => ["/api/settings/schedule", "/api/settings/vote-similarity"].includes(path)))(
    "refuses only a change to a locked key: $name",
    async ({ path, locked, stored, body: sent, status, answer }) => {
      const db = await seeded();
      const written = [];
      const locks = Object.fromEntries(Object.entries(locked).map(([key, reason]) => [key, { reason }]));
      const registryRow = () => ({ digest_times: JSON.stringify(stored["general.digest_schedule"]), timezone: "UTC", max_digest_times: 2 });

      const response = await post({ db, registryRow, locks, setSchedule: async (schedule) => (written.push(schedule), {}) }, path, sent);

      expect(response.status).toBe(status);
      expect(await response.json()).toEqual(answer);
      expect(written.length).toBe(status === 200 && path === "/api/settings/schedule" ? 1 : 0);
    },
  );
});

describe("the tabs this milestone leaves empty", () => {
  it("answers /api/topics read-only and empty", async () => {
    const session = await signIn();

    expect(await (await call("/api/topics", { session })).json()).toEqual({ writable: false, topics: [], embedding_model: "" });
  });
});

// The Sources tab: the cases tests/test_shared_settings_cases.py runs against TriageServer, over
// a tenant whose tables each case sets.
const SOURCES = CASES.sources;
const expand = (value) => JSON.parse(JSON.stringify(value).replace(/\{pad:(\d+)\}/g, (_, n) => "a".repeat(Number(n))));
const dbOf = (tenant) => bound.TENANT_DB.getByName(tenant);
const put = (db, { name, type, url, config }) =>
  db.query("INSERT INTO sources (name, url, type, config) VALUES (?, ?, ?, ?)", [name, url, type, JSON.stringify(config)]);
const sourceRows = async (tenant) => (await dbOf(tenant).query("SELECT name, url, type, config FROM sources ORDER BY name")).rows;

// `tenant`'s tables as the case says: its sources, their poll records and stored articles.
async function arrange(tenant, { rows = [], feed_health: health = [], articles = [], fill_to_cap: fill = false }) {
  const db = dbOf(tenant);
  for (const table of ["sources", "feed_health", "stored_articles"]) await db.query(`DELETE FROM ${table}`);
  for (const row of rows) await put(db, row);
  for (let n = 1; fill && (await sourceRows(tenant)).filter((row) => row.type === "rss").length < SOURCES.max_sources.hosted; n++) {
    await put(db, { name: `Filler ${n}`, type: "rss", url: `https://filler${n}.example/feed`, config: { lane: "skim" } });
  }
  for (const row of health) {
    await db.query(
      "INSERT INTO feed_health (name, consecutive_failures, last_error, last_failed_at, last_ok_at) VALUES (?, ?, ?, ?, ?)",
      [row.name, row.consecutive_failures, row.last_error, row.last_failed_at, row.last_ok_at],
    );
  }
  for (const [n, row] of articles.entries()) {
    await db.query(
      "INSERT INTO stored_articles (url, published_at, source_name, source_lane, first_seen_at) VALUES (?, ?, ?, 'skim', ?)",
      [`https://stored.example/${n}`, row.first_seen_at, row.source_name, row.first_seen_at],
    );
  }
}

const SAME_ORIGIN = { Origin: ORIGIN };
const sourceCall = (session, method, path, body, headers = SAME_ORIGIN) => call(path, { method, session, headers, body });
const listed = async (session) => (await (await call("/api/sources", { session })).json()).sources;
const withoutHealth = (sources) => sources.map(({ health: _health, ...source }) => source);

describe("the Sources tab on the hosted Worker: the cases TriageServer answers too", () => {
  it.each(SOURCES.cases.filter((one) => (one.editions ?? ["hosted"]).includes("hosted")))("gives TriageServer's answer: $name", async (one) => {
    const session = await signIn();
    await arrange("alpha", one);
    const before = await sourceRows("alpha");
    const bravo = await sourceRows("bravo");

    const response = await sourceCall(session, one.method, one.path, one.body && expand(one.body));
    const answer = await response.json();

    expect(response.status).toBe(one.status);
    if (one.method === "GET") {
      expect(answer.max_sources).toBe(SOURCES.max_sources.hosted);
      delete answer.max_sources;
    }
    expect(answer).toEqual(one.answer);
    if (one.method !== "GET") {
      const after = await listed(session);
      if (one.reads_back) expect(withoutHealth(after)).toEqual(one.reads_back);
      else if (one.holds) {
        expect(after).toHaveLength(one.count);
        expect(withoutHealth(after)).toEqual(expect.arrayContaining(one.holds));
      } else expect(await sourceRows("alpha")).toEqual(before);
    }
    expect(await sourceRows("bravo")).toEqual(bravo);
  });

  it("holds the cases' own cap equal to the policy's", () => {
    expect(SOURCES.max_sources.hosted).toBe(POLICY.max_sources);
    expect(SOURCES.max_sources.self_hosted).toBeNull();
  });

  it("is signed in first, and answers each path only its own methods", async () => {
    const session = await signIn();

    expect((await call("/api/sources")).status).toBe(302);
    expect((await call("/api/sources/Plain", { method: "DELETE", headers: SAME_ORIGIN })).status).toBe(401);
    expect((await sourceCall(session, "PUT", "/api/sources", {})).status).toBe(405);
    expect((await sourceCall(session, "DELETE", "/api/sources", undefined)).status).toBe(405);
    expect((await call("/api/sources/Plain", { session })).status).toBe(405);
    expect((await sourceCall(session, "POST", "/api/sources/Plain", {})).status).toBe(405);
    expect((await call("/api/sources/Plain/review", { session })).status).toBe(405);
    expect((await call("/api/sources/Plain/review", { method: "POST", headers: SAME_ORIGIN, body: { decision: "keep" } })).status).toBe(401);
  });

  it("names the paths it answers, /api/sources/<name> one segment deep", () => {
    expect(isSharedPath("/api/sources")).toBe(true);
    expect(isSharedPath("/api/sources/Plain")).toBe(true);
    expect(isSharedPath("/api/sources/Two%20Words")).toBe(true);
    expect(isSharedPath("/api/sources/")).toBe(false);
    expect(isSharedPath("/api/sources/a/b")).toBe(false);
    expect(isSharedPath("/api/sources/a%40b.example/review")).toBe(true);
    expect(isSharedPath("/api/sources//review")).toBe(false);
    expect(isSharedPath("/api/sources/a/b/review")).toBe(false);
    expect(isSharedPath("/api/sourcesx")).toBe(false);
  });
});

describe("the Sources tab: what a hosted tenant is held to", () => {
  it("lists the session's tenant's sources, whichever the body or the path names", async () => {
    const session = await signIn();
    await arrange("alpha", { rows: [{ name: "Alpha only", type: "rss", url: "https://alpha.example/feed", config: {} }] });
    await arrange("bravo", { rows: [{ name: "Bravo only", type: "rss", url: "https://bravo.example/feed", config: {} }] });

    const answer = await (await call("/api/sources?tenant=bravo", { session, headers: { "X-Tenant": "bravo" } })).json();

    expect(answer.sources.map((source) => source.name)).toEqual(["Alpha only"]);
  });

  it("refuses a body that names a tenant as a field a hosted digest does not set, and writes nothing", async () => {
    const session = await signIn();
    const bravo = await sourceRows("bravo");
    const alpha = await sourceRows("alpha");

    const answer = await sourceCall(session, "POST", "/api/sources", { name: "Sneak", url: "https://sneak.example/feed", tenant: "bravo" });

    expect(answer.status).toBe(400);
    expect((await answer.json()).field).toBe("tenant");
    expect(await sourceRows("bravo")).toEqual(bravo);
    expect(await sourceRows("alpha")).toEqual(alpha);
  });

  it("adds to the session's tenant, and removes from it, and no other's", async () => {
    const session = await signIn();
    const bravo = await sourceRows("bravo");

    const added = await sourceCall(session, "POST", "/api/sources", { name: "Example", url: "https://example.org/feed.xml", lane: "read" });
    const removed = await sourceCall(session, "DELETE", "/api/sources/Hacker%20News");

    expect(added.status).toBe(200);
    expect(removed.status).toBe(200);
    const names = (await listed(session)).map((source) => source.name);
    expect(names).toContain("Example");
    expect(names).not.toContain("Hacker News");
    expect(await sourceRows("bravo")).toEqual(bravo);
  });

  // The page names a source as settings.js does, `encodeURIComponent(name)` as one segment, and the
  // request's URL is parsed as a browser parses it, at the reader site's root, where a page's own
  // paths sit beside the API's.
  it.each(["Feeds/Tech", "../settings", "a/../../issues", "a..b", "...", "Two  Words ", "科技新聞", "Café ☕", "100%", "20261118-1"])(
    "removes the source named %j, and only it",
    async (name) => {
      const session = await signIn();
      const added = await sourceCall(session, "POST", "/api/sources", { name, url: "https://named.example/feed.xml" });
      expect(added.status).toBe(200);
      const stored = (await added.json()).name;
      const others = (await sourceRows("alpha")).filter((row) => row.name !== stored);
      const bravo = await sourceRows("bravo");

      const removed = await sourceCall(session, "DELETE", `/api/sources/${encodeURIComponent(stored)}`);

      expect(removed.status).toBe(200);
      expect(await removed.json()).toMatchObject({ ok: true, name: stored });
      expect(await sourceRows("alpha")).toEqual(others);
      expect(await sourceRows("bravo")).toEqual(bravo);
    },
  );

  // A name that is a whole dot segment is resolved away by the URL parser before any route sees
  // it, so its DELETE reaches no source: it removes nothing, here or in any other path's place.
  it.each([".", ".."])("removes nothing for the source named %j, whose segment the URL parser drops", async (name) => {
    const session = await signIn();
    expect((await sourceCall(session, "POST", "/api/sources", { name, url: "https://dots.example/feed.xml" })).status).toBe(200);
    const before = await sourceRows("alpha");

    const removed = await sourceCall(session, "DELETE", `/api/sources/${encodeURIComponent(name)}`);

    expect(removed.status).toBe(404);
    expect(await sourceRows("alpha")).toEqual(before);
  });

  it.each(RULE_CASES.sources.written)("writes $body.name as the hosted rules make its row", async ({ body, row }) => {
    const session = await signIn();

    const answer = await sourceCall(session, "POST", "/api/sources", body);

    expect(answer.status).toBe(200);
    const kept = (await sourceRows("alpha")).find((source) => source.name === row.name);
    expect({ ...kept, config: JSON.parse(kept.config) }).toEqual(row);
  });

  it.each(RULE_CASES.sources.refused)("refuses $body.name as $reason, as the hosted rules do", async ({ body, reason }) => {
    const session = await signIn();
    const before = await sourceRows("alpha");

    const answer = await sourceCall(session, "POST", "/api/sources", body);
    const refusal = await answer.json();

    expect(answer.status).toBe(400);
    expect(refusal.ok).toBe(false);
    expect(refusal.error).toMatch(/\S/);
    expect(refusal.error).not.toContain("{$");
    expect(refusal.field).toBe(reason.startsWith("url_") ? "url" : reason.replace("source_", ""));
    expect(await sourceRows("alpha")).toEqual(before);
  });

  it("takes a URL of the policy's length and no longer", async () => {
    const session = await signIn();
    const base = "https://example.org/";
    const at = base + "a".repeat(POLICY.source_url.max_length - base.length);

    const taken = await sourceCall(session, "POST", "/api/sources", { name: "Long", url: at });
    const past = await sourceCall(session, "POST", "/api/sources", { name: "Longer", url: `${at}a` });

    expect(taken.status).toBe(200);
    expect(past.status).toBe(400);
    expect((await past.json()).error).toBe(EN["hosted_settings.refused_url_length"].replace("{$max}", String(POLICY.source_url.max_length)));
  });

  it("refuses this Worker's own hosts, the reader's and the operator's, whatever their names", async () => {
    const session = await signIn();
    env.CYRIS_STORE_HOSTED_OPERATOR_HOST = "Ops.Digest.example.com";

    const own = await sourceCall(session, "POST", "/api/sources", { name: "Own", url: `https://${DOMAIN}/feed` });
    const ops = await sourceCall(session, "POST", "/api/sources", { name: "Ops", url: "https://ops.digest.example.com/hosted/spend" });
    const other = await sourceCall(session, "POST", "/api/sources", { name: "Other", url: "https://digest.example.org/feed" });

    expect(own.status).toBe(400);
    expect((await own.json()).field).toBe("url");
    expect(ops.status).toBe(400);
    expect((await ops.json()).field).toBe("url");
    expect(other.status).toBe(200);
  });

  it("lets two saves at once take the last place under the cap, and only one", async () => {
    const session = await signIn();
    await arrange("alpha", { rows: [], fill_to_cap: true });
    await dbOf("alpha").query("DELETE FROM sources WHERE name = 'Filler 1'");

    const answers = await Promise.all(
      ["Last A", "Last B"].map((name) => sourceCall(session, "POST", "/api/sources", { name, url: `https://${name[5].toLowerCase()}.example/feed` })),
    );

    expect(answers.map((answer) => answer.status).sort()).toEqual([200, 409]);
    const refusal = await (await answers.find((answer) => answer.status === 409)).json();
    expect(refusal.error).toBe(EN["hosted_settings.refused_source_cap"].replace("{$max}", String(POLICY.max_sources)));
    expect(await sourceRows("alpha")).toHaveLength(POLICY.max_sources);
  });

  it("refuses a save from no page of this origin, and a removal too, and a save with no session", async () => {
    const session = await signIn();
    const before = await sourceRows("alpha");
    const body = { name: "Example", url: "https://example.org/feed" };

    for (const headers of [{}, { Origin: "https://elsewhere.example" }]) {
      const added = await sourceCall(session, "POST", "/api/sources", body, headers);
      const removed = await sourceCall(session, "DELETE", "/api/sources/Hacker%20News", undefined, headers);
      expect(added.status).toBe(403);
      expect((await added.json()).error).toBe(EN["hosted_settings.refused_cross_origin"]);
      expect(removed.status).toBe(403);
    }
    expect((await sourceCall(undefined, "POST", "/api/sources", body)).status).toBe(401);
    expect(await sourceRows("alpha")).toEqual(before);
  });

  it("refuses a body past the policy's size unread, and one that is no JSON", async () => {
    const session = await signIn();
    const before = await sourceRows("alpha");
    const big = JSON.stringify({ name: "Big", url: "https://example.org/feed", lane: "x".repeat(POLICY.max_body_bytes) });

    const large = await call("/api/sources", { method: "POST", session, headers: { ...SAME_ORIGIN, "Content-Type": "application/json" }, raw: big });
    const broken = await call("/api/sources", { method: "POST", session, headers: { ...SAME_ORIGIN, "Content-Type": "application/json" }, raw: "{not json" });

    expect(large.status).toBe(413);
    expect((await large.json()).error).toBe(EN["hosted_settings.refused_too_large"]);
    expect(broken.status).toBe(400);
    expect(await sourceRows("alpha")).toEqual(before);
  });

  it("words its refusals in the catalog the tenant's output language reaches", async () => {
    const session = await signIn();
    await dbOf("alpha").saveSettings([["digest.output_language", "zh-Hant"]]);

    const refused = await sourceCall(session, "POST", "/api/sources", { name: "Example", url: "ftp://example.org/feed" });
    const missing = await sourceCall(session, "DELETE", "/api/sources/Nothing");

    expect((await refused.json()).error).toBe(ZH_HANT["hosted_settings.refused_url_scheme"].text);
    expect((await missing.json()).error).toBe(ZH_HANT["settings_api.source_missing"].text.replace("{$name}", "Nothing"));
  });

  it("answers a tenant whose setup at sign-in failed as a deployment with no source table does, and writes nothing", async () => {
    // A reader's sign-in sets their tenant up (ADR-0064); one that fails leaves it with no table,
    // as a tenant never seeded had, and the reader still signs in.
    const failing = vi.spyOn(TenantDb.prototype, "provision").mockImplementation(() => {
      throw new Error("the setup failed");
    });
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    await tenantRegistry(env).register("charlie");
    await tenantRegistry(env).invite("charlie", "cy@example.com");
    const session = await signIn("cy@example.com");
    const log = logged.mock.calls.flat().map(String).join(" ");
    failing.mockRestore();
    logged.mockRestore();
    expect(log).toContain("tenant not set up");

    const list = await (await call("/api/sources", { session })).json();
    const added = await sourceCall(session, "POST", "/api/sources", { name: "Example", url: "https://example.org/feed" });
    const removed = await sourceCall(session, "DELETE", "/api/sources/Example");

    expect(list).toEqual({ writable: false, max_sources: POLICY.max_sources, sources: [] });
    expect([added.status, removed.status]).toEqual([409, 409]);
    expect((await added.json()).error).toBe(EN["hosted_settings.refused_not_seeded"]);
  });
});

describe("the Sources tab's feed health", () => {
  it("is judged by the thresholds cyris doctor is, from the one file both read", () => {
    expect([UNHEALTHY_FAILURE_STREAK, QUIET_DAYS]).toEqual([RULES.unhealthy_failure_streak, RULES.quiet_days]);
    const now = Date.parse("2026-11-24T06:00:00Z");
    const polled = { consecutive_failures: 0, newest_article_at: "2026-11-24T06:00:00.000Z" };

    expect(findings({ ...polled, consecutive_failures: UNHEALTHY_FAILURE_STREAK - 1 }, now)).toEqual([]);
    expect(findings({ ...polled, consecutive_failures: UNHEALTHY_FAILURE_STREAK }, now)).toEqual(["failing"]);
    expect(findings({ ...polled, newest_article_at: null }, now)).toEqual(["never_stored"]);
    const edge = new Date(now - QUIET_DAYS * 24 * 3600 * 1000);
    expect(findings({ ...polled, newest_article_at: edge.toISOString() }, now)).toEqual(["quiet"]);
    expect(findings({ ...polled, newest_article_at: new Date(edge.getTime() + 3600 * 1000).toISOString() }, now)).toEqual([]);
    // A stamp with no zone is UTC, as `_utc` reads it.
    expect(findings({ ...polled, newest_article_at: "2026-10-01 00:00:00" }, now)).toEqual(["quiet"]);
  });

  it("shows the record the tenant's own poll writes", async () => {
    const session = await signIn();
    await arrange("alpha", { rows: [{ name: "Down", type: "rss", url: "https://down.example/feed", config: { lane: "skim" } }] });
    await dbOf("alpha").query(
      "INSERT INTO feed_health (name, consecutive_failures, last_error, last_failed_at) VALUES ('Down', 1, 'HTTP 503', '2026-11-24T05:00:00.000Z')",
    );

    const [down] = await listed(session);

    expect(down.health).toMatchObject({ consecutive_failures: 1, last_error: "HTTP 503", problems: ["no article stored yet"] });
  });

  it("still lists the sources when the poll's tables cannot be read", async () => {
    const session = await signIn();
    await dbOf("alpha").query("DROP TABLE feed_health");

    const sources = await listed(session);

    expect(sources.length).toBeGreaterThan(0);
    expect(sources.map((source) => source.health)).toEqual(sources.map(() => null));
  });
});

// A reader's session is bound to one tenant, and its writes go to that tenant (ADR-0043); a write
// addressed to another tenant's site is refused before any route looks at it, with the one answer
// a tenant that does not exist gets.
describe("a write to another tenant's settings routes", () => {
  const WRITES = [
    ["POST", "/api/settings/values", { values: { "digest.max_articles_per_digest": 7 } }],
    ["POST", "/api/settings/schedule", { times: ["09:00"], timezone: "UTC" }],
    ["POST", "/api/settings/vote-similarity", { values: { [SEEDS]: 300 } }],
    ["POST", "/api/sources", { name: "Sneak", url: "https://sneak.example/feed" }],
    ["DELETE", "/api/sources/Hacker%20News", undefined],
    ["POST", "/api/sources/Hacker%20News/review", { decision: "keep" }],
  ];

  it("is refused for a reader signed in to another tenant, and bravo's settings, schedule and sources stay as they were", async () => {
    const session = await signIn();
    const bravo = await stateOf("bravo");
    const bravoSources = await sourceRows("bravo");
    const alpha = await stateOf("alpha");
    const alphaSources = await sourceRows("alpha");

    for (const [method, path, body] of WRITES) {
      const response = await call(`/t/bravo${path}`, { method, session, headers: SAME_ORIGIN, body });
      expect([response.status, await response.json()], `${method} ${path}`).toEqual([404, { error: "not found" }]);
    }

    expect(await stateOf("bravo")).toEqual(bravo);
    expect(await sourceRows("bravo")).toEqual(bravoSources);
    expect(await stateOf("alpha")).toEqual(alpha);
    expect(await sourceRows("alpha")).toEqual(alphaSources);
  });

  it("is answered as a write to a tenant that does not exist is, so the refusal does not say bravo exists", async () => {
    const session = await signIn();

    for (const [method, path, body] of WRITES) {
      const existing = await call(`/t/bravo${path}`, { method, session, headers: SAME_ORIGIN, body });
      const absent = await call(`/t/ghost${path}`, { method, session, headers: SAME_ORIGIN, body });
      const [seen, none] = [await existing.text(), await absent.text()];
      expect(existing.status, `${method} ${path}`).toBe(absent.status);
      expect(seen, `${method} ${path}`).toBe(none);
      expect(Object.fromEntries(existing.headers), `${method} ${path}`).toEqual(Object.fromEntries(absent.headers));
      expect(seen).not.toContain("bravo");
    }
  });
});

// ADR-0102: the page and its answers are worded in the interface language, and in the output
// language while that is empty or unsaved.
describe("the interface language on the hosted settings page", () => {
  const INTERFACE = "interface.language";

  it("is writable and open on the page, not locked for the operator", async () => {
    const session = await signIn();

    const { locked, fields, values } = await (await call("/api/settings", { session })).json();

    expect(POLICY.writable_settings).toContain(INTERFACE);
    expect(locked).not.toHaveProperty(INTERFACE);
    expect(fields[INTERFACE].tab).toBe("interface");
    // A tenant seeded with it holds the empty value, which is not set.
    expect(values[INTERFACE]).toBe("");
    expect(BUILT.pages.en.html).toContain('id="interface-language"');
  });

  it("saves a tag, and the empty value, and answers the catalog the page is worded in from then", async () => {
    const session = await signIn();

    const chosen = await (await save(session, { values: { [INTERFACE]: "zh-TW" } })).json();

    expect(chosen).toMatchObject({ ok: true, values: { [INTERFACE]: "zh-TW" }, ui_lang: "zh-Hant" });
    expect((await settingsOf("alpha"))[INTERFACE]).toBe("zh-TW");

    const cleared = await (await save(session, { values: { [INTERFACE]: "" } })).json();

    expect(cleared).toMatchObject({ ok: true, values: { [INTERFACE]: "" }, ui_lang: "en" });
    expect((await settingsOf("alpha"))[INTERFACE]).toBe("");
  });

  it("answers the output language's catalog while the interface language is empty, and its own once it is set", async () => {
    const session = await signIn();

    const output = await (await save(session, { values: { "digest.output_language": "zh-Hant" } })).json();
    const both = await (await save(session, { values: { [INTERFACE]: "en" } })).json();

    expect(output.ui_lang).toBe("zh-Hant");
    expect(both.ui_lang).toBe("en");
  });

  it("words the page in the interface language, whatever the output language", async () => {
    const session = await signIn();
    await bound.TENANT_DB.getByName("alpha").saveSettings([["digest.output_language", "en"], [INTERFACE, "zh-Hant"]]);

    const html = await (await call("/settings", { session })).text();
    const refusal = await (await save(session, { values: { "llm_provider.model": "x" } })).json();

    expect(untokened(html)).toBe(BUILT.pages["zh-Hant"].html);
    expect(refusal.error).toContain(ZH_HANT["lock_reason.operator-set"].text);
  });

  it("refuses a value that is no language tag, in the tenant's words, and keeps what it held", async () => {
    const session = await signIn();
    await bound.TENANT_DB.getByName("alpha").saveSettings([[INTERFACE, "zh-Hant"]]);

    const response = await save(session, { values: { [INTERFACE]: "not a tag" } });

    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({
      ok: false,
      field: INTERFACE,
      error: refusalText(translator("zh-Hant"), { reason: "language_tag", key: INTERFACE }),
    });
    expect((await settingsOf("alpha"))[INTERFACE]).toBe("zh-Hant");
  });
});


// A feed the catalog lacks, at an address the tenant holds none of, is fetched once at the save and
// saved only if it answers RSS or Atom (hosted_feed_check.js, ADR-0113).
describe("POST /api/sources: a new feed's one fetch", () => {
  const FEED = "https://new.example.org/feed.xml";
  const en = translator("en");
  const add = (session, url = FEED, name = "New", lane = "skim") => sourceCall(session, "POST", "/api/sources", { name, url, lane });

  it("saves a feed that answers RSS or Atom, with no entry, after one fetch of it", async () => {
    serve({ "https://atom.example.org/feed": answer(ATOM_FEED, { type: "application/atom+xml" }) });
    const session = await signIn();

    expect((await add(session)).status).toBe(200);
    expect((await add(session, "https://atom.example.org/feed", "Atom")).status).toBe(200);

    expect(server.asked).toEqual([FEED, "https://atom.example.org/feed"]);
    expect((await listed(session)).map((source) => source.name)).toEqual(expect.arrayContaining(["New", "Atom"]));
  });

  it.each([
    ["a 403", answer("blocked", { status: 403, type: "text/html" }), { reason: "url_forbidden", status: "403" }],
    ["a 404", answer("gone", { status: 404, type: "text/html" }), { reason: "url_http_status", status: "404" }],
    ["a page that links no feed", answer(htmlPage(), { type: "text/html" }), { reason: "url_not_feed" }],
    [
      "a page that links its feed",
      answer(htmlPage('<link rel="stylesheet" href="/a.css"><link type="application/rss+xml" rel="alternate" href="/rss.xml?a=1&amp;b=2">'), { type: "text/html; charset=utf-8" }),
      { reason: "url_not_feed_found", feed: "https://new.example.org/rss.xml?a=1&b=2" },
    ],
    ["a body past the poll's cap", answer(EMPTY_FEED, { headers: { "Content-Length": String(POLICY.poll.max_feed_bytes + 1) } }), { reason: "url_too_large", max: "5" }],
    ["no connection", () => Promise.reject(new TypeError("fetch failed")), { reason: "url_unreachable" }],
    [
      "a connection reset while the body is read",
      () => new Response(new ReadableStream({ pull: (stream) => stream.error(new TypeError("connection reset")) }), { headers: { "Content-Type": "application/rss+xml" } }),
      { reason: "url_unreachable" },
    ],
  ])("refuses %s on the URL field, and writes nothing", async (_, served, refusal) => {
    serve({ [FEED]: served });
    const session = await signIn();
    const before = await sourceRows("alpha");

    const response = await add(session);

    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ ok: false, error: refusalText(en, refusal), field: "url" });
    expect(await sourceRows("alpha")).toEqual(before);
  });

  it("says a 403 is the site refusing Cyris's server, and names the status", () => {
    const said = refusalText(en, { reason: "url_forbidden", status: "403" });
    expect(said).toContain("403");
    expect(said).toContain("refused Cyris's server");
  });

  it("refuses a feed that has not answered by the deadline, and writes nothing", async () => {
    serve({ [FEED]: hang });
    const session = await signIn();
    const before = await sourceRows("alpha");
    fakeTimers(vi, new Date("2026-11-24T06:00:00Z"));

    const response = await pastDeadline(add(session), vi);

    expect(await response.json()).toEqual({ ok: false, error: refusalText(en, { reason: "url_timeout", seconds: String(CHECK_DEADLINE_MS / 1000) }), field: "url" });
    expect(server.signals[0].aborted).toBe(true);
    expect(await sourceRows("alpha")).toEqual(before);
  });

  it("fetches no catalog feed, and no address the tenant holds, whatever its new lane or name", async () => {
    const session = await signIn();
    const { topics: _topics, ...pick } = FEED_CATALOG.feeds.at(-1);
    expect((await sourceCall(session, "POST", "/api/sources", pick)).status).toBe(200);
    expect(server.asked).toEqual([]);

    expect((await add(session)).status).toBe(200);
    expect((await add(session, FEED, "New", "read")).status).toBe(200);
    expect((await add(session, "https://NEW.example.org/feed.xml", "Renamed")).status).toBe(200);

    expect(server.asked).toEqual([FEED]);
  });
});
