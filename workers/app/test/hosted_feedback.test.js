// The hosted edition's feedback link (hosted_feedback.js): a mailto to the support address in the
// site bar of every page a signed-in reader gets, and on /help, whose subject and body are a
// template in the reader's UI language with their address and the page filled in.
import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import ZH_HANT from "../../../src/cyris/locales/zh-Hant.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import worker from "../src/hosted.js";
import { feedbackHref, feedbackLink, feedbackTemplate, feedbackWhen, injectFeedback, pageAddress } from "../src/hosted_feedback.js";
import { seedTenant } from "../src/hosted_seed.js";
import { translator } from "../src/hosted_settings.js";
import { SESSION_COOKIE } from "../src/hosted_session.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const SUPPORT = LEGAL.contacts.support;
const AT = new Date("2026-12-04T06:00:00Z");
const HTML = "text/html; charset=utf-8";

let bound;
let ctx;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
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
    CYRIS_ACCESS_AUD: "AUD-FEEDBACK",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  const registry = tenantRegistry(env);
  // alpha reads English, bravo Traditional Chinese; each has a source, so neither waits for the wizard.
  for (const [tenant, email] of [["alpha", "ana@example.com"], ["bravo", "bea@example.com"]]) {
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
    await registry.invite(tenant, email);
    const db = bound.TENANT_DB.getByName(tenant);
    await db.query("INSERT INTO sources (name, url, type, config) VALUES (?, 'https://feed.example/rss', 'rss', '{}')", [`Feed ${tenant}`]);
    await db.query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES ('2026-12-03', 'morning', '{}', 1, '2026-12-03T08:05:00+00:00')", []);
    for (const [path, body] of [
      ["/2026-12-03-morning.html", "digest"],
      ["/2026-12-03-morning-raw.html", "raw"],
      ["/index.html", "archive"],
    ]) {
      await db.query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, ?, ?, '')", [path, page(body), HTML]);
    }
  }
  await bound.TENANT_DB.getByName("bravo").saveSettings([["digest.output_language", "zh-Hant"]]);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  for (const key of Object.keys(env)) delete env[key];
});

// A page as a run writes it: the shared site bar, with its sign-in and sign-out links.
const page = (name) =>
  `<!doctype html><html><head><title>${name}</title></head><body><header class="site-bar"><nav class="site-nav">` +
  '<a class="label" href="/issues">Archive</a><a class="label settings-link" href="/settings">Settings</a>' +
  '<a class="label signin-link" href="/login" hidden>Sign in</a><a class="label signout-link" href="/logout" hidden>Sign out</a>' +
  "</nav></header>" + `<main>${name}</main></body></html>`;

async function call(path, { method = "GET", session, headers = {}, body, raw } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  const response = await worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers: sent, body: raw ?? body }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

async function signIn(email) {
  const form = { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" };
  await call("/login", { method: "POST", headers: form, raw: new URLSearchParams({ email }).toString() });
  const token = /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text)[1];
  const confirmed = await call("/login/confirm", { method: "POST", headers: form, raw: new URLSearchParams({ token }).toString() });
  return new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(confirmed.headers.get("Set-Cookie"))[1];
}

// The feedback links in a page's markup, decoded: their href's mailto address, subject and body,
// as a mail client reads them.
const FEEDBACK = /<a class="(?:label feedback-link|inline)" href="(mailto:[^"]*)">([^<]*)<\/a>/g;
function linksIn(html) {
  return [...html.matchAll(FEEDBACK)].map(([, href, text]) => ({ ...decoded(href.replaceAll("&amp;", "&")), text }));
}
function decoded(href) {
  const url = new URL(href);
  return {
    address: decodeURIComponent(url.pathname),
    subject: url.searchParams.get("subject"),
    // `URLSearchParams` would read a `+` as a space: RFC 6068 has none, so decode the raw query.
    body: decodeURIComponent(/[?&]body=([^&]*)/.exec(url.search)[1]),
  };
}

// ICU may put a narrow no-break space before AM/PM: compare with plain spaces.
const plain = (text) => text.replace(/[^\S\r\n]/g, " ");

// The template's lines of a decoded body, with the time's spacing made plain.
const linesOf = (body) => plain(body).split("\r\n");

// The time the pages are served at, AT (06:00 UTC), as the template words it: in UTC for a tenant
// with no zone and a reader with no session, and in Asia/Taipei (UTC+8, 14:00) for a tenant whose
// schedule names it.
const WHEN = {
  en: { UTC: "Dec 4, 2026, 6:00 AM UTC", "Asia/Taipei": "Dec 4, 2026, 2:00 PM Asia/Taipei" },
  "zh-Hant": { UTC: "2026年12月4日 清晨6:00 UTC", "Asia/Taipei": "2026年12月4日 下午2:00 Asia/Taipei" },
};

describe("the feedback link on the signed-in pages", () => {
  const PAGES = [
    ["the latest issue", "/"],
    ["an issue", "/20261203-1"],
    ["its raw page", "/20261203-1-raw"],
    ["the archive", "/issues"],
    ["the settings page", "/settings"],
  ];

  it.each(PAGES)("is in the site bar of %s, before Sign out, with the member and the page filled in", async (_name, path) => {
    const session = await signIn("ana@example.com");

    const response = await call(path, { session });
    const html = await response.text();
    const [link, ...others] = linksIn(html);

    expect(response.status).toBe(200);
    expect(others).toEqual([]);
    expect(link.text).toBe("Feedback");
    expect(link.address).toBe(SUPPORT);
    expect(link.subject).toBe(EN["feedback.subject"]);
    expect(linesOf(link.body)).toEqual([
      "Account email: ana@example.com",
      "",
      `Page: ${ORIGIN}${path}`,
      "",
      `When it happened: ${WHEN.en.UTC}`,
      "",
      "What went wrong:",
      "",
      "",
    ]);
    expect(html.indexOf("feedback-link")).toBeGreaterThan(html.indexOf("settings-link"));
    expect(html.indexOf("feedback-link")).toBeLessThan(html.indexOf("signout-link"));
  });

  it("is on the onboarding wizard of a reader with no source, the page the wizard is on", async () => {
    await tenantRegistry(env).inviteAddress("dee@example.com");
    const session = await signIn("dee@example.com");

    const html = await (await call("/onboarding", { session })).text();

    expect(linksIn(html).map(({ address, body }) => [address, body.split("\r\n")[0], body.split("\r\n")[2]])).toEqual([
      [SUPPORT, "Account email: dee@example.com", `Page: ${ORIGIN}/onboarding`],
    ]);
  });

  it("is on the pending-deletion page, which every page of the site becomes", async () => {
    const session = await signIn("ana@example.com");
    bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec(
      "UPDATE tenants SET status = 'pending_deletion', status_before_deletion = 'active', " +
        "deletion_requested_at = '2026-12-04T06:00:00+00:00', deletion_due_at = '2026-12-18T06:00:00+00:00' WHERE id = 'alpha'",
    );

    const html = await (await call("/issues", { session })).text();

    expect(html).toContain("Account paused");
    expect(linksIn(html).map(({ address, body }) => [address, body.split("\r\n")[0], body.split("\r\n")[2]])).toEqual([
      [SUPPORT, "Account email: ana@example.com", `Page: ${ORIGIN}/issues`],
    ]);
  });

  it("is worded and addressed in the catalog the tenant's language reaches, the zh-Hant one with `{text, source}` entries", async () => {
    const session = await signIn("bea@example.com");

    const html = await (await call("/issues", { session })).text();
    const [link] = linksIn(html);

    expect(link.text).toBe("回饋");
    expect(link.text).toBe(ZH_HANT["site.feedback"].text);
    expect(link.address).toBe(SUPPORT);
    expect(link.subject).toBe("Cyris 回饋");
    expect(linesOf(link.body)).toEqual([
      "帳號信箱：bea@example.com",
      "",
      `頁面：${ORIGIN}/issues`,
      "",
      `發生時間：${WHEN["zh-Hant"].UTC}`,
      "",
      "遇到的問題：",
      "",
      "",
    ]);
  });

  it("names the page by its address alone, never its query or fragment, and no other tenant's reader", async () => {
    const session = await signIn("ana@example.com");

    const [link] = linksIn(await (await call("/settings?from=onboarding", { session })).text());

    expect(link.body).toContain(`Page: ${ORIGIN}/settings\r\n`);
    expect(link.body).not.toContain("from=onboarding");
    expect(link.body).not.toContain("bea@example.com");
  });

  it("is added to no page without a session, and to no redirect or refusal", async () => {
    const session = await signIn("ana@example.com");

    expect((await call("/issues")).headers.get("Location")).toBe("/login?next=%2Fissues");
    const missing = await call("/20261203-2", { session });
    expect(missing.status).toBe(404);
    expect(linksIn(await missing.text())).toEqual([]);
  });
});

describe("the feedback link on /help, /privacy and /terms", () => {
  // The site bar's words, in `tag`'s catalog, in the bar's order, and its Feedback mail, decoded.
  const catalogWord = (tag, key) => (tag === "en" ? EN[key] : ZH_HANT[key].text);
  const barOf = (html) => {
    const nav = /<nav class="site-nav" aria-label="([^"]*)">(.*?)<\/nav>/s.exec(html);
    return {
      label: nav[1],
      words: [...nav[2].matchAll(/<a [^>]*>([^<]*)<\/a>/g)].map((match) => match[1]),
      feedback: linksIn(nav[2])[0],
      lang: /^<!doctype html><html lang="([^"]*)">/.exec(html)[1],
    };
  };
  // The bar's words: the anonymous reader's end with Sign in; the signed-in reader's, after the document
  // links, are the settings page's: Archive, Settings, Feedback, Sign out.
  const DOCUMENT_KEYS = ["legal.help", "legal.privacy", "legal.terms"];
  const wordsOf = (tag, signedIn = false) =>
    [...DOCUMENT_KEYS, ...(signedIn ? ["site.archive", "site.settings", "site.feedback", "site.sign_out"] : ["site.feedback", "legal.sign_in"])].map(
      (key) => catalogWord(tag, key),
    );

  it("is in the site bar of each, in English for a reader with no session or language, with the address left blank to fill", async () => {
    for (const path of ["/help", "/privacy", "/terms"]) {
      const bar = barOf(await (await call(path)).text());
      const link = bar.feedback;

      expect(bar.lang, path).toBe("en");
      expect(bar.label, path).toBe(EN["legal.nav"]);
      expect(bar.words, path).toEqual(wordsOf("en"));
      expect(link.address, path).toBe(SUPPORT);
      expect(link.subject, path).toBe(EN["feedback.subject"]);
      expect(link.body.split("\r\n")[0], path).toBe("Account email: ");
      expect(link.body, path).toContain(`Page: ${ORIGIN}${path}\r\n`);
      expect(linesOf(link.body)[4], path).toBe(`When it happened: ${WHEN.en.UTC}`);
    }
  });

  it.each(["/help", "/privacy", "/terms"])("words %s's bar and mail in the signed-in tenant's language, with the member's address", async (path) => {
    const session = await signIn("bea@example.com");

    const response = await call(path, { session, headers: { "Accept-Language": "en" } });
    const bar = barOf(await response.text());

    expect(bar.lang).toBe("zh-Hant");
    expect(bar.label).toBe(ZH_HANT["legal.nav"].text);
    expect(bar.words).toEqual(wordsOf("zh-Hant", true));
    expect(bar.words[5]).toBe("回饋");
    expect(bar.feedback.address).toBe(SUPPORT);
    expect(bar.feedback.subject).toBe("Cyris 回饋");
    expect(linesOf(bar.feedback.body)).toEqual([
      "帳號信箱：bea@example.com",
      "",
      `頁面：${ORIGIN}${path}`,
      "",
      `發生時間：${WHEN["zh-Hant"].UTC}`,
      "",
      "遇到的問題：",
      "",
      "",
    ]);
  });

  // ADR-0102: the bar follows the tenant's interface language; its output language words it only
  // while no interface language is set.
  it.each([
    ["ana@example.com", "alpha", "zh-Hant", "zh-Hant"],
    ["bea@example.com", "bravo", "en", "en"],
    ["bea@example.com", "bravo", "", "zh-Hant"],
  ])("words /help's bar and mail in %s's interface language, else the output language", async (email, tenant, interfaceLanguage, tag) => {
    await bound.TENANT_DB.getByName(tenant).saveSettings([["interface.language", interfaceLanguage]]);
    const session = await signIn(email);

    const bar = barOf(await (await call("/help", { session })).text());

    expect(bar.lang).toBe(tag);
    expect(bar.words).toEqual(wordsOf(tag, true));
    expect(bar.feedback.subject).toBe(tag === "en" ? EN["feedback.subject"] : "Cyris 回饋");
    expect(bar.feedback.body.split("\r\n")[0]).toBe(`${tag === "en" ? "Account email: " : "帳號信箱："}${email}`);
  });

  it("follows the tenant, not the header, for an English tenant whose browser asks for Chinese", async () => {
    const session = await signIn("ana@example.com");

    const bar = barOf(await (await call("/privacy", { session, headers: { "Accept-Language": "zh-TW" } })).text());

    expect(bar.words).toEqual(wordsOf("en", true));
    expect(bar.feedback.subject).toBe(EN["feedback.subject"]);
    expect(bar.feedback.body.split("\r\n")[0]).toBe("Account email: ana@example.com");
  });

  it.each([
    ["zh-TW", "zh-Hant"],
    ["zh-HK,en;q=0.5", "zh-Hant"],
    ["yue-Hant-HK,yue;q=0.9,en;q=0.8", "zh-Hant"],
    ["zh-CN, zh-TW;q=0.5", "zh-Hant"],
    ["en", "en"],
    ["en-GB,en;q=0.8", "en"],
    ["fr, ja;q=0.5", "en"],
    ["zh-TW;q=0, en;q=0.1", "en"],
    ["*", "en"],
    ["", "en"],
    ["not a tag!!", "en"],
  ])("words the bar and mail of a reader with no session by Accept-Language %j in %s", async (accept, tag) => {
    const bar = barOf(await (await call("/terms", { headers: { "Accept-Language": accept } })).text());

    expect(bar.lang).toBe(tag);
    expect(bar.words).toEqual(wordsOf(tag));
    expect(bar.feedback.subject).toBe(tag === "en" ? EN["feedback.subject"] : ZH_HANT["feedback.subject"].text);
    expect(bar.feedback.body.split("\r\n")[0]).toBe(tag === "en" ? "Account email: " : "帳號信箱：");
  });

  it("takes a cookie that opens nothing for no session: the header's language, no cookie set or cleared", async () => {
    const response = await call("/help", { session: "x".repeat(43), headers: { "Accept-Language": "zh-TW" } });

    expect(response.status).toBe(200);
    expect(response.headers.get("Set-Cookie")).toBeNull();
    expect(barOf(await response.text()).words).toEqual(wordsOf("zh-Hant"));
  });

  it("fills the member's address into the help page's own Feedback link too, in the block's language", async () => {
    const session = await signIn("bea@example.com");

    const html = await (await call("/help", { session })).text();
    const blocks = Object.fromEntries(
      ["zh-Hant", "en"].map((tag) => [tag, new RegExp(`<article class="doc" id="${tag}" lang="${tag}">(.*?)</article>`, "s").exec(html)[1]]),
    );

    expect(linksIn(blocks.en)[0].body.split("\r\n")[0]).toBe("Account email: bea@example.com");
    expect(linksIn(blocks["zh-Hant"])[0].body.split("\r\n")[0]).toBe("帳號信箱：bea@example.com");
  });

  it.each(["GET", "HEAD"])("is kept out of every cache and varies by the cookie and Accept-Language, whoever reads it (%s)", async (method) => {
    const session = await signIn("bea@example.com");

    for (const request of [{}, { session }, { headers: { "Accept-Language": "zh-TW" } }]) {
      for (const path of ["/help", "/privacy", "/terms"]) {
        const response = await call(path, { method, ...request });
        expect(response.headers.get("Cache-Control"), path).toBe("no-store");
        expect(response.headers.get("Vary"), path).toBe("Cookie, Accept-Language");
      }
    }
  });

  it("gives each reader their own page when two read one URL in a row", async () => {
    const session = await signIn("bea@example.com");

    const first = barOf(await (await call("/help", { session })).text());
    const second = barOf(await (await call("/help", { headers: { "Accept-Language": "en" } })).text());
    const third = barOf(await (await call("/help")).text());

    expect([first.lang, second.lang, third.lang]).toEqual(["zh-Hant", "en", "en"]);
    expect(second.feedback.body).not.toContain("bea@example.com");
  });

  // The nav's links as [class, href, text], to compare with the settings page's bar.
  const linkRows = (html) => {
    const nav = /<nav class="site-nav"[^>]*>(.*?)<\/nav>/s.exec(html)[1];
    return [...nav.matchAll(/<a class="([^"]*?)"(?: href="([^"]*)")?[^>]*>([^<]*)<\/a>/g)].map(([, classes, href, text]) => [classes, href, text]);
  };

  it.each(["/help", "/privacy", "/terms"])("gives a signed-in reader of %s the settings bar's links, Sign out among them and no Sign in", async (path) => {
    const session = await signIn("bea@example.com");

    const signed = await (await call(path, { session })).text();
    const rows = linkRows(signed);
    const settings = linkRows(await (await call("/settings", { session })).text());
    const words = wordsOf("zh-Hant", true);

    // After Help, Privacy and Terms: Archive, Settings, Feedback and Sign out, in the settings bar's order.
    expect(rows.map(([, , text]) => text)).toEqual(words);
    expect(rows.slice(3).map(([, href]) => href)).toEqual(["/issues", "/settings", expect.stringMatching(/^mailto:/), "/logout"]);
    // Feedback and Sign out carry the classes the settings page's bar gives them.
    expect(rows.slice(5).map(([classes]) => classes)).toEqual(["label feedback-link", "label signout-link"]);
    expect(settings.map(([classes]) => classes)).toEqual(expect.arrayContaining(["label feedback-link", "label signout-link"]));
    // Nothing is hidden, and no Sign in link is there.
    expect(signed).not.toContain(" hidden");
    expect(signed).not.toContain('href="/login"');
    expect(rows.map(([, , text]) => text)).not.toContain(catalogWord("zh-Hant", "legal.sign_in"));
  });

  it.each(["/help", "/privacy", "/terms"])("keeps Sign in and no Sign out on %s for a reader with no session", async (path) => {
    const html = await (await call(path)).text();
    const texts = linkRows(html).map(([, , text]) => text);

    expect(texts).toContain(EN["legal.sign_in"]);
    expect(texts).not.toContain(EN["site.sign_out"]);
    expect(html).not.toContain("signout-link");
    expect(html).not.toContain('href="/issues"');
    expect(html).not.toContain('href="/settings"');
  });

  it("has a short section on /help with the link in each language's own block", async () => {
    const html = await (await call("/help")).text();
    const blocks = Object.fromEntries(
      ["zh-Hant", "en"].map((tag) => [tag, new RegExp(`<article class="doc" id="${tag}" lang="${tag}">(.*?)</article>`, "s").exec(html)[1]]),
    );

    for (const [tag, text] of [["zh-Hant", "回饋"], ["en", "Feedback"]]) {
      const [link, ...others] = linksIn(blocks[tag]);
      expect(others).toEqual([]);
      expect(link.text).toBe(text);
      expect(link.address).toBe(SUPPORT);
      expect(link.subject).toBe(tag === "en" ? "Cyris feedback" : "Cyris 回饋");
      expect(link.body.split("\r\n")[0]).toBe(tag === "en" ? "Account email: " : "帳號信箱：");
    }
    expect(blocks.en).toContain(EN["help.feedback"]);
    expect(blocks["zh-Hant"]).toContain(ZH_HANT["help.feedback"].text);
  });
});

describe("the mailto's encoding", () => {
  const t = translator("en");
  // RFC 6068: a header value holds no raw `&`, `?`, `#`, `=`, `+`, space, `%` or non-ASCII.
  const AWKWARD = "a&b?c#d e=f+g%h 例え@例.example";

  it("percent-encodes a value with &, ?, #, spaces and non-ASCII, so it decodes to itself and ends no field", () => {
    const href = feedbackHref(t, { email: AWKWARD, url: `https://app.example/p?x=1&y=2#frag ${AWKWARD}`, when: AWKWARD });
    const [, query] = href.split("?");

    expect(href.startsWith(`mailto:${SUPPORT}?subject=`)).toBe(true);
    // One `?`, one `&` between the two fields, no `#`, space or non-ASCII anywhere in the URL.
    expect(href.match(/\?/g)).toHaveLength(1);
    expect(query.match(/&/g)).toHaveLength(1);
    expect(href).not.toMatch(/[#\s]|[^\x21-\x7e]/);
    expect(href).toMatch(/%26b%3Fc%23d%20e%3Df%2Bg%25h%20%E4%BE%8B%E3%81%88%40%E4%BE%8B\.example/);
    expect(href).toContain("%0D%0A");
    expect(href).not.toMatch(/[\r\n]/);

    const { body } = decoded(href);
    expect(body.split("\r\n")[0]).toBe(`Account email: ${AWKWARD}`);
    expect(body).toContain(`Page: https://app.example/p?x=1&y=2#frag ${AWKWARD}\r\n`);
    expect(body).toContain(`When it happened: ${AWKWARD}\r\n`);
  });

  it("decodes, whatever the page's markup does to it, to the template the catalog holds", () => {
    const when = feedbackWhen("en", AT, "Asia/Taipei");
    const html = feedbackLink("en", { email: AWKWARD, url: "https://app.example/p", when });
    const [link] = linksIn(html);

    expect(link.body).toBe(feedbackTemplate(t, { email: AWKWARD, url: "https://app.example/p", when }).body);
    expect(html).not.toMatch(/&(?!amp;)/);
  });

  it("names the page by origin and path", () => {
    expect(pageAddress("https://app.example/20261203-1?token=x#y")).toBe("https://app.example/20261203-1");
  });

  it("leaves a response that is no HTML page as it is", () => {
    const json = new Response("{}", { headers: { "Content-Type": "application/json" } });

    expect(injectFeedback(json, { tag: "en", email: "", url: "https://app.example/x", at: AT })).toBe(json);
  });
});

describe("the time the template names", () => {
  // The clock is the one given, never the real one: `AT` is passed in, and the pages' tests above
  // fix the Worker's by faking Date.
  it.each([
    ["en", "UTC", WHEN.en.UTC],
    ["en", "Asia/Taipei", WHEN.en["Asia/Taipei"]],
    ["zh-Hant", "UTC", WHEN["zh-Hant"].UTC],
    ["zh-Hant", "Asia/Taipei", WHEN["zh-Hant"]["Asia/Taipei"]],
  ])("is written in %s for the zone %s, with the zone named", (tag, zone, expected) => {
    expect(plain(feedbackWhen(tag, AT, zone))).toBe(expected);
  });

  it.each([[undefined], [null], [""], ["Mars/Olympus"]])("is UTC, named, for the zone %j", (zone) => {
    expect(plain(feedbackWhen("en", AT, zone))).toBe(WHEN.en.UTC);
  });

  it("moves the date with the zone, so a time past midnight in the tenant's zone is the next day there", () => {
    const late = new Date("2026-12-04T17:07:00Z");

    expect(plain(feedbackWhen("en", late, "Asia/Taipei"))).toBe("Dec 5, 2026, 1:07 AM Asia/Taipei");
    expect(plain(feedbackWhen("en", late, "UTC"))).toBe("Dec 4, 2026, 5:07 PM UTC");
  });

  it("fills the template's third line, with the problem's request last", () => {
    const { body } = feedbackTemplate(translator("en"), { email: "a@b.example", url: "https://x.example/p", when: "NOW" });

    expect(body.split("\r\n")).toEqual([
      "Account email: a@b.example",
      "",
      "Page: https://x.example/p",
      "",
      "When it happened: NOW",
      "",
      "What went wrong:",
      "",
      "",
    ]);
  });
});

describe("the time and zone on the pages", () => {
  const timeOf = (html) => linesOf(linksIn(html)[0].body)[4];

  it("is in the tenant's schedule zone on a signed-in page, in the tenant's language", async () => {
    tenantRegistry(env).setSchedule("alpha", { times: ["08:00"], timeZone: "Asia/Taipei" });
    tenantRegistry(env).setSchedule("bravo", { times: ["08:00"], timeZone: "Asia/Taipei" });

    const english = await (await call("/issues", { session: await signIn("ana@example.com") })).text();
    const chinese = await (await call("/issues", { session: await signIn("bea@example.com") })).text();

    expect(timeOf(english)).toBe(`When it happened: ${WHEN.en["Asia/Taipei"]}`);
    expect(timeOf(chinese)).toBe(`發生時間：${WHEN["zh-Hant"]["Asia/Taipei"]}`);
  });

  it("is in the tenant's zone on /help, /privacy and /terms for a signed-in reader, UTC for an anonymous one", async () => {
    tenantRegistry(env).setSchedule("alpha", { times: ["08:00"], timeZone: "Asia/Taipei" });
    const session = await signIn("ana@example.com");

    for (const path of ["/help", "/privacy", "/terms"]) {
      const signedIn = (await (await call(path, { session })).text()).match(FEEDBACK);
      const anonymous = await (await call(path)).text();

      expect(plain(decoded(signedIn[0].match(/href="([^"]*)"/)[1].replaceAll("&amp;", "&")).body), path).toContain(
        `When it happened: ${WHEN.en["Asia/Taipei"]}`,
      );
      expect(timeOf(anonymous), path).toBe(`When it happened: ${WHEN.en.UTC}`);
    }
    // The /help body's links (the bar's and one in each language's block) all name the zone.
    const help = linksIn(await (await call("/help", { session })).text());
    expect(help).toHaveLength(3);
    for (const { body } of help) expect(body).toMatch(/ Asia\/Taipei\r\n/);
  });

  it("is UTC for a tenant whose registry holds no zone, and follows the clock it is given", async () => {
    const session = await signIn("ana@example.com");

    vi.setSystemTime(new Date("2026-12-04T17:07:00Z"));
    const html = await (await call("/issues", { session })).text();

    expect(timeOf(html)).toBe("When it happened: Dec 4, 2026, 5:07 PM UTC");
  });
});
