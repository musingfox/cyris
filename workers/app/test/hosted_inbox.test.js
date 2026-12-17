// A hosted reader's inbox on their settings page: the tenant's newsletter address and the mail its
// queue holds that no run has read yet, shown only to that tenant's session, as text and the links
// and codes it carries, never as the mail's own markup.
// docs/decisions/0062-a-hosted-reader-sees-their-newsletter-address-and-the-mail-waiting-there.md.
import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { env } from "cloudflare:workers";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import worker from "../src/hosted.js";
import { seedTenant } from "../src/hosted_seed.js";
import { CODES_SHOWN, INBOX_SHOWN, LINKS_SHOWN, MAIL_READ, TEXT_SHOWN, UNREAD_FORWARD, mailView, noticeOf } from "../src/hosted_inbox.js";
import { MAX_RECORD_BYTES } from "../src/hosted_inbound.js";
import { SESSION_COOKIE } from "../src/hosted_session.js";
import { tenantRegistry } from "../src/tenant_registry.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

const DOMAIN = "app.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const INBOUND = "in.cyris.example";
const ALPHA = "a".repeat(26);
const BRAVO = "b".repeat(26);

let bound;
let ctx;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-02T06:00:00Z"));
  const MAIL = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace(), MAIL };
  Object.assign(env, bound, {
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: "ops.cyris.example",
    CYRIS_HOSTED_MAIL_FROM: "cyris@mail.example",
    CYRIS_HOSTED_INBOUND_DOMAIN: INBOUND,
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  const registry = tenantRegistry(env);
  for (const [tenant, address, reader] of [
    ["alpha", ALPHA, "ana@example.com"],
    ["bravo", BRAVO, "ben@example.com"],
  ]) {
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
    await registry.rotateInboundAddress(tenant, { address });
    await registry.invite(tenant, reader);
  }
});

afterEach(() => {
  vi.useRealTimers();
  for (const key of Object.keys(env)) delete env[key];
});

async function call(path, { method = "GET", session, headers = {}, raw } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  const response = await worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers: sent, body: raw }), env, ctx);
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

// One message as Email Routing hands it to email(), to `to`, with `parts` its MIME body.
function message(to, { from = "letter@news.example", subject = "Confirm your subscription", date = "Tue, 01 Dec 2026 06:00:00 +0000", type = "text/plain", body = "" } = {}) {
  const raw = [`From: The Letter <${from}>`, `To: ${to}`, `Subject: ${subject}`, `Date: ${date}`, `Content-Type: ${type}; charset=utf-8`, "", body, ""].join("\r\n");
  return { from, to, raw, rawSize: raw.length, headers: new Headers(), setReject() {}, async forward() {}, async reply() {} };
}

const deliver = (to, options) => worker.email(message(to, options));
const inbox = async (session) => {
  const response = await call("/api/inbox", { session });
  expect(response.status).toBe(200);
  return response.json();
};

describe("GET /api/inbox", () => {
  it("shows a reader their own address and their own waiting mail, and never another tenant's", async () => {
    await deliver(`${ALPHA}@${INBOUND}`, { body: "Click to confirm: https://news.example/confirm?t=alpha1" });
    await deliver(`${BRAVO}@${INBOUND}`, { subject: "Bravo only", body: "https://news.example/confirm?t=bravo1" });
    const [ana, ben] = [await signIn("ana@example.com"), await signIn("ben@example.com")];

    const alpha = await inbox(ana);
    expect(alpha.address).toBe(`${ALPHA}@${INBOUND}`);
    expect(alpha.messages).toEqual([
      {
        sender: "letter@news.example",
        subject: "Confirm your subscription",
        received_at: "2026-12-02T06:00:00.000Z",
        text: "Click to confirm: https://news.example/confirm?t=alpha1",
        cut: false,
        links: [{ url: "https://news.example/confirm?t=alpha1", text: "" }],
        codes: [],
        confirm: null,
        notice: null,
      },
    ]);
    const bravo = await inbox(ben);
    expect(bravo.address).toBe(`${BRAVO}@${INBOUND}`);
    expect(bravo.messages.map((mail) => mail.subject)).toEqual(["Bravo only"]);
    expect(JSON.stringify(bravo)).not.toContain("alpha1");
  });

  it("signs a request with no session in first, and answers no address or mail", async () => {
    await deliver(`${ALPHA}@${INBOUND}`, { body: "https://news.example/confirm?t=alpha1" });

    const response = await call("/api/inbox");
    expect(response.status).toBe(302);
    expect(response.headers.get("Location")).toBe("/login");
    expect(await response.text()).toBe("");
  });

  it("names no address while the tenant has none, or the Worker knows no inbound domain", async () => {
    const ana = await signIn("ana@example.com");
    await tenantRegistry(env).revokeInboundAddress("alpha");
    expect((await inbox(ana)).address).toBeNull();

    await tenantRegistry(env).rotateInboundAddress("alpha", { address: ALPHA });
    delete env.CYRIS_HOSTED_INBOUND_DOMAIN;
    expect((await inbox(ana)).address).toBeNull();
    env.CYRIS_HOSTED_INBOUND_DOMAIN = "not a domain";
    expect((await inbox(ana)).address).toBeNull();
  });

  it("lists the newest first, at most a page of them, and drops what a run has read", async () => {
    for (let n = 0; n < INBOX_SHOWN + 2; n += 1) {
      vi.setSystemTime(new Date(Date.UTC(2026, 11, 2, 6, n)));
      await deliver(`${ALPHA}@${INBOUND}`, { subject: `Issue ${n}`, body: "text" });
    }
    const ana = await signIn("ana@example.com");

    const listed = (await inbox(ana)).messages.map((mail) => mail.subject);
    expect(listed).toHaveLength(INBOX_SHOWN);
    expect(listed[0]).toBe(`Issue ${INBOX_SHOWN + 1}`);
    // A run's ack deletes the rows it read (TenantNewsletterSource).
    await bound.TENANT_DB.getByName("alpha").query("DELETE FROM newsletters WHERE subject = ?", [`Issue ${INBOX_SHOWN + 1}`]);
    expect((await inbox(ana)).messages[0].subject).toBe(`Issue ${INBOX_SHOWN}`);
  });

  it("is refused while the tenant's deletion is pending, as every settings route is", async () => {
    const ana = await signIn("ana@example.com");
    tenantRegistry(env).ctx.storage.sql.exec("UPDATE tenants SET status = 'pending_deletion' WHERE id = 'alpha'");

    const refused = await call("/api/inbox", { session: ana });
    expect(refused.status).toBe(409);
    expect((await refused.json()).reason).toBe("deletion_pending");
  });

  it("takes GET alone", async () => {
    const ana = await signIn("ana@example.com");
    expect((await call("/api/inbox", { method: "POST", session: ana, headers: { Origin: ORIGIN } })).status).toBe(405);
  });

  it("puts one notice beside a forward a run held for want of its sender, and none beside other mail", async () => {
    const to = `${ALPHA}@${INBOUND}`;
    const forward = { from: "ana@example.com", type: "multipart/mixed; boundary=B" };
    const pdf = ["--B", "Content-Type: application/pdf", "Content-Disposition: attachment; filename=issue.pdf", "", "x", "--B--"];
    await deliver(to, { ...forward, subject: "Fwd: as a PDF", body: ["--B", "Content-Type: text/plain", "", "See attached.", ...pdf].join("\r\n") });
    await deliver(to, { ...forward, subject: "Fwd: unread", body: ["--B", "Content-Type: text/plain", "", "De : someone", "--B--"].join("\r\n") });
    await deliver(to, { subject: "Held for a cap" });
    await deliver(to, { subject: "Held unmatched", from: "forwarding-noreply@google.com" });
    await deliver(to, { subject: "Not held" });
    // What the run writes as it holds each (TenantNewsletterSource._hold).
    const db = bound.TENANT_DB.getByName("alpha");
    for (const [subject, reason] of [
      ["Fwd: as a PDF", UNREAD_FORWARD],
      ["Fwd: unread", UNREAD_FORWARD],
      ["Held for a cap", "source_not_made"],
      ["Held unmatched", "unmatched"],
    ]) {
      await db.query("UPDATE newsletters SET held_at = ?, held_reason = ? WHERE subject = ?", ["2026-12-02T08:00:00+00:00", reason, subject]);
    }

    const notices = Object.fromEntries((await inbox(await signIn("ana@example.com"))).messages.map((mail) => [mail.subject, mail.notice]));
    expect(notices).toEqual({
      "Fwd: as a PDF": "attachment",
      "Fwd: unread": "sender",
      "Held for a cap": null,
      "Held unmatched": null,
      "Not held": null,
    });
  });
});

describe("the notice beside a waiting mail", () => {
  it("is for a forward held as unread alone: attachment when it listed one, else sender", () => {
    expect(noticeOf({ held_reason: UNREAD_FORWARD, skipped_attachments: '["application/pdf"]' })).toBe("attachment");
    expect(noticeOf({ held_reason: UNREAD_FORWARD, skipped_attachments: null })).toBe("sender");
    expect(noticeOf({ held_reason: UNREAD_FORWARD, skipped_attachments: "[]" })).toBe("sender");
    expect(noticeOf({ held_reason: "unmatched", skipped_attachments: '["application/pdf"]' })).toBeNull();
    expect(noticeOf({ held_reason: "source_not_made", skipped_attachments: null })).toBeNull();
    expect(noticeOf({ held_reason: null, skipped_attachments: '["application/pdf"]' })).toBeNull();
    expect(noticeOf({})).toBeNull();
  });

  it("reads a list it cannot parse as none", () => {
    expect(noticeOf({ held_reason: UNREAD_FORWARD, skipped_attachments: "not json" })).toBe("sender");
    expect(noticeOf({ held_reason: UNREAD_FORWARD, skipped_attachments: '{"a":1}' })).toBe("sender");
  });

  it("is in a mail's view, and none of the list's types are", () => {
    const view = mailView({ sender: "ana@example.com", subject: "Fwd", text: "", html: "", received_at: "2026-12-02T06:00:00.000Z", held_reason: UNREAD_FORWARD, skipped_attachments: '["application/pdf"]' });

    expect(view.notice).toBe("attachment");
    expect(JSON.stringify(view)).not.toContain("application/pdf");
  });
});

describe("a waiting mail as the inbox shows it", () => {
  const row = (fields) => ({ sender: "letter@news.example", subject: "", text: "", html: "", received_at: "2026-12-02T06:00:00.000Z", ...fields });

  it("is the mail's text and its links, with none of its markup, scripts or styles", () => {
    const html = [
      "<html><head><title>Ignored</title><style>p{color:red}</style></head><body>",
      '<script>alert("x")</script><p>Hello&nbsp;<b>Ana</b> &amp; friends,</p>',
      '<p><a href="https://news.example/confirm?a=1&amp;b=2" onclick="steal()">Confirm <img src="https://t.example/p.gif">subscription</a></p>',
      '<a href="javascript:alert(1)">Evil</a><a href="mailto:x@news.example">Mail us</a>',
      '<a href=\'http://news.example/unsubscribe\'>Unsubscribe</a><!-- a comment -->',
      "</body></html>",
    ].join("");

    const view = mailView(row({ html }));

    expect(view.text).toBe("Hello Ana & friends,\nConfirm subscription\nEvil Mail us Unsubscribe");
    expect(view.text).not.toMatch(/[<>]|alert|color:red|Ignored|comment/);
    expect(view.links).toEqual([
      { url: "https://news.example/confirm?a=1&b=2", text: "Confirm subscription" },
      { url: "http://news.example/unsubscribe", text: "Unsubscribe" },
    ]);
  });

  it("prefers the mail's own text part, and adds the links its HTML part names", () => {
    const view = mailView(row({ text: "Plain words. https://news.example/a.", html: '<a href="https://news.example/b">B</a><a href="https://news.example/a">A</a>' }));

    expect(view.text).toBe("Plain words. https://news.example/a.");
    expect(view.links).toEqual([
      { url: "https://news.example/b", text: "B" },
      { url: "https://news.example/a", text: "A" },
    ]);
  });

  it("finds a confirmation code in the subject or the text, and no year, date or link's digits", () => {
    const view = mailView(
      row({
        subject: "(#123456789) Gmail Forwarding Confirmation - Receive Mail from ana@example.com",
        text: "Confirmation code: 123456789\nOr enter 4821 07; order 2026-12-02. https://mail.example/vf-1234567890\nCode 556677.",
      }),
    );

    expect(view.codes).toEqual(["123456789", "556677"]);
  });

  it("leaves a sentence's full-width stop out of a link written in the text", () => {
    const view = mailView(
      row({
        text: [
          "請開啟 https://mail.example/vf-184973?answer=184973。",
          "或 https://mail.example/b，再回來；https://mail.example/c！https://mail.example/d？",
          "https://mail.example/g、 ASCII too: https://mail.example/i.",
        ].join("\n"),
      }),
    );

    expect(view.links.map((link) => link.url)).toEqual(
      ["vf-184973?answer=184973", "b", "c", "d", "g", "i"].map((path) => `https://mail.example/${path}`),
    );
  });

  it("ends a link at a full-width bracket as at an ASCII one, and keeps a CJK path and a colon", () => {
    const view = mailView(
      row({
        text: [
          "（https://mail.example/e）「https://mail.example/f」 (https://mail.example/h) https://mail.example/j（k）",
          "維基 https://zh.example/wiki/臺灣歷史。 與 https://zh.example/wiki/臺灣（消歧義） 還有 https://mail.example/m：說明",
          "網址 https://mail.example/n：",
        ].join("\n"),
      }),
    );

    expect(view.links.map((link) => link.url)).toEqual([
      "https://mail.example/e",
      "https://mail.example/f",
      "https://mail.example/h",
      "https://mail.example/j",
      new URL("https://zh.example/wiki/臺灣歷史").href,
      new URL("https://zh.example/wiki/臺灣").href,
      new URL("https://mail.example/m：說明").href,
      "https://mail.example/n",
    ]);
  });

  it("reads no code from the digits left against a link a stop or bracket cut short", () => {
    const view = mailView(
      row({
        text: "https://zh.example/wiki/臺灣（2024123456） https://zh.example/a。987654321 and a code 556677.",
      }),
    );

    expect(view.codes).toEqual(["556677"]);
  });
});

describe("the confirmation link a mail is given", () => {
  const row = (fields) => ({ sender: "forwarding-noreply@google.com", subject: "", text: "", html: "", received_at: "2026-12-02T06:00:00.000Z", ...fields });
  const VF = "https://mail-settings.google.com/mail/vf-%5BANGjdJ%5D-abc";

  it("is Gmail's forwarding verification link: its sender, a google.com host and the vf- path", () => {
    const view = mailView(row({ text: `Open ${VF}。\nSee https://support.google.com/mail/answer/10957 to verify.` }));

    expect(view.codes).toEqual([]);
    expect(view.confirm).toEqual({ url: VF, text: "" });
    expect(view.links).toHaveLength(2);
  });

  it("skips an earlier google.com help link that mentions verify, and takes the vf- link", () => {
    const html = `<a href="https://support.google.com/mail/answer/verify">Verify forwarding</a><a href="${VF}">Confirm</a>`;

    expect(mailView(row({ html })).confirm).toEqual({ url: VF, text: "Confirm" });
  });

  it("takes the sender in any case, and a subdomain of google.com alone", () => {
    expect(mailView(row({ sender: " Forwarding-NoReply@Google.com ", text: VF })).confirm?.url).toBe(VF);
    expect(mailView(row({ text: "https://notgoogle.com/mail/vf-1 https://google.com.evil.example/mail/vf-2" })).confirm).toBeNull();
    expect(mailView(row({ text: "https://google.com/mail/vf-1" })).confirm?.url).toBe("https://google.com/mail/vf-1");
  });

  it("is none for Gmail's sender with a link off google.com, or one that is not https or not vf-", () => {
    const text = "https://evil.example/mail/vf-1 http://mail-settings.google.com/mail/vf-2 https://mail-settings.google.com/mail/help";

    expect(mailView(row({ text })).confirm).toBeNull();
  });

  it("is none for a stranger's mail, whatever its link says: a Verify link, a vf- link on google.com", () => {
    const html = `<a href="https://evil.example">Verify your account</a><a href="${VF}">Confirm</a>`;

    expect(mailView(row({ sender: "attacker@evil.example", html })).confirm).toBeNull();
    expect(mailView(row({ sender: "attacker@evil.example", subject: "Gmail forwarding", text: VF })).confirm).toBeNull();
  });

  it("is none for a forwarded newsletter with an unsubscribe or confirm link", () => {
    const text = "Read on. https://news.example/unsubscribe/confirm?t=1 https://news.example/verify https://news.example/mail/vf-1";

    expect(mailView(row({ sender: "letter@news.example", text })).confirm).toBeNull();
  });
});

describe("a waiting mail as the inbox shows it, continued", () => {
  const row = (fields) => ({ sender: "letter@news.example", subject: "", text: "", html: "", received_at: "2026-12-02T06:00:00.000Z", ...fields });

  it("is cut past its length, and holds at most so many links and codes", () => {
    const links = Array.from({ length: LINKS_SHOWN + 3 }, (_, n) => `https://news.example/${n}`);
    const codes = Array.from({ length: CODES_SHOWN + 3 }, (_, n) => String(100000 + n));
    const view = mailView(row({ text: `${"x".repeat(TEXT_SHOWN)} ${links.join(" ")} ${codes.join(" ")}` }));

    expect(view.text).toHaveLength(TEXT_SHOWN);
    expect(view.cut).toBe(true);
    expect(view.links).toHaveLength(LINKS_SHOWN);
    expect(view.links[0].url).toBe("https://news.example/0");
    expect(view.codes).toHaveLength(CODES_SHOWN);
  });
});

describe("a hostile mail as the inbox reads it", () => {
  const row = (fields) => ({ sender: "letter@news.example", subject: "", text: "", html: "", received_at: "2026-12-02T06:00:00.000Z", ...fields });
  // As much of a part as a stored record can hold.
  const fill = (unit) => unit.repeat(Math.ceil(MAX_RECORD_BYTES / unit.length));
  const timed = (fields) => {
    const started = performance.now();
    const view = mailView(row(fields));
    return { view, ms: performance.now() - started };
  };

  it.each([
    ["an unclosed anchor", { html: fill("<a href=x>") }],
    ["an anchor whose quote never closes", { html: fill('<a href="') }],
    ["an unclosed script", { html: `<script>${fill("x")}` }],
    ["an unclosed comment", { html: `<!--${fill("x")}` }],
    ["unclosed tags", { html: fill("<p") }],
    ["an entity that never ends", { html: fill("&") + fill("a") }],
    ["a link that ends in a run of stops", { text: `https://news.example/${fill(".")}x` }],
    ["a text of stops and spaces", { text: fill(". ") }],
  ])("is read in well under a second from %s of a whole record", (_kind, fields) => {
    expect(timed(fields).ms).toBeLessThan(500);
  });

  it("reads no more of either part than MAIL_READ, so a link past it is none", () => {
    const past = "https://news.example/past";
    const html = `${"x".repeat(MAIL_READ)}<a href="${past}">past</a>`;

    expect(MAIL_READ).toBeLessThan(MAX_RECORD_BYTES);
    expect(mailView(row({ html })).links).toEqual([]);
    expect(mailView(row({ text: `${"x ".repeat(MAIL_READ / 2)}${past}` })).links).toEqual([]);
  });

  it("drops the rest of a part from an unclosed hidden block or comment, and keeps a lone < as text", () => {
    expect(mailView(row({ html: "<p>Before</p><script>alert(1)" })).text).toBe("Before");
    expect(mailView(row({ html: "<p>Before</p><!-- never closed <a href='https://x.example'>x</a>" })).text).toBe("Before");
    expect(mailView(row({ html: "<p>1 < 2 and 3 > 2</p>" })).text).toBe("1 < 2 and 3 > 2");
  });
});
