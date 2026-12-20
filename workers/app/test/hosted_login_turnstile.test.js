import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import worker from "../src/hosted.js";
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { namespace, registryNamespace } from "./sql_storage.js";

// The head script every page carries (ADR-0114), as a pattern: its hash holds "+" and "/".
const THEME_HASH = BUILT.theme_script.hash.replace(/[+/]/g, "\\$&");

// The bot check in front of the email sign-in form (Cloudflare Turnstile): hosted.js over the real
// registry, Siteverify faked at the one fetch the Worker makes to it. Any other URL throws.

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const SITEKEY = "0x4AAAAAAA-login-sitekey";
const SECRET = "turnstile-login-SECRET";
const SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify";
const CHALLENGES = "https://challenges.cloudflare.com";
const AT = new Date("2026-12-18T06:00:00Z");

let bound;
let ctx;
let siteverify;

// Siteverify's side: each call is recorded, and answered with `answer()`, which a test sets.
function fakeSiteverify() {
  const fake = {
    calls: [],
    answer: () => Response.json({ success: true, action: "login", hostname: DOMAIN }),
    async fetch(input, init = {}) {
      const url = String(input instanceof Request ? input.url : input);
      if (url === "https://oauth2.googleapis.com/token") return Response.json({ error: "invalid_grant" }, { status: 400 });
      if (url !== SITEVERIFY) throw new Error(`no network in a test: ${url}`);
      fake.calls.push(Object.fromEntries(new URLSearchParams(init.body)));
      return fake.answer();
    },
  };
  return fake;
}

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  siteverify = fakeSiteverify();
  vi.stubGlobal("fetch", (...args) => siteverify.fetch(...args));
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL: { sent: [], async send(message) { this.sent.push(message); } } };
  Object.assign(env, bound, {
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
    CYRIS_HOSTED_GOOGLE_CLIENT_ID: "client-1.apps.googleusercontent.example",
    CYRIS_HOSTED_GOOGLE_CLIENT_SECRET: "google-client-SECRET",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  const registry = tenantRegistry(env);
  await registry.register("alpha");
  await registry.invite("alpha", "ana@example.com");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  for (const key of Object.keys(env)) delete env[key];
});

const turnOn = () => Object.assign(env, { CYRIS_LOGIN_TURNSTILE_SITEKEY: SITEKEY, CYRIS_LOGIN_TURNSTILE_SECRET: SECRET });

async function call(path, { method = "GET", form, cookies = [] } = {}) {
  const headers = new Headers();
  if (cookies.length) headers.set("Cookie", cookies.join("; "));
  let body;
  if (form) {
    headers.set("Content-Type", "application/x-www-form-urlencoded");
    headers.set("Origin", ORIGIN);
    body = new URLSearchParams(form).toString();
  }
  const response = await worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers, body }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

const rows = (table) => bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec(`SELECT * FROM ${table}`).toArray();
const policy = (response) => response.headers.get("Content-Security-Policy");
const directive = (response, name) => policy(response).split("; ").find((each) => each.startsWith(`${name} `));
const widget = `<div class="cf-turnstile" data-sitekey="${SITEKEY}" data-action="login"></div>`;
const askFor = (extra = {}) => call("/login", { method: "POST", form: { email: "ana@example.com", ...extra } });

// Every sign-in page that draws the email form, and what asks for it, with the Worker as configured.
const FORM_PAGES = [
  ["GET /login", () => call("/login")],
  ["a 405 of /login", () => call("/login", { method: "PUT" })],
  ["a 405 of the Google start", () => call("/login/google")],
];

describe("with the check off", () => {
  it.each([
    ["both unset", {}],
    ["only the site key set", { CYRIS_LOGIN_TURNSTILE_SITEKEY: SITEKEY }],
    ["only the secret set", { CYRIS_LOGIN_TURNSTILE_SECRET: SECRET }],
  ])("answers as without it with %s", async (_, set) => {
    Object.assign(env, set);

    for (const [, draw] of FORM_PAGES) {
      const response = await draw();
      const html = await response.text();
      expect(html).not.toContain("cf-turnstile");
      expect(html).not.toContain("challenges.cloudflare.com");
      expect(policy(response)).not.toContain("challenges.cloudflare.com");
      expect(directive(response, "script-src")).toMatch(new RegExp(`^script-src '${THEME_HASH}' 'sha256-[^']+'$`));
      expect(directive(response, "frame-src")).toBeUndefined();
    }
    const sent = await askFor();
    expect(sent.status).toBe(200);
    expect(await sent.text()).toContain("a sign-in link is on its way");
    expect(rows("sign_in_asks")).toHaveLength(1);
    expect(bound.MAIL.sent).toHaveLength(1);
    expect(siteverify.calls).toEqual([]);
  });
});

describe("with the check on", () => {
  beforeEach(turnOn);

  it.each(FORM_PAGES)("draws the widget in the form of %s, and lets only its host load and frame", async (_, draw) => {
    const response = await draw();
    const html = await response.text();

    expect(html).toContain(widget);
    expect(html).toContain(`<script src="${CHALLENGES}/turnstile/v0/api.js" async defer></script>`);
    const form = html.slice(html.indexOf('<form method="post" action="/login"'), html.indexOf("</form>"));
    expect(form).toContain(widget);
    expect(directive(response, "script-src")).toMatch(new RegExp(`^script-src '${THEME_HASH}' 'sha256-[^']+' ${CHALLENGES}$`));
    expect(directive(response, "frame-src")).toBe(`frame-src ${CHALLENGES}`);
    expect(directive(response, "default-src")).toBe("default-src 'none'");
  });

  it("draws it on the page of a Google flow that declined, with the same wider policy", async () => {
    const started = await call("/login/google", { method: "POST", form: {} });
    expect(started.status).toBe(303);
    const state = new URL(started.headers.get("Location")).searchParams.get("state");
    const flow = started.headers.getSetCookie().find((cookie) => cookie.startsWith("__Host-google_sign_in=")).split(";")[0];

    const declined = await call(`/login/google/callback?${new URLSearchParams({ error: "access_denied", state })}`, { cookies: [flow] });

    expect(declined.status).toBe(200);
    const html = await declined.text();
    expect(html).toContain(widget);
    expect(directive(declined, "script-src")).toContain(CHALLENGES);
    expect(directive(declined, "frame-src")).toBe(`frame-src ${CHALLENGES}`);
  });

  it("leaves the Google start, the confirm page and the pages without the form as they were", async () => {
    const started = await call("/login/google", { method: "POST", form: {} });
    expect(started.status).toBe(303);
    expect(started.headers.get("Location")).toMatch(/^https:\/\/accounts\.google\.com\//);
    expect(started.headers.get("Content-Security-Policy")).toBeNull();

    for (const path of ["/login/confirm", "/logout"]) {
      const response = await call(path);
      expect(policy(response)).not.toContain("challenges.cloudflare.com");
      expect(directive(response, "frame-src")).toBeUndefined();
      expect(await response.text()).not.toContain("cf-turnstile");
    }
    const sent = await call("/login/confirm", { method: "POST", form: { token: "x" } });
    expect(policy(sent)).not.toContain("challenges.cloudflare.com");
  });

  it("issues the link as it does without the check when Siteverify passes the token", async () => {
    const sent = await askFor({ "cf-turnstile-response": "token-1" });

    expect(sent.status).toBe(200);
    expect(await sent.text()).toContain("a sign-in link is on its way");
    expect(siteverify.calls).toEqual([{ secret: SECRET, response: "token-1" }]);
    expect(rows("sign_in_asks")).toHaveLength(1);
    expect(bound.MAIL.sent).toHaveLength(1);
    expect(bound.MAIL.sent[0].to).toBe("ana@example.com");
  });

  const nothingIssued = async (response) => {
    expect(response.status).toBe(403);
    const html = await response.text();
    expect(html).toContain(EN["sign_in.check_failed"]);
    expect(html).toContain('<a href="/login">');
    expect(html).not.toContain(EN["sign_in.sent"].slice(0, 20));
    expect(rows("sign_in_asks")).toEqual([]);
    expect(rows("invites").filter((row) => row.used_at === null && row.email === "ana@example.com")).toEqual([]);
    expect(bound.MAIL.sent).toEqual([]);
  };

  it("issues nothing and sends nothing without a token, and does not ask Siteverify", async () => {
    await nothingIssued(await askFor());
    await nothingIssued(await askFor({ "cf-turnstile-response": "" }));
    await nothingIssued(await askFor({ "cf-turnstile-response": "x".repeat(2049) }));
    expect(siteverify.calls).toEqual([]);
  });

  it.each([
    ["a failed verification", () => Response.json({ success: false, "error-codes": ["invalid-input-response"] })],
    ["another action", () => Response.json({ success: true, action: "waitlist", hostname: DOMAIN })],
    ["another hostname", () => Response.json({ success: true, action: "login", hostname: "other.example" })],
    ["a Siteverify error status", () => new Response("down", { status: 500 })],
    ["an answer that is not JSON", () => new Response("not json")],
  ])("issues nothing and sends nothing on %s", async (_, answer) => {
    siteverify.answer = answer;

    await nothingIssued(await askFor({ "cf-turnstile-response": "token-2" }));
    expect(siteverify.calls).toHaveLength(1);
  });

  it("issues nothing and sends nothing when Siteverify cannot be reached", async () => {
    siteverify.answer = () => {
      throw new Error("network down");
    };

    await nothingIssued(await askFor({ "cf-turnstile-response": "token-3" }));
  });
});
