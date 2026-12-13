import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import TOUR from "../src/tour.build.json" with { type: "json" };
import worker from "../src/hosted.js";
import { TOUR_PAGE, handleTour, tourPolicy } from "../src/hosted_tour.js";
import { votePolicy } from "../src/hosted_pages.js";
import { SESSION_COOKIE } from "../src/hosted_session.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter, withoutFeedback } from "./html_rewriter.js";
import { namespace, registryNamespace, tenantDb } from "./sql_storage.js";

// The tour's demo issue on the hosted Worker (ADR-0093): the page the build drew, served to a live
// session in its tenant's catalog, with no token that would let it write, under a policy that lets
// it fetch the catalog files alone, and reading nothing of the tenant's but its output language.

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const AT = new Date("2026-12-13T06:00:00Z");
const OUTPUT_LANGUAGE = "digest.output_language";

let bound;
let ctx;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  bound = { TENANT_DB: namespace(() => tenantDb(bound).db), MAIL };
  bound.REGISTRY = registryNamespace(bound);
  Object.assign(env, bound, {
    CYRIS_ACCESS_TEAM_DOMAIN: `${crypto.randomUUID()}.team.example`,
    CYRIS_ACCESS_AUD: "AUD-TOUR",
    CYRIS_HOSTED_OPERATORS: "operator-token.access",
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  vi.spyOn(console, "log").mockImplementation(() => {});
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

async function call(path, { method = "GET", session, headers = {} } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  if (method !== "GET" && !sent.has("Origin")) sent.set("Origin", ORIGIN);
  const response = await worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers: sent }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

// An invited address asks for a link and opens it, as a new reader does: its tenant is made then.
async function newReader(email = "dee@example.com") {
  await tenantRegistry(env).inviteAddress(email);
  const form = { Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" };
  const post = (path, body) =>
    worker.fetch(new Request(`${ORIGIN}${path}`, { method: "POST", headers: form, body: new URLSearchParams(body).toString() }), env, ctx);
  await post("/login", { email });
  await Promise.all(ctx.pending.splice(0));
  const token = /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text)[1];
  const confirmed = await post("/login/confirm", { token });
  await Promise.all(ctx.pending.splice(0));
  const session = new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(confirmed.headers.get("Set-Cookie"))[1];
  const [{ tenant_id: tenant }] = bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec("SELECT tenant_id FROM members WHERE email = ?", email).toArray();
  return { session, tenant, db: bound.TENANT_DB.getByName(tenant) };
}

const directives = (policy) => Object.fromEntries(policy.split("; ").map((part) => [part.split(" ")[0], part.split(" ").slice(1).join(" ")]));

describe("GET /tour", () => {
  it("sends a request with no session to sign in, and back to the tour after", async () => {
    const response = await call(`${TOUR_PAGE}?step=welcome&from=wait`);

    expect(response.status).toBe(302);
    expect(response.headers.get("Location")).toBe(`/login?next=${encodeURIComponent(TOUR_PAGE)}`);
  });

  it("is the demo issue the build drew, in English for a tenant with no output language yet", async () => {
    const { session } = await newReader();

    const response = await call(`${TOUR_PAGE}?step=welcome&from=wait`, { session });

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBe("text/html; charset=utf-8");
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(withoutFeedback(await response.text())).toBe(TOUR.pages.en.html);
  });

  it("is worded in the catalog the tenant's output language reaches", async () => {
    const { session, db } = await newReader();
    await db.saveSettings([[OUTPUT_LANGUAGE, "zh-Hant"]]);

    expect(withoutFeedback(await (await call(TOUR_PAGE, { session })).text())).toBe(TOUR.pages["zh-Hant"].html);
  });

  it("carries the feedback link, as every page a signed-in reader gets", async () => {
    const { session } = await newReader();

    expect(await (await call(TOUR_PAGE, { session })).text()).toContain('class="label feedback-link"');
  });

  it("carries no vote token and no form token, so nothing on it can write", async () => {
    const { session } = await newReader();

    const html = await (await call(TOUR_PAGE, { session })).text();
    // The tokens' <meta>s go in the head, as on every page the Worker serves a session.
    const head = html.slice(0, html.indexOf("</head>"));

    expect(head).toContain('<meta name="i18n-catalog"');
    expect(head).not.toContain("cyris-vote-token");
    expect(head).not.toContain("cyris-form-token");
  });

  it("may fetch the catalog files alone, and run only its own files and the hashed blocks the build drew", async () => {
    const { session } = await newReader();

    const response = await call(TOUR_PAGE, { session });
    const policy = directives(response.headers.get("Content-Security-Policy"));

    expect(policy["connect-src"]).toBe(`${ORIGIN}/static/i18n/`);
    expect(policy["default-src"]).toBe("'none'");
    expect(policy["form-action"]).toBe("'none'");
    expect(policy["script-src"]).toBe([`${ORIGIN}/static/`, ...TOUR.pages.en.script_hashes.map((hash) => `'${hash}'`)].join(" "));
    expect(policy["style-src"]).toBe([`${ORIGIN}/static/`, ...TOUR.pages.en.style_hashes.map((hash) => `'${hash}'`)].join(" "));
    expect(response.headers.get("Content-Security-Policy")).toBe(tourPolicy(ORIGIN, TOUR.pages.en));
  });

  it("serves its own /static/ files from the tour's build", async () => {
    const { session } = await newReader();

    for (const [path, file] of Object.entries(TOUR.files)) {
      const response = await call(path, { session });
      expect(response.status, path).toBe(200);
      expect(response.headers.get("Content-Type"), path).toBe(file.type);
      expect(await response.text(), path).toBe(file.body);
    }
  });

  it("shows a tenant whose deletion is pending the page that cancels it, never the tour", async () => {
    const { session, tenant } = await newReader();
    bound.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql.exec(
      "UPDATE tenants SET status = 'pending_deletion', status_before_deletion = 'active', deletion_due_at = '2026-12-16T06:00:00+00:00' WHERE id = ?",
      tenant,
    );

    const html = await (await call(TOUR_PAGE, { session })).text();

    expect(html).not.toContain("tour_digest.js");
  });
});

describe("handleTour", () => {
  // A tenant's object that answers the output language and fails on any other read.
  const onlyLanguage = (value) => {
    const asked = [];
    const db = new Proxy(
      {
        async settings(keys) {
          asked.push(keys);
          return value === undefined ? {} : { [OUTPUT_LANGUAGE]: value };
        },
      },
      {
        get(target, name) {
          if (name === "then") return undefined;
          if (!Object.hasOwn(target, name)) throw new Error(`the tour read ${String(name)} of the tenant`);
          return target[name];
        },
      },
    );
    return { db, asked };
  };

  it("reads nothing of the tenant's but its output language", async () => {
    const { db, asked } = onlyLanguage("zh-Hant");

    const response = await handleTour(new Request(`${ORIGIN}${TOUR_PAGE}`), { db });

    expect(await response.text()).toBe(TOUR.pages["zh-Hant"].html);
    expect(asked).toEqual([[OUTPUT_LANGUAGE]]);
  });

  it("refuses a tenant whose deletion is pending, in its catalog", async () => {
    const { db } = onlyLanguage("en");

    const response = await handleTour(new Request(`${ORIGIN}${TOUR_PAGE}`), { db, pending: true });

    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({ ok: false, reason: "deletion_pending" });
  });

  it("takes GET alone", async () => {
    const { db } = onlyLanguage("en");

    expect((await handleTour(new Request(`${ORIGIN}${TOUR_PAGE}`, { method: "POST" }), { db })).status).toBe(405);
  });
});

describe("an issue a run wrote", () => {
  it("is served under a policy that runs no /static/ script, so no tour could run on it", () => {
    const policy = directives(votePolicy(ORIGIN));

    expect(policy["script-src"]).toBe("'unsafe-inline'");
    expect(policy.sandbox).toContain("allow-scripts");
  });
});
