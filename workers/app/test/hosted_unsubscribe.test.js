import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { env } from "cloudflare:workers";
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import ZH_HANT from "../../../src/cyris/locales/zh-Hant.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import RESERVED_IDS from "../src/hosted_reserved_ids.json" with { type: "json" };
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import worker from "../src/hosted.js";
import { READER_HOST } from "../src/hosted_hosts.js";
import { sendIssueMail, withUnsubscribeLine } from "../src/hosted_issue_mail.js";
import { handleUnsubscribe } from "../src/hosted_unsubscribe.js";
import { SESSION_COOKIE } from "../src/hosted_session.js";
import { HOSTED_ISSUE_MAIL_FROM, HOSTED_ISSUE_MAIL_FROM_NAME } from "../src/router.js";
import { ISSUE_MAIL_FLAG } from "../src/hosted_flags.js";
import { flagBinding } from "./flag_binding.js";
import { REGISTRY_NAME, tenantRegistry } from "../src/tenant_registry.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// The unsubscribe line of an issue's mail (ADR-0125): the real registry, the real router and the
// real sender, with only the Email Service binding a stand-in.
const HOST = "app.cyris.example";
const OPERATOR_HOST = "ops.cyris.example";
const ANA = "ana@example.com";
const BEA = "bea@example.com";
const ISSUES = [
  { date: "2026-12-10", period: "morning" },
  { date: "2026-12-11", period: "morning" },
  { date: "2026-12-12", period: "morning" },
];
const STORED = {
  subject: "Cyris · Morning, Dec 10",
  text: "Cyris · Morning, Dec 10\n\nRead online at https://app.cyris.example/20261210-1\n",
  html: '<!doctype html><html><body><p>Hello</p><a href="https://app.cyris.example/20261210-1">Read online</a></body></html>',
};
const ONE_CLICK = "List-Unsubscribe=One-Click";

let mail;
let ctx;
let logs;

const registry = () => tenantRegistry(env);
const sqlOf = () => env.REGISTRY.getByName(REGISTRY_NAME).ctx.storage.sql;
const offAt = (email) => sqlOf().exec("SELECT issue_mail_off_at AS at FROM members WHERE email = ?", email).toArray()[0]?.at;

// Every console line the code under test wrote, as one string each.
function capture() {
  logs = [];
  for (const level of ["log", "info", "warn", "error", "debug"]) {
    vi.spyOn(console, level).mockImplementation((...args) => logs.push(JSON.stringify(args)));
  }
}

function storeIssue(tenant, issue, { subject, text, html } = STORED) {
  env.TENANT_DB.getByName(tenant).query("INSERT INTO digest_mails (date, period, subject, text, html) VALUES (?, ?, ?, ?, ?)", [
    issue.date,
    issue.period,
    subject,
    text,
    html,
  ]);
}

beforeEach(() => {
  capture();
  mail = {
    sent: [],
    async send(message) {
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
  Object.assign(env, {
    REGISTRY: registryNamespace(),
    TENANT_DB: namespace(),
    ISSUE_MAIL: mail,
    [HOSTED_ISSUE_MAIL_FROM]: "digest@cyris.example",
    [HOSTED_ISSUE_MAIL_FROM_NAME]: "Cyris Digest",
    FLAGS: flagBinding({ [ISSUE_MAIL_FLAG]: ["alpha"] }),
    [READER_HOST]: HOST,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_HOST,
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  for (const tenant of ["alpha", "bravo"]) {
    registry().register(tenant);
    const db = env.TENANT_DB.getByName(tenant);
    db.query(SCHEMA_SQL);
    db.query(HOSTED_SCHEMA_SQL);
  }
  registry().invite("alpha", ANA);
  registry().invite("bravo", BEA);
  for (const issue of ISSUES) storeIssue("alpha", issue);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

// One request to the reader host through the hosted Worker's entry, with no cookie and no Origin
// unless `headers` adds them.
async function call(path, { method = "GET", headers = {}, body, host = HOST } = {}) {
  const sent = new Headers(headers);
  if (body !== undefined) sent.set("Content-Type", "application/x-www-form-urlencoded");
  const response = await worker.fetch(new Request(`https://${host}${path}`, { method, headers: sent, body }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

// The URL a message carries in its List-Unsubscribe header, as `<url>`'s inside.
const unsubscribeUrl = (message) => /^<(.+)>$/.exec(message.headers["List-Unsubscribe"])[1];
const pathOf = (url) => url.replace(`https://${HOST}`, "");
const tokenOf = (url) => new URL(url).searchParams.get("token");

// Sends the first issue, which only a tenant the flag is on for gets, and answers the URL ana's copy carries.
async function firstUrl() {
  await sendIssueMail(env, "alpha", ISSUES[0]);
  return unsubscribeUrl(mail.sent.find((message) => message.to === ANA));
}

const post = (path) => call(path, { method: "POST", body: ONE_CLICK });

describe("a reader turns the hosted issue mail off from the mail itself", () => {
  it("sends the next issue to nobody once the URL in the header is posted, with no cookie or Origin", async () => {
    const url = await firstUrl();
    expect(mail.sent).toHaveLength(1);
    expect(mail.sent[0].headers).toEqual({
      "List-Unsubscribe": `<https://${HOST}/unsubscribe?token=${tokenOf(url)}>`,
      "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    });

    const answer = await post(pathOf(url));
    expect(answer.status).toBe(200);
    expect(offAt(ANA)).toMatch(/^\d{4}-\d\d-\d\dT/);

    const outcome = await sendIssueMail(env, "alpha", ISSUES[1]);

    expect(outcome).toMatchObject({ outcome: "skipped", reason: "reader_off" });
    expect(mail.sent).toHaveLength(1);
    // No claim was made for the issue nothing was sent of.
    expect(sqlOf().exec("SELECT count(*) AS n FROM issue_mails WHERE date = ?", ISSUES[1].date).one().n).toBe(0);
  });

  it("mails no issue of a run that ends after its reader confirmed their deletion, until they cancel", async () => {
    await registry().issueAccountLink("alpha", ANA, "delete", "h-delete");
    await registry().redeemAccountLink("h-delete", "delete");

    expect(await sendIssueMail(env, "alpha", ISSUES[0])).toMatchObject({ outcome: "skipped", reason: "deletion_pending" });
    expect(mail.sent).toEqual([]);

    await registry().cancelDeletion("alpha");
    expect(await sendIssueMail(env, "alpha", ISSUES[0])).toMatchObject({ outcome: "sent" });
  });

  it("still sends the next issue to a member whose mail is on while another's is off", async () => {
    sqlOf().exec("INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, ?)", "cy@example.com", "alpha", "2026-12-01T00:00:00+00:00");
    await sendIssueMail(env, "alpha", ISSUES[0]);
    const url = unsubscribeUrl(mail.sent.find((message) => message.to === ANA));
    mail.sent.length = 0;
    await post(pathOf(url));

    const outcome = await sendIssueMail(env, "alpha", ISSUES[1]);

    expect(outcome).toMatchObject({ outcome: "sent", sent: 1 });
    expect(mail.sent.map((message) => message.to)).toEqual(["cy@example.com"]);
  });

  it("changes nothing on GET and HEAD, which a mail scanner opens", async () => {
    const path = pathOf(await firstUrl());

    for (const method of ["GET", "HEAD"]) {
      const answer = await call(path, { method });
      expect(answer.status).toBe(200);
    }
    expect(offAt(ANA)).toBeNull();
    expect(await sendIssueMail(env, "alpha", ISSUES[1])).toMatchObject({ outcome: "sent" });
  });

  it("answers a GET with a page that says what the button does and posts to the same URL", async () => {
    const path = pathOf(await firstUrl());

    const answer = await call(path);
    const html = await answer.text();

    expect(html.match(/<form\b/g)).toHaveLength(1);
    // No action attribute: a form with none posts to the address it was opened at, token and all.
    expect(html).toMatch(/<form method="post">/);
    expect(html).toContain(EN["unsubscribe.button"]);
    expect(html).toContain(EN["unsubscribe.what"]);
  });

  it("repeats harmlessly and keeps the first timestamp", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-12T08:00:00Z"));
    const path = pathOf(await firstUrl());
    await post(path);
    const first = offAt(ANA);
    vi.setSystemTime(new Date("2026-12-13T08:00:00Z"));

    const again = await post(path);

    expect(again.status).toBe(200);
    expect(offAt(ANA)).toBe(first);
    expect(first).toContain("2026-12-12");
  });

  it("says on the POST's page that the mail is off and how to turn it back on, by the support address", async () => {
    const answer = await post(pathOf(await firstUrl()));
    const html = await answer.text();

    expect(html).toContain(EN["unsubscribe.done"]);
    expect(html).toContain(LEGAL.contacts.support);
  });

  it("answers every token that is no member's as it answers a valid one, and writes nothing", async () => {
    const url = await firstUrl();
    const token = tokenOf(url);
    const [tenant, mac] = token.split(".");
    // bravo keeps its live reader, so another tenant's id with this mac is a tenant that has a member to match.
    // charlie's reader has a token of its own, which stops matching once it is revoked.
    registry().register("charlie");
    registry().invite("charlie", "cy@example.com");
    const revoked = await registry().unsubscribeToken("charlie", "cy@example.com");
    registry().revoke("charlie", "cy@example.com");
    const queries = [
      "", // no token at all
      "?token=",
      `?token=${tenant}.${mac.replace(/.$/, mac.endsWith("0") ? "1" : "0")}`, // a tampered mac
      `?token=bravo.${mac}`, // another tenant's id with this mac
      `?token=${revoked}`, // a revoked member's token
      `?token=${tenant}.not-hex`,
      `?token=${tenant}`,
      `?token=${"a".repeat(5000)}`,
    ];
    const answer = async (method, query) => {
      const response = await call(`/unsubscribe${query}`, { method, body: method === "POST" ? ONE_CLICK : undefined });
      return [response.status, await response.text()];
    };

    const refusedGets = await Promise.all(queries.map((query) => answer("GET", query)));
    const refusedPosts = await Promise.all(queries.map((query) => answer("POST", query)));

    expect(offAt(ANA)).toBeNull();
    expect(sqlOf().exec("SELECT count(*) AS n FROM members WHERE issue_mail_off_at IS NOT NULL").one().n).toBe(0);
    const validGet = await answer("GET", `?token=${token}`);
    for (const got of refusedGets) expect(got).toEqual(validGet);
    // The valid POST is the last, since it writes; its answer is the refused ones' to the byte.
    const validPost = await answer("POST", `?token=${token}`);
    expect(validPost[0]).toBe(200);
    for (const got of refusedPosts) expect(got).toEqual(validPost);
    expect(offAt(ANA)).not.toBeNull();
    expect(offAt(BEA)).toBeNull();
  });

  it("answers the same headers, not only status and body, for a good and a bad token on GET, HEAD and POST, and HEAD has no body", async () => {
    const url = await firstUrl();
    const [tenant, mac] = tokenOf(url).split(".");
    const bad = ["", `?token=${tenant}.${mac.replace(/.$/, mac.endsWith("0") ? "1" : "0")}`, `?token=bravo.${mac}`, "?token=x"];
    const seen = async (method, query) => {
      const response = await call(`/unsubscribe${query}`, { method, body: method === "POST" ? ONE_CLICK : undefined });
      return { status: response.status, headers: [...response.headers].sort(), body: await response.text() };
    };

    for (const method of ["GET", "HEAD", "POST"]) {
      const refused = await Promise.all(bad.map((query) => seen(method, query)));
      // POST writes, so each good answer comes after the bad ones it is compared with.
      const good = await seen(method, `?token=${tokenOf(url)}`);
      for (const answer of refused) expect(answer, method).toEqual(good);
      if (method === "HEAD") expect(good.body).toBe("");
      else expect(good.body).not.toBe("");
      expect(good.headers.length).toBeGreaterThan(4);
    }
  });

  it("turns the mail off for a paused tenant's member, as for an active one's", async () => {
    registry().register("alpha", { status: "paused" });
    const path = pathOf(await firstUrl());

    const answer = await post(path);

    expect(answer.status).toBe(200);
    expect(offAt(ANA)).not.toBeNull();
  });

  it("is turned off by no vote token, and no unsubscribe token passes as a vote token", async () => {
    const url = await firstUrl();
    const token = tokenOf(url);
    const sessionHash = "h".repeat(43);
    sqlOf().exec(
      "INSERT INTO sessions (token_hash, tenant_id, email, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
      sessionHash,
      "alpha",
      ANA,
      "2026-12-01T00:00:00+00:00",
      "2099-01-01T00:00:00+00:00",
    );
    const vote = await registry().voteToken(sessionHash);
    expect(vote).toBeTruthy();

    // A vote token posted as an unsubscribe token changes nothing.
    await post(`/unsubscribe?token=${vote}`);
    expect(offAt(ANA)).toBeNull();

    // An unsubscribe token is refused as a vote token, and is no reason to ask for a reload.
    expect(await registry().voteSession(token)).toBeNull();
    expect(await registry().voteTokenExpired(token)).toBe(false);
    // Each purpose has its own mac: the vote's mac under the unsubscribe token's shape matches nobody.
    const [, , voteMac] = vote.split(".");
    expect(await registry().unsubscribe(`alpha.${voteMac}`)).toBeFalsy();
    expect(offAt(ANA)).toBeNull();
  });

  // The registry's key, which the test reads out of its table to compute what the token must be.
  const hmac = (message) => createHmac("sha256", sqlOf().exec("SELECT key FROM vote_key WHERE id = 1").one().key).update(message).digest("hex");

  it("is an HMAC under vote_key over `unsubscribe:`, the tenant's id and the address, each of which counts", async () => {
    const token = await registry().unsubscribeToken("alpha", ANA);

    expect(token).toBe(`alpha.${hmac(`unsubscribe:alpha:${ANA}`)}`);
    // The mac of the address with no purpose, or with no tenant, is no token of this member's.
    expect(token).not.toBe(`alpha.${hmac(`alpha:${ANA}`)}`);
    expect(token).not.toBe(`alpha.${hmac(`unsubscribe:${ANA}`)}`);
    expect(await registry().unsubscribe(`alpha.${hmac(`alpha:${ANA}`)}`)).toBe(false);
    expect(await registry().unsubscribe(`alpha.${hmac(`unsubscribe:${ANA}`)}`)).toBe(false);
    expect(offAt(ANA)).toBeNull();
    expect(await registry().unsubscribe(token)).toBe(true);
    expect(offAt(ANA)).not.toBeNull();
  });

  it("keeps the vote token's mac over `vote:` alone, so no vote token is an unsubscribe token's mac nor the reverse", async () => {
    const sessionHash = "h".repeat(43);
    sqlOf().exec(
      "INSERT INTO sessions (token_hash, tenant_id, email, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
      sessionHash,
      "alpha",
      ANA,
      "2026-12-01T00:00:00+00:00",
      "2099-01-01T00:00:00+00:00",
    );
    const [hash, issued, mac] = (await registry().voteToken(sessionHash)).split(".");

    expect(hash).toBe(sessionHash);
    expect(mac).toBe(hmac(`vote:${sessionHash}.${issued}`));
    expect(mac).not.toBe(hmac(`unsubscribe:${sessionHash}.${issued}`));
    // And the other way: the unsubscribe token's mac passes as no vote token's, whatever session and second it is put with.
    const [, unsubscribeMac] = (await registry().unsubscribeToken("alpha", ANA)).split(".");
    expect(await registry().voteSession(`${sessionHash}.${issued}.${unsubscribeMac}`)).toBeNull();
  });

  it("makes a token of the tenant's id and a mac, with no address in it, readable or encoded", async () => {
    const token = tokenOf(await firstUrl());

    expect(token).toMatch(/^alpha\.[0-9a-f]{64}$/);
    for (const form of [ANA, "ana", Buffer.from(ANA).toString("base64"), Buffer.from(ANA).toString("base64url"), Buffer.from(ANA).toString("hex")]) {
      expect(token).not.toContain(form);
    }
    expect(await registry().unsubscribeToken("alpha", ANA)).toBe(token);
    expect(await registry().unsubscribeToken("alpha", BEA)).not.toBe(token);
  });

  it("answers on the reader host alone, and a method that is none of the three as the other public pages do", async () => {
    const path = pathOf(await firstUrl());

    expect((await call(path, { host: OPERATOR_HOST })).status).toBe(404);
    expect((await call(path, { host: "elsewhere.example" })).status).toBe(404);
    const put = await call(path, { method: "PUT", body: ONE_CLICK });
    expect(put.status).toBe(405);
    expect(put.headers.get("Allow")).toBe("GET, HEAD, POST");
    expect(offAt(ANA)).toBeNull();
  });

  it("takes its look and headers from the public pages, with form-action 'self' so the button posts", async () => {
    const path = pathOf(await firstUrl());

    for (const answer of [await call(path), await post(path)]) {
      const policy = answer.headers.get("Content-Security-Policy");
      expect(policy).toContain("form-action 'self'");
      expect(policy).not.toContain("form-action 'none'");
      expect(policy).toContain("default-src 'none'");
      expect(policy).toContain(`script-src '${BUILT.theme_script.hash}'`);
      expect(policy).not.toContain("unsafe-inline");
      expect(answer.headers.get("Referrer-Policy")).toBe("no-referrer");
      expect(answer.headers.get("Cache-Control")).toBe("no-store");
      const html = await answer.text();
      expect(html).toContain(BUILT.theme_script.html);
      // The one script is the theme script.
      expect(html.match(/<script\b/g)).toHaveLength(1);
    }
  });

  it("words its pages by Accept-Language alone, never by a session or the token", async () => {
    const path = pathOf(await firstUrl());

    const chinese = await call(path, { headers: { "Accept-Language": "zh-TW,zh;q=0.9", Cookie: `${SESSION_COOKIE}=whatever` } });
    const english = await call(path, { headers: { "Accept-Language": "fr", Cookie: `${SESSION_COOKIE}=whatever` } });

    expect(await chinese.text()).toContain(ZH_HANT["unsubscribe.button"].text);
    expect(await english.text()).toContain(EN["unsubscribe.button"]);
  });

  it("answers 503 and says nothing of the token when the registry cannot be reached, never that the mail is off", async () => {
    const token = `alpha.${"a".repeat(64)}`;
    const request = new Request(`https://${HOST}/unsubscribe?token=${token}`, { method: "POST", body: ONE_CLICK });

    const answer = await handleUnsubscribe(request, { off: async () => Promise.reject(new Error(`no registry for ${token} ${ANA}`)) });

    expect(answer.status).toBe(503);
    expect(await answer.text()).not.toContain(EN["unsubscribe.done"]);
    expect(logs.length).toBeGreaterThan(0);
    for (const line of logs) for (const secret of [token, ANA]) expect(line).not.toContain(secret);
  });

  it("pins the id as reserved, so no tenant takes the path", () => {
    expect(RESERVED_IDS.reserved).toContain("unsubscribe");
  });
});

describe("the mail's unsubscribe line", () => {
  const LINE_EN = EN["issue_mail.unsubscribe"];
  const LINE_ZH = ZH_HANT["issue_mail.unsubscribe"].text;

  // The stored text and HTML with the one line taken out of what was sent.
  const withoutLine = (message, label) => {
    const url = unsubscribeUrl(message);
    const textLine = `\n\n${label}: ${url}`;
    expect(message.text.split(textLine)).toHaveLength(2);
    const htmlLine = `<div class="wrap"><p class="meta"><a href="${url}">${label}</a></p></div>`;
    expect(message.html.split(htmlLine)).toHaveLength(2);
    return { text: message.text.replace(textLine, ""), html: message.html.replace(htmlLine, "") };
  };

  it("sends the stored subject, and the text and HTML but for the one line, with a </body>", async () => {
    await sendIssueMail(env, "alpha", ISSUES[0]);

    const [message] = mail.sent;
    expect(message.subject).toBe(STORED.subject);
    expect(withoutLine(message, LINE_EN)).toEqual({ text: STORED.text, html: STORED.html });
    // Before the last </body>, so inside the page.
    expect(message.html).toMatch(/<\/a><div class="wrap"><p class="meta"><a href="https:\/\/app\.cyris\.example\/unsubscribe\?token=[^"]+">[^<]+<\/a><\/p><\/div><\/body><\/html>$/);
    expect(message.text.endsWith(`${LINE_EN}: ${unsubscribeUrl(message)}`)).toBe(true);
  });

  it("appends the line to HTML with no </body>, and goes before the last of two", async () => {
    env.TENANT_DB.getByName("alpha").query("UPDATE digest_mails SET html = ? WHERE date = ?", ["<p>No body tag</p>", ISSUES[0].date]);
    env.TENANT_DB.getByName("alpha").query("UPDATE digest_mails SET html = ? WHERE date = ?", ["<pre>&lt;/body&gt;</pre></body><!-- </body> --></body>", ISSUES[1].date]);

    await sendIssueMail(env, "alpha", ISSUES[0]);
    await sendIssueMail(env, "alpha", ISSUES[1]);

    const [bare, two] = mail.sent;
    expect(withoutLine(bare, LINE_EN).html).toBe("<p>No body tag</p>");
    expect(withoutLine(two, LINE_EN).html).toBe("<pre>&lt;/body&gt;</pre></body><!-- </body> --></body>");
    expect(two.html.endsWith("</body>")).toBe(true);
    expect(two.html.lastIndexOf("<div class=\"wrap\"><p")).toBeLessThan(two.html.lastIndexOf("</body>"));
    expect(two.html.indexOf("<div class=\"wrap\"><p")).toBeGreaterThan(two.html.indexOf("<!-- </body> -->"));
  });

  // `html` with the line put in, and what the line is: the part of the answer that is neither the
  // HTML's start before `closing` nor `closing` and what follows it.
  const placed = (html, closing) => {
    const url = "https://app.cyris.example/unsubscribe?token=alpha.00";
    const out = withUnsubscribeLine({ text: "t", html }, LINE_EN, url).html;
    const at = html.lastIndexOf(closing);
    expect(out.startsWith(html.slice(0, at))).toBe(true);
    expect(out.endsWith(html.slice(at))).toBe(true);
    const line = out.slice(at, out.length - (html.length - at));
    expect(line).toContain(`href="${url}"`);
    return line;
  };

  it("puts the line before the last </body> whatever its letter case, and a character that changes length when lower-cased moves nothing", () => {
    // U+0130 is two code units once lower-cased, which moved a lower-cased copy's index into the tag.
    placed("<html><body><p>İstanbul</p></body></html>", "</body>");
    placed("<html><body><p>İstanbul</p></BODY></html>", "</BODY>");
    placed("<html><BODY><p>İİİ</p></Body><!-- İ --></BoDy>", "</BoDy>");
    placed("<p>İ</p>", "");
  });

  // The real mail's own sheet: the padding, width, font and colours of the mail come from its classes.
  const TEMPLATE = readFileSync(new URL("../../../src/cyris/adapters/output/templates/email.html.j2", import.meta.url), "utf8");
  // The template's expressions and comments out, so a rule's braces are the only ones left.
  const plain = (text) => text.replace(/\{#[^]*?#\}/g, "").replace(/\{\{[^}]*\}\}/g, "X");
  const PALETTE = plain(TEMPLATE.slice(TEMPLATE.indexOf("{% macro palette"), TEMPLATE.indexOf("{%- endmacro", TEMPLATE.indexOf("{% macro palette"))));
  const SHEET = plain(TEMPLATE.slice(TEMPLATE.indexOf("<style>"), TEMPLATE.indexOf("</style>")));
  // The declarations of every rule in `text` whose selector list names `selector`, joined.
  const declarations = (text, selector) =>
    [...text.matchAll(/([^{}]+)\{([^}]*)\}/g)]
      .filter(([, list]) => list.split(",").some((one) => one.trim() === selector))
      .map(([, , body]) => body)
      .join(";");

  it("takes the template's own classes, which the template defines, so the line has its width, padding, font and dim colours in both modes", async () => {
    await sendIssueMail(env, "alpha", ISSUES[0]);
    // What was put in: after the stored HTML's text up to its last </body>, and before that tag and what follows it.
    const line = mail.sent[0].html.slice(STORED.html.lastIndexOf("</body>"), -"</body></html>".length);
    const used = [...new Set([...line.matchAll(/class="([^"]+)"/g)].flatMap(([, names]) => names.split(/\s+/)))];

    // The line is a block in the .wrap column holding a .meta paragraph and its link: nothing else.
    expect(used.sort()).toEqual(["meta", "wrap"]);
    // The column's width, padding and font.
    expect(declarations(SHEET, ".wrap")).toMatch(/max-width[^;]*;[^]*padding[^]*font-family/);
    // The label role's small sans type, and its colour and its link's, which the one palette macro sets and the template renders for light and again for dark.
    expect(declarations(SHEET, ".meta")).toMatch(/font-size/);
    expect(declarations(PALETTE, ".meta")).toMatch(/color:/);
    expect(declarations(PALETTE, ".meta a")).toMatch(/color:/);
    expect(TEMPLATE).toContain("{{ palette(light) }}");
    expect(TEMPLATE).toMatch(/prefers-color-scheme: dark\) \{\s*\{\{ palette\(dark\) \}\}/);
    // The link is the only element that takes its colour from `.meta a`, as the mail's own meta lines do.
    expect(TEMPLATE).toContain('<p class="meta">');
  });

  it("words the line in digest.output_language alone, never interface.language", async () => {
    const settings = (rows) => {
      const db = env.TENANT_DB.getByName("alpha");
      for (const [key, value] of Object.entries(rows)) {
        db.query("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)", [key, JSON.stringify(value), "2026-12-01T00:00:00+00:00"]);
      }
    };
    settings({ "digest.output_language": "zh-Hant", "interface.language": "en" });
    await sendIssueMail(env, "alpha", ISSUES[0]);
    settings({ "digest.output_language": "en", "interface.language": "zh-Hant" });
    await sendIssueMail(env, "alpha", ISSUES[1]);
    settings({ "digest.output_language": "fr", "interface.language": "zh-Hant" });
    await sendIssueMail(env, "alpha", ISSUES[2]);

    const [zh, en, fr] = mail.sent;
    expect(withoutLine(zh, LINE_ZH).text).toBe(STORED.text);
    expect(withoutLine(en, LINE_EN).text).toBe(STORED.text);
    expect(withoutLine(fr, LINE_EN).text).toBe(STORED.text);
  });

  it("sends nothing, makes no claim and says failed when the registry cannot list the readers", async () => {
    vi.spyOn(registry(), "issueMailReaders").mockRejectedValue(new Error(`evicted for ${ANA}`));

    const outcome = await sendIssueMail(env, "alpha", ISSUES[0]);

    expect(outcome).toMatchObject({ outcome: "failed" });
    expect(mail.sent).toEqual([]);
    expect(sqlOf().exec("SELECT count(*) AS n FROM issue_mails").one().n).toBe(0);
    for (const line of logs) expect(line).not.toContain(ANA);
  });

  it("still sends, worded in English, when the settings cannot be read once the claim is made", async () => {
    const db = env.TENANT_DB.getByName("alpha");
    db.query("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)", ["digest.output_language", JSON.stringify("zh-Hant"), "2026-12-01T00:00:00+00:00"]);
    vi.spyOn(db, "settings").mockImplementation(() => {
      throw new Error("evicted");
    });

    const outcome = await sendIssueMail(env, "alpha", ISSUES[0]);

    expect(outcome).toMatchObject({ outcome: "sent", sent: 1 });
    expect(withoutLine(mail.sent[0], LINE_EN).text).toBe(STORED.text);
    expect(sqlOf().exec("SELECT state FROM issue_mails WHERE date = ?", ISSUES[0].date).one().state).toBe("sent");
  });

  it("escapes the URL and the label in the HTML, and leaves the text's as they are", async () => {
    const url = 'https://app.example"><i>x</i>/unsubscribe?token=a.b&c=\'d';
    const { html, text } = withUnsubscribeLine({ text: "t", html: "<body></body>" }, "<b>Off</b> & \"on\"", url);

    expect(html).toBe(
      '<body><div class="wrap"><p class="meta"><a href="https://app.example&quot;&gt;&lt;i&gt;x&lt;/i&gt;/unsubscribe?token=a.b&amp;c=&#39;d">&lt;b&gt;Off&lt;/b&gt; &amp; &quot;on&quot;</a></p></div></body>',
    );
    expect(text).toBe(`t\n\n<b>Off</b> & "on": ${url}`);

    // And through a send: a reader host that would break out of the attribute does not.
    env[READER_HOST] = 'app.example"><i>x';
    await sendIssueMail(env, "alpha", ISSUES[0]);
    expect(mail.sent[0].html).not.toContain('"><i>x');
    expect(mail.sent[0].html).toContain("app.example&quot;&gt;&lt;i&gt;x/unsubscribe?token=");
  });

  it("sends nothing and says no_reader_host while the Worker has no reader host", async () => {
    delete env[READER_HOST];

    const outcome = await sendIssueMail(env, "alpha", ISSUES[0]);

    expect(outcome).toMatchObject({ outcome: "skipped", reason: "no_reader_host" });
    expect(mail.sent).toEqual([]);
    expect(sqlOf().exec("SELECT count(*) AS n FROM issue_mails").one().n).toBe(0);
  });

  it("is never taken from a request's Host", async () => {
    await sendIssueMail(env, "alpha", ISSUES[0]);

    expect(unsubscribeUrl(mail.sent[0]).startsWith(`https://${HOST}/unsubscribe?token=`)).toBe(true);
  });

  it("writes no address, token or unsubscribe URL in any log line, from the send or the route", async () => {
    const url = await firstUrl();
    const token = tokenOf(url);
    const mac = token.split(".")[1];
    await call(pathOf(url));
    await post(pathOf(url));
    await call("/unsubscribe?token=bravo.0000");
    await sendIssueMail(env, "alpha", ISSUES[1]);
    delete env[READER_HOST];
    await sendIssueMail(env, "bravo", ISSUES[0]);

    expect(logs.length).toBeGreaterThan(0);
    for (const line of logs) {
      for (const secret of [ANA, BEA, token, mac, "unsubscribe?token", url]) expect(line).not.toContain(secret);
    }
  });
});
