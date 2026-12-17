import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import TOUR from "../src/tour.build.json" with { type: "json" };
import worker from "../src/hosted.js";
import { TOUR_PAGE, TOUR_SETTINGS_PAGE, handleTour, tourPolicy } from "../src/hosted_tour.js";
import { mailView } from "../src/hosted_inbox.js";
import { votePolicy } from "../src/hosted_pages.js";
import { SESSION_COOKIE } from "../src/hosted_session.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter, withoutFeedback } from "./html_rewriter.js";
import { namespace, registryNamespace, tenantDb } from "./sql_storage.js";

// The tour's demo pages on the hosted Worker (ADR-0093): the demo issue and the demo settings page
// the build drew, served to a live session in its tenant's catalog, with no token that would let
// them write, under a policy that lets them fetch the catalog files alone, and reading nothing of
// the tenant's but its output language and, for the settings page, its newsletter address
// (ADR-0100); the settings page with the invented Gmail mail as this Worker's own mailView reads it
// (ADR-0098), naming the reader's own address when they have one.

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const AT = new Date("2026-12-13T06:00:00Z");
const OUTPUT_LANGUAGE = "digest.output_language";
const INTERFACE_LANGUAGE = "interface.language";
// The inbound domain the operator routes to the Worker, and a tenant's address on it.
const INBOUND = "in.cyris.example";
const HELD = "k".repeat(26);
const OWN = `${HELD}@${INBOUND}`;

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

  it("is worded in the tenant's interface language, whatever its output language, and in the output language while that is empty", async () => {
    const { session, db } = await newReader();
    await db.saveSettings([[OUTPUT_LANGUAGE, "en"], [INTERFACE_LANGUAGE, "zh-Hant"]]);

    expect(withoutFeedback(await (await call(TOUR_PAGE, { session })).text())).toBe(TOUR.pages["zh-Hant"].html);
    expect(withoutFeedback(await (await call(TOUR_SETTINGS_PAGE, { session })).text())).toContain('<html lang="zh-Hant">');

    await db.saveSettings([[OUTPUT_LANGUAGE, "zh-Hant"], [INTERFACE_LANGUAGE, ""]]);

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

// What the demo settings page's <script type="application/json" id=…> holds.
const island = (html, id) => {
  const found = new RegExp(`<script type="application/json" id="${id}">(.*?)</script>`).exec(html);
  return found && JSON.parse(found[1]);
};

describe("GET /tour/settings", () => {
  it("sends a request with no session to sign in, and back to the page after", async () => {
    const response = await call(`${TOUR_SETTINGS_PAGE}?step=nl-address&from=wait`);

    expect(response.status).toBe(302);
    expect(response.headers.get("Location")).toBe(`/login?next=${encodeURIComponent(TOUR_SETTINGS_PAGE)}`);
  });

  it("is the demo settings page the build drew, in the tenant's catalog, with the Gmail mail before its head ends, for a tenant with no address", async () => {
    const { session, db } = await newReader();
    await db.saveSettings([[OUTPUT_LANGUAGE, "zh-Hant"]]);

    const response = await call(`${TOUR_SETTINGS_PAGE}?step=nl-address&from=wait`, { session });
    const html = withoutFeedback(await response.text());

    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    const mail = /<script type="application\/json" id="tour-mail">.*?<\/script>\n/.exec(html)[0];
    expect(html.replace(mail, "")).toBe(TOUR.settings_pages["zh-Hant"].html);
    expect(html.indexOf(mail)).toBe(html.indexOf("</head>") - mail.length);
  });

  it("shows a tenant with no address the build's demo address, as their own Inbox shows none", async () => {
    const { session, tenant } = await newReader();
    // An address, but no inbound domain to write it on: the Inbox says it is not ready.
    await tenantRegistry(env).rotateInboundAddress(tenant, { address: HELD });

    const html = await (await call(TOUR_SETTINGS_PAGE, { session })).text();

    expect(island(html, "tour-address")).toBeNull();
    expect(island(html, "tour-data").inbox_address).toBe(TOUR.inbox_placeholder);
    expect(island(html, "tour-mail").text).toContain(TOUR.inbox_placeholder);
    expect(html).not.toContain(HELD);
  });

  it("puts in a tenant's own address, as their Inbox shows it, and the Gmail mail names it in place of the demo's", async () => {
    const { session, tenant, db } = await newReader();
    await db.saveSettings([[OUTPUT_LANGUAGE, "zh-Hant"]]);
    await tenantRegistry(env).rotateInboundAddress(tenant, { address: HELD });
    env.CYRIS_HOSTED_INBOUND_DOMAIN = INBOUND.toUpperCase();

    const html = withoutFeedback(await (await call(`${TOUR_SETTINGS_PAGE}?step=nl-address&from=wait`, { session })).text());
    const inbox = await (await call("/api/inbox", { session })).json();
    const mail = island(html, "tour-mail");

    expect(inbox.address).toBe(OWN);
    expect(island(html, "tour-address")).toBe(OWN);
    expect(mail).toEqual(mailView({ ...TOUR.gmail_mail, text: TOUR.gmail_mail.text.replaceAll(TOUR.inbox_placeholder, () => OWN) }));
    expect(mail.text).toContain(`forward their mail automatically to ${OWN}.`);
    expect(mail.text).not.toContain(TOUR.inbox_placeholder);
    // The Gmail account, the sender and the link stay as ADR-0098 set them.
    expect(mail.subject).toBe(TOUR.gmail_mail.subject);
    expect(mail.sender).toBe(TOUR.gmail_mail.sender);
    expect(mail.confirm).toEqual(mailView(TOUR.gmail_mail).confirm);
    // Nothing else of the page moves: the build's page, the mail and the address before its head ends.
    const added = `${/<script type="application\/json" id="tour-mail">.*?<\/script>\n/.exec(html)[0]}${/<script type="application\/json" id="tour-address">.*?<\/script>\n/.exec(html)[0]}`;
    expect(html.replace(added, "")).toBe(TOUR.settings_pages["zh-Hant"].html);
    expect(html.indexOf(added)).toBe(html.indexOf("</head>") - added.length);
  });

  it("carries the Gmail verification mail as this Worker's mailView reads it, its confirmation link found", async () => {
    const { session } = await newReader();

    const html = await (await call(TOUR_SETTINGS_PAGE, { session })).text();
    const mail = island(html, "tour-mail");

    expect(mail).toEqual(mailView(TOUR.gmail_mail));
    expect(mail.confirm).not.toBeNull();
    expect(mail.confirm.url).toMatch(/^https:\/\/mail\.google\.com\/mail\/vf-/);
    // No code: the Inbox puts the confirmation link first only for a mail with none.
    expect(mail.codes).toEqual([]);
    expect(mail.sender).toBe("forwarding-noreply@google.com");
  });

  it("carries no vote token and no form token, so nothing on it can write", async () => {
    const { session } = await newReader();

    const html = await (await call(TOUR_SETTINGS_PAGE, { session })).text();
    const head = html.slice(0, html.indexOf("</head>"));

    expect(head).toContain('<meta name="i18n-catalog"');
    expect(html).not.toMatch(/<meta name="cyris-(vote|form)-token" content=/);
  });

  it("may fetch the catalog files alone, and run only its own files and the hashed blocks the build drew", async () => {
    const { session } = await newReader();

    const response = await call(TOUR_SETTINGS_PAGE, { session });
    const policy = directives(response.headers.get("Content-Security-Policy"));

    expect(policy["connect-src"]).toBe(`${ORIGIN}/static/i18n/`);
    expect(policy["script-src"]).toBe([`${ORIGIN}/static/`, ...TOUR.settings_pages.en.script_hashes.map((hash) => `'${hash}'`)].join(" "));
    expect(response.headers.get("Content-Security-Policy")).toBe(tourPolicy(ORIGIN, TOUR.settings_pages.en));
  });
});

describe("handleTour", () => {
  // A tenant's object that answers the output language and fails on any other read; and its
  // inbox's address, counted as it is asked.
  const ownInbox = (held) => {
    const asked = [];
    return { asked, inbox: { address: async () => { asked.push("address"); return held && { address: held }; }, domain: INBOUND } };
  };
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

  it("reads nothing of the tenant's but its interface and output languages", async () => {
    const { db, asked } = onlyLanguage("zh-Hant");

    const { asked: addressAsked, inbox } = ownInbox(HELD);

    const response = await handleTour(new Request(`${ORIGIN}${TOUR_PAGE}`), { db, inbox });

    expect(await response.text()).toBe(TOUR.pages["zh-Hant"].html);
    expect(asked).toEqual([[INTERFACE_LANGUAGE, OUTPUT_LANGUAGE]]);
    // The demo issue shows no address: it does not ask for one.
    expect(addressAsked).toEqual([]);
  });

  it("reads nothing more of the tenant's for the demo settings page but its newsletter address", async () => {
    const { db, asked } = onlyLanguage("en");
    const { asked: addressAsked, inbox } = ownInbox(HELD);

    const html = await (await handleTour(new Request(`${ORIGIN}${TOUR_SETTINGS_PAGE}`), { db, inbox })).text();

    expect(asked).toEqual([[INTERFACE_LANGUAGE, OUTPUT_LANGUAGE]]);
    expect(addressAsked).toEqual(["address"]);
    expect(island(html, "tour-address")).toBe(OWN);
    // The build's data stays the build's: the address is the Worker's, beside it.
    expect(island(html, "tour-data").inbox_address).toBe(TOUR.inbox_placeholder);
    expect(island(html, "tour-data").answers["/api/settings"].values[OUTPUT_LANGUAGE]).toBe("en");
  });

  it("shows a tenant with no address the build's Inbox, the demo's address and the build's mail", async () => {
    const { db } = onlyLanguage("en");

    const html = await (await handleTour(new Request(`${ORIGIN}${TOUR_SETTINGS_PAGE}`), { db, inbox: ownInbox(null).inbox })).text();

    expect(island(html, "tour-address")).toBeNull();
    expect(island(html, "tour-data").inbox_address).toMatch(/\.invalid$/);
    expect(island(html, "tour-mail")).toEqual(mailView(TOUR.gmail_mail));
  });

  it("shows the build's Inbox when the registry cannot answer the address, rather than failing the page", async () => {
    const { db } = onlyLanguage("en");
    const inbox = { address: async () => { throw new Error("registry unavailable"); }, domain: INBOUND };

    const response = await handleTour(new Request(`${ORIGIN}${TOUR_SETTINGS_PAGE}`), { db, inbox });
    const html = await response.text();

    expect(response.status).toBe(200);
    expect(island(html, "tour-address")).toBeNull();
    expect(island(html, "tour-mail")).toEqual(mailView(TOUR.gmail_mail));
  });

  it("writes an address that would close its element as text that cannot", async () => {
    const { db } = onlyLanguage("en");
    const inbox = { address: async () => ({ address: "x</script><b>" }), domain: INBOUND };

    const html = await (await handleTour(new Request(`${ORIGIN}${TOUR_SETTINGS_PAGE}`), { db, inbox })).text();

    expect(html).not.toContain("x</script><b>");
    expect(island(html, "tour-address")).toBe(`x</script><b>@${INBOUND}`);
  });

  it("writes the address into the mail as it is, with no replacement pattern expanded", async () => {
    const { db } = onlyLanguage("en");
    const inbox = { address: async () => ({ address: "x$&$'y" }), domain: INBOUND };

    const html = await (await handleTour(new Request(`${ORIGIN}${TOUR_SETTINGS_PAGE}`), { db, inbox })).text();

    expect(island(html, "tour-mail").text).toContain(`forward their mail automatically to x$&$'y@${INBOUND}.`);
    expect(island(html, "tour-mail").text).not.toContain(TOUR.inbox_placeholder);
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
    expect((await handleTour(new Request(`${ORIGIN}${TOUR_SETTINGS_PAGE}`, { method: "POST" }), { db })).status).toBe(405);
  });
});

describe("an issue a run wrote", () => {
  it("is served under a policy that runs no /static/ script, so no tour could run on it", () => {
    const policy = directives(votePolicy(ORIGIN));

    expect(policy["script-src"]).toBe("'unsafe-inline'");
    expect(policy.sandbox).toContain("allow-scripts");
  });
});
