// The hosted service's help page, /help: public, beside the privacy policy and terms
// (hosted_legal.js), and telling a reader how to give their digest each kind of source and what
// happens next, in both languages (ADR-0062).
import { afterEach, beforeEach, describe, it, expect } from "vitest";
import { createHash } from "node:crypto";
import { env } from "cloudflare:workers";
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import ZH_HANT from "../../../src/cyris/locales/zh-Hant.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import POLICY from "../src/hosted_settings_policy.json" with { type: "json" };
import worker from "../src/hosted.js";
import { MCP_PATH, TOOL_NAME } from "../src/hosted_mcp.js";
import { FORWARDING_TOOL } from "../src/hosted_mcp_forwarding.js";
import { SEARCH_TOOL } from "../src/hosted_mcp_search.js";
import { SOURCE_TOOLS } from "../src/hosted_mcp_sources.js";
import { PRIVATE_HEADERS } from "../src/hosted_pages.js";
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import { SESSION_COOKIE } from "../src/hosted_session.js";
import { namespace, registryNamespace } from "./sql_storage.js";

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;

beforeEach(() => {
  Object.assign(env, {
    REGISTRY: registryNamespace(),
    TENANT_DB: namespace(),
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
  });
});

afterEach(() => {
  for (const key of Object.keys(env)) delete env[key];
});

const call = (path, { method = "GET", headers = {}, host = DOMAIN } = {}) =>
  worker.fetch(new Request(`https://${host}${path}`, { method, headers }), env, { waitUntil: () => {} });

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fragments = (message) =>
  message
    .split(/\{\$\w+\}/)
    .map((part) => part.trim())
    .filter(Boolean)
    .map(escape);
const block = (html, tag) => new RegExp(`<article class="doc" id="${tag}" lang="${tag}">(.*?)</article>`, "s").exec(html)?.[1];
const HELP_KEYS = Object.keys(EN).filter((key) => key.startsWith("help.") && key !== "help.description");

describe("/help", () => {
  it("answers anyone, signed in or not, with no cookie read or set", async () => {
    for (const headers of [{}, { Cookie: `${SESSION_COOKIE}=${"x".repeat(43)}` }]) {
      const response = await call("/help", { headers });

      expect(response.status).toBe(200);
      expect(response.headers.get("Content-Type")).toBe("text/html; charset=utf-8");
      expect(response.headers.get("Set-Cookie")).toBeNull();
      expect(response.headers.get("Cache-Control")).toBe("no-store");
      for (const [name, value] of Object.entries(PRIVATE_HEADERS)) expect(response.headers.get(name)).toBe(value);
    }
  });

  it("is a reader host's page alone", async () => {
    expect((await call("/help", { host: "ops.cyris.example" })).status).toBe(404);
  });

  it("runs no script but the theme's and allows only its own style, as the legal pages", async () => {
    const response = await call("/help");
    const html = (await response.text()).replace(BUILT.theme_script.html, "");
    const style = /<style>(.*?)<\/style>/s.exec(html)[1];

    expect(response.headers.get("Content-Security-Policy").split("; ")).toEqual([
      "default-src 'none'",
      `script-src '${BUILT.theme_script.hash}'`,
      `style-src 'sha256-${createHash("sha256").update(style).digest("base64")}'`,
      "form-action 'none'",
      "base-uri 'none'",
      "frame-ancestors 'none'",
    ]);
    expect(html).not.toMatch(/<script|<link|<img|<form|\sstyle="/);
    expect(html).not.toMatch(/(href|src|action)="https?:/);
  });

  it("takes GET and HEAD alone", async () => {
    expect((await call("/help", { method: "HEAD" })).status).toBe(200);
    const refused = await call("/help", { method: "POST" });
    expect(refused.status).toBe(405);
    expect(refused.headers.get("Allow")).toBe("GET, HEAD");
  });

  it("says everything in Traditional Chinese first, then in English", async () => {
    const html = await (await call("/help")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(HELP_KEYS.length).toBeGreaterThan(10);
    expect(html.indexOf('<article class="doc" id="zh-Hant"')).toBeLessThan(html.indexOf('<article class="doc" id="en"'));
    for (const key of HELP_KEYS) {
      expect(ZH_HANT[key]?.source, key).toBe(EN[key]);
      for (const part of fragments(ZH_HANT[key].text)) expect(chinese, key).toContain(part);
      for (const part of fragments(EN[key])) expect(english, key).toContain(part);
    }
    expect(html).toContain(`<h1 class="display" lang="zh-Hant">${ZH_HANT["help.title"].text}</h1>`);
    expect(html).toContain(`<meta name="description" content="${escape(EN["help.description"])}">`);
  });

  it("covers subscribing, Gmail forwarding, feeds, votes, publish times and whom to write to", async () => {
    const english = block(await (await call("/help")).text(), "en");
    const headings = [...english.matchAll(/<h2 class="heading">(.*?)<\/h2>/g)].map((match) => match[1]);

    expect(headings.slice(1)).toEqual(
      ["newsletter", "gmail", "rss", "votes", "schedule", "ai", "contact", "feedback"].map((topic) => escape(EN[`help.${topic}_heading`])),
    );
    expect(english).toContain(`<a href="mailto:${LEGAL.contacts.support}">${LEGAL.contacts.support}</a>`);
    // The numbers it states are the ones the Worker holds.
    expect(english).toContain(escape(EN["help.rss"]).replace("{$max}", String(POLICY.max_sources)));
    expect(english).toContain(escape(EN["help.gmail_held"]).replace("{$days}", String(LEGAL.newsletter_hold_days)));
  });

  it("teaches subscribing with the reader's own email and forwarding from Gmail, not subscribing with the digest's address", async () => {
    const html = await (await call("/help")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(EN["help.newsletter_subscribe"]).toContain("with your own email");
    expect(EN["help.newsletter_subscribe"]).not.toContain("instead of your own");
    expect(english).not.toContain("subscribe with that address");
    expect(Object.keys(EN)).not.toContain("help.newsletter_confirm");
    // Both languages say to open the confirmation link, and to enter a code only if the message shows one.
    expect(EN["help.gmail_code"]).toMatch(/confirmation link, or enter its code in Gmail if the message shows one/);
    expect(ZH_HANT["help.gmail_code"].text).toMatch(/確認連結；信裡若有確認碼/);
    for (const text of [EN["help.gmail_code"], EN["inbox.guide_verify"], ZH_HANT["help.gmail_code"].text, ZH_HANT["inbox.guide_verify"].text]) {
      expect(text).not.toMatch(/some languages|部分語言/);
    }
    expect(english).toContain(escape(EN["help.gmail_filter"]));
    // The Chinese keeps Gmail's menu names in English, in quotes, where it is not certain of Gmail's own.
    for (const name of ["Settings", "See all settings", "Forwarding and POP/IMAP", "Add a forwarding address", "Create filter", "Forward it"]) {
      expect(chinese).toContain(`「${name}」`);
    }
  });

  it("is help, not a legal text: it claims no authoritative language and no date of change", async () => {
    const html = await (await call("/help")).text();

    expect(html).not.toContain(escape(EN["legal.prevails"]));
    expect(html).not.toContain(escape(ZH_HANT["legal.prevails"].text));
    expect(html).not.toContain(LEGAL.updated);
  });
});

describe("/help's connection instructions for an AI tool", () => {
  it("gives this host's MCP server URL, says an active account comes first, and names the six tools, in both languages", async () => {
    const html = await (await call("/help")).text();
    const url = `${ORIGIN}${MCP_PATH}`;

    for (const [tag, catalog] of [["zh-Hant", (key) => ZH_HANT[key].text], ["en", (key) => EN[key]]]) {
      const text = block(html, tag);
      const section = new RegExp(`<h2 class="heading">${escape(catalog("help.ai_heading"))}</h2>(.*?)</section>`, "s").exec(text)?.[1];

      expect(section, tag).toBeDefined();
      expect(section, tag).toContain(escape(catalog("help.ai_add").replace("{$url}", url)));
      expect(section, tag).toContain(escape(catalog("help.ai_intro")));
      // The six tools the server lists, each by its name, one list item apiece.
      const items = [...section.matchAll(/<li>(.*?)<\/li>/g)].map((match) => match[1]);
      expect(items.map((item) => item.split(" ")[0]), tag).toEqual([TOOL_NAME, SEARCH_TOOL, ...SOURCE_TOOLS, FORWARDING_TOOL]);
    }
    expect(EN["help.ai_intro"]).toContain("active Cyris account");
  });
});

describe("the way to /help", () => {
  it.each(["/help", "/privacy", "/terms"])("is the first link of %s's site bar, beside the legal pages, the feedback link and the sign-in", async (path) => {
    const html = await (await call(path)).text();
    const nav = /<nav class="site-nav"[^>]*>(.*?)<\/nav>/s.exec(html)[1];

    expect([...nav.matchAll(/href="([^"]+)"/g)].map((match) => match[1])).toEqual([
      "/help",
      "/privacy",
      "/terms",
      expect.stringMatching(/^mailto:support@readcyris\.com\?/),
      "/login",
    ]);
    expect(nav).toContain(`<a class="label" href="${path}" aria-current="page">`);
  });

  it.each(["/login", "/login/confirm", "/logout"])("is on the sign-in page %s", async (path) => {
    expect(await (await call(path)).text()).toContain('<a href="/help">Help</a>');
  });
});
