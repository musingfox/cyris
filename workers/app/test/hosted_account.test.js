import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { gunzipSync } from "node:zlib";
import { env } from "cloudflare:workers";
import { generateKeyPair, exportJWK, SignJWT } from "jose";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json" with { type: "json" };
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json" with { type: "json" };
import SEED from "../src/hosted_seed.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import worker from "../src/hosted.js";
import { MAIL_ALERT_WINDOW_MS, OPERATOR_WEBHOOK, mailAlertThrottle } from "../src/hosted_alerts.js";
import WORDING from "../src/hosted_alerts.json" with { type: "json" };
import { backupAll, backupKey } from "../src/hosted_backup.js";
import { TICK_IDENTITY } from "../src/hosted_account.js";
import { seedTenant } from "../src/hosted_seed.js";
import { FORM_TOKEN_HEADER, SESSION_COOKIE, SIGN_IN_TENANT_DAILY_CAP, SIGN_IN_TTL_MS, formToken, tokenHash } from "../src/hosted_session.js";
import { DUMP_FORMAT } from "../src/sqlite_dump.js";
import { TenantDb } from "../src/tenant_db.js";
import { TenantRegistry, tenantRegistry } from "../src/tenant_registry.js";
import { FakeHTMLRewriter } from "./html_rewriter.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

// The hosted Worker's entry itself, hosted.js, over the real registry and tenant databases; only
// the Email Service binding, the Access certs, R2 and the runtime's waitUntil are stand-ins.
const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const SENDER = "cyris@mail.example";
const AUD = "AUD-ACCOUNT";
const OPERATOR = "operator-token.access";
const AT = new Date("2026-12-02T06:00:00Z");
const DAY_MS = 24 * 60 * 60 * 1000;
const DUE = new Date(AT.getTime() + LEGAL.deletion_grace_days * DAY_MS);
// alpha's newsletter address: 26 lowercase base32 characters, as inbound_address.js makes them.
const ALPHA_ADDRESS = "a".repeat(26);

let bound;
let privateKey;
let ctx;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(AT);
  vi.stubGlobal("HTMLRewriter", FakeHTMLRewriter);
  const keys = await generateKeyPair("RS256");
  privateKey = keys.privateKey;
  const jwk = { ...(await exportJWK(keys.publicKey)), kid: "k1", alg: "RS256", use: "sig" };
  vi.stubGlobal("fetch", async () => Response.json({ keys: [jwk] }));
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
    CYRIS_ACCESS_AUD: AUD,
    CYRIS_HOSTED_OPERATORS: OPERATOR,
    CYRIS_STORE_HOSTED_READER_HOST: DOMAIN,
    CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN,
    CYRIS_HOSTED_MAIL_FROM: SENDER,
  });
  ctx = { pending: [], waitUntil: (promise) => ctx.pending.push(promise) };
  vi.spyOn(console, "log").mockImplementation(() => {});

  // alpha and bravo, each seeded; ana reads alpha, bea bravo; alpha takes mail at its address.
  const registry = tenantRegistry(env);
  for (const tenant of ["alpha", "bravo"]) {
    registry.register(tenant);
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
  }
  registry.invite("alpha", "ana@example.com");
  registry.invite("bravo", "bea@example.com");
  registry.rotateInboundAddress("alpha", { address: ALPHA_ADDRESS });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  for (const key of Object.keys(env)) delete env[key];
});

const registry = () => tenantRegistry(env);
const dbOf = (tenant) => bound.TENANT_DB.getByName(tenant);

const accessJwt = () =>
  new SignJWT({ common_name: OPERATOR })
    .setProtectedHeader({ alg: "RS256", kid: "k1" })
    .setIssuer(`https://${env.CYRIS_ACCESS_TEAM_DOMAIN}`)
    .setAudience(AUD)
    .setIssuedAt()
    .setExpirationTime(Math.floor(Date.now() / 1000) + 3600)
    .sign(privateKey);

// One request through hosted.js, and whatever it left to waitUntil. `session` is a cookie, `form`
// a browser's form post, `body` a page's JSON fetch: each of the two carries this Origin unless
// `origin` names another. `formOf` sends that session's form token as the settings page does.
async function call(path, { method = "GET", session, form, body, origin = ORIGIN, formOf, headers = {}, operator = false } = {}) {
  const sent = new Headers(headers);
  if (session) sent.set("Cookie", `${SESSION_COOKIE}=${session}`);
  if (formOf) sent.set(FORM_TOKEN_HEADER, await formToken(formOf));
  if (operator) sent.set("Cf-Access-Jwt-Assertion", await accessJwt());
  let payload;
  if (form) {
    sent.set("Content-Type", "application/x-www-form-urlencoded");
    payload = new URLSearchParams(form).toString();
  }
  if (body !== undefined) {
    sent.set("Content-Type", "application/json");
    payload = JSON.stringify(body);
  }
  if ((form || body !== undefined || method === "POST") && origin) sent.set("Origin", origin);
  const host = path.startsWith("/hosted/") ? OPERATOR_DOMAIN : DOMAIN;
  const response = await worker.fetch(new Request(`https://${host}${path}`, { method, headers: sent, body: payload }), env, ctx);
  await Promise.all(ctx.pending.splice(0));
  return response;
}

const cookieOf = (response) => new RegExp(`^${SESSION_COOKIE}=([^;]*)`).exec(response.headers.get("Set-Cookie") ?? "")?.[1];

// Asks for a sign-in link for `email`, opens it, and answers the session cookie.
async function signIn(email) {
  await call("/login", { method: "POST", form: { email } });
  const token = /\/login\/confirm#([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text)[1];
  return cookieOf(await call("/login/confirm", { method: "POST", form: { token } }));
}

// The settings page's ask for a `purpose` link, as settings.js posts it.
const ask = (session, purpose) => call("/api/account/link", { method: "POST", session, formOf: session, body: { purpose } });

// The link the last mail carries: its path and query, its purpose and its token.
function mailedLink() {
  const match = /https:\/\/app\.cyris\.example(\/account\/confirm\?lang=[\w-]+)#(delete|export)\.([A-Za-z0-9_-]{43})/.exec(bound.MAIL.sent.at(-1).text);
  return { page: match[1], purpose: match[2], token: match[3] };
}

// A press on a link's page, from a browser with no session unless one is named.
const press = (purpose, token, options = {}) => call(`/account/${purpose}`, { method: "POST", body: { token }, ...options });

// Asks for a `purpose` link in ana's name and answers its token.
async function linkFor(purpose, session) {
  expect((await ask(session ?? (await signIn("ana@example.com")), purpose)).status).toBe(200);
  return mailedLink().token;
}

const rowsIn = (tenant, sql) => dbOf(tenant).query(sql, []).rows;

// A newsletter issue to alpha's address, as Email Routing hands it to email().
const letter = (subject) => {
  const raw = [
    "From: The Letter <letter@news.example>",
    `To: ${ALPHA_ADDRESS}@in.example`,
    `Subject: ${subject}`,
    "Date: Tue, 02 Dec 2026 06:00:00 +0000",
    "Content-Type: text/plain; charset=utf-8",
    "",
    "This week's letter. Read it at https://news.example/p/issue-12",
    "",
  ].join("\r\n");
  return { from: "bounce@news.example", to: `${ALPHA_ADDRESS}@in.example`, raw, rawSize: raw.length, headers: new Headers() };
};

describe("a reader's export of their data", () => {
  it("mails a link to the reader's own address, which opens with no session and downloads the backup's dump once", async () => {
    const session = await signIn("ana@example.com");
    const asked = await ask(session, "export");

    expect(asked.status).toBe(200);
    expect((await asked.json()).note).toContain(`within ${SIGN_IN_TTL_MS / 60_000} minutes`);
    const mail = bound.MAIL.sent.at(-1);
    expect(mail).toMatchObject({ to: "ana@example.com", from: SENDER, replyTo: LEGAL.contacts.support, subject: "Download your cyris data" });
    expect(mail.text).toContain(`https://${DOMAIN}/privacy`);
    const { page, purpose, token } = mailedLink();
    expect([page, purpose]).toEqual(["/account/confirm?lang=en", "export"]);
    expect(JSON.stringify(registry().ctx.storage.sql.exec("SELECT * FROM account_links").toArray())).not.toContain(token);

    // A mail scanner that opens the link spends nothing: the page asks for a press.
    const opened = await call(page);
    expect(opened.status).toBe(200);
    expect(await opened.text()).toContain('id="export-panel" hidden');
    const downloaded = await press("export", token);

    expect(downloaded.status).toBe(200);
    expect(downloaded.headers.get("Content-Type")).toBe("application/gzip");
    expect(downloaded.headers.get("Content-Disposition")).toBe('attachment; filename="cyris-export-2026-12-02.jsonl.gz"');
    const bytes = new Uint8Array(await downloaded.arrayBuffer());
    expect(bytes).toEqual(await dbOf("alpha").exportDump());
    const [header] = gunzipSync(bytes).toString("utf8").split("\n");
    expect(JSON.parse(header)).toEqual({ format: DUMP_FORMAT, version: 1 });

    const again = await press("export", token);
    expect(again.status).toBe(400);
    expect(await again.json()).toMatchObject({ ok: false, reason: "link" });
  });

  it("leaves out older issues' pages and the RSS buffer's rows, as the backup does, and keeps every issue", async () => {
    // AT is 2026-12-02, so the window's first day is 2026-11-19.
    for (const [path, date] of [["/2026-11-18-morning.html", "2026-11-18"], ["/2026-11-19-morning.html", "2026-11-19"]]) {
      dbOf("alpha").query("INSERT INTO hosted_pages (path, body, content_type, updated_at) VALUES (?, 'p', 'text/html', ?)", [path, AT.toISOString()]);
      dbOf("alpha").query("INSERT INTO digests (date, period, content, raw_page, saved_at) VALUES (?, 'morning', '{}', 0, ?)", [date, AT.toISOString()]);
    }
    dbOf("alpha").query(
      "INSERT INTO articles (url, title, content, published_at, source_name, fetched_at) VALUES ('https://feed.example/buffered', 'Buffered', '', ?, 'Feed', ?)",
      [AT.toISOString(), AT.toISOString()],
    );
    const buffered = rowsIn("alpha", "SELECT count(*) AS n FROM articles")[0].n;
    const token = await linkFor("export");

    const lines = gunzipSync(new Uint8Array(await (await press("export", token)).arrayBuffer())).toString("utf8").trim().split("\n");

    expect(JSON.parse(lines.at(-1)).end.left_out).toEqual({ articles: buffered, hosted_pages: 1 });
    expect(lines.some((line) => line.includes("https://feed.example/buffered"))).toBe(false);
    expect(lines.some((line) => line.includes("/2026-11-18-morning.html"))).toBe(false);
    expect(lines.some((line) => line.includes("/2026-11-19-morning.html"))).toBe(true);
    expect(lines.filter((line) => line.startsWith('["2026-11-1') && line.includes('"morning","{}"'))).toHaveLength(2);
  });

  it("words the mail and the page in the tenant's own catalog", async () => {
    dbOf("alpha").query("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)", [
      "digest.output_language",
      JSON.stringify("zh-Hant"),
      "2026-12-01T00:00:00+00:00",
    ]);
    const session = await signIn("ana@example.com");

    expect((await (await ask(session, "export")).json()).note).toContain("確認信已寄到你登入用的地址");
    expect(bound.MAIL.sent.at(-1).subject).toBe("下載你的 cyris 資料");
    const { page } = mailedLink();
    expect(page).toBe("/account/confirm?lang=zh-Hant");
    expect(await (await call(page)).text()).toContain("下載匯出檔");
  });

  // ADR-0102: the account's words are the interface's. The sign-in mail stays English (ADR-0033).
  it("words the mail and the page in the interface language, and the output language while it is empty", async () => {
    const save = (key, value) =>
      dbOf("alpha").query("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)", [key, JSON.stringify(value), "2026-12-01T00:00:00+00:00"]);
    save("digest.output_language", "en");
    save("interface.language", "zh-Hant");
    const session = await signIn("ana@example.com");

    expect(bound.MAIL.sent.at(-1).subject).toBe(EN["sign_in.mail_subject"]);
    await ask(session, "export");
    expect(bound.MAIL.sent.at(-1).subject).toBe("下載你的 cyris 資料");
    expect(mailedLink().page).toBe("/account/confirm?lang=zh-Hant");

    // A second link waits out the ask's own throttle.
    vi.setSystemTime(new Date(AT.getTime() + 3 * 60 * 1000));
    save("digest.output_language", "zh-Hant");
    save("interface.language", "en");
    await ask(session, "export");
    expect(bound.MAIL.sent.at(-1).subject).toBe(EN["account_mail.export_subject"]);

    vi.setSystemTime(new Date(AT.getTime() + 6 * 60 * 1000));
    save("interface.language", "");
    await ask(session, "export");
    expect(bound.MAIL.sent.at(-1).subject).toBe("下載你的 cyris 資料");
  });
});

describe("a re-verification link", () => {
  it("sends a browser that holds a session to the settings page, and keeps the fragment for it", async () => {
    const session = await signIn("ana@example.com");
    await ask(session, "delete");

    const opened = await call(mailedLink().page, { session });

    expect(opened.status).toBe(302);
    expect(opened.headers.get("Location")).toBe("/settings");
  });

  it("refuses a link past its 15 minutes, and one of the other purpose, spending and changing nothing", async () => {
    const session = await signIn("ana@example.com");
    const exportToken = await linkFor("export", session);
    vi.setSystemTime(new Date(AT.getTime() + 2 * 60 * 1000));
    const deleteToken = await linkFor("delete", session);

    // An export link confirms no deletion, and a delete link downloads nothing.
    for (const [purpose, token] of [["delete", exportToken], ["export", deleteToken]]) {
      const wrong = await press(purpose, token);
      expect(wrong.status, purpose).toBe(400);
      expect((await wrong.json()).reason).toBe("link");
    }
    expect(registry().tenant("alpha").status).toBe("active");

    vi.setSystemTime(new Date(AT.getTime() + 2 * 60 * 1000 + SIGN_IN_TTL_MS + 1000));
    for (const [purpose, token] of [["export", exportToken], ["delete", deleteToken]]) {
      expect((await press(purpose, token)).status, purpose).toBe(400);
    }
    expect(registry().tenant("alpha").status).toBe("active");
    expect(registry().ctx.storage.sql.exec("SELECT count(*) AS n FROM account_links WHERE used_at IS NOT NULL").one().n).toBe(0);
  });

  it("acts on the tenant it was mailed for alone, whatever session or body comes with it", async () => {
    const token = await linkFor("delete");
    const bea = await signIn("bea@example.com");

    const confirmed = await press("delete", token, { session: bea, body: { token, tenant: "bravo" } });

    expect(confirmed.status).toBe(200);
    expect(await confirmed.json()).toMatchObject({ ok: true, reload: false });
    expect(registry().tenant("alpha").status).toBe("pending_deletion");
    expect(registry().tenant("bravo").status).toBe("active");
    expect((await call("/api/settings", { session: bea })).status).toBe(200);
  });

  it("refuses a press from another site, and a page of the settings JSON without the form token", async () => {
    const session = await signIn("ana@example.com");
    const token = await linkFor("delete", session);

    expect((await press("delete", token, { origin: "https://evil.example" })).status).toBe(403);
    expect((await call("/api/account/link", { method: "POST", session, body: { purpose: "export" } })).status).toBe(403);
    expect(registry().tenant("alpha").status).toBe("active");
  });

  it("caps the links a session can have mailed", async () => {
    const session = await signIn("ana@example.com");
    const sent = bound.MAIL.sent.length;

    expect((await ask(session, "export")).status).toBe(200);
    expect((await ask(session, "export")).status).toBe(429);
    for (let i = 1; i < SIGN_IN_TENANT_DAILY_CAP; i++) {
      vi.setSystemTime(new Date(AT.getTime() + i * 2 * 60 * 1000));
      expect((await ask(session, "export")).status, String(i)).toBe(200);
    }
    vi.setSystemTime(new Date(AT.getTime() + 60 * 60 * 1000));
    const capped = await ask(session, "delete");

    expect(capped.status).toBe(429);
    expect((await capped.json()).reason).toBe("cap");
    expect(bound.MAIL.sent.length - sent).toBe(SIGN_IN_TENANT_DAILY_CAP);
  });
});

describe("a reader's deletion", () => {
  // ana confirms alpha's deletion from a browser with no session, `before` run first; answers
  // ana's session.
  async function confirmed(before = async () => {}) {
    const session = await signIn("ana@example.com");
    await before(session);
    vi.setSystemTime(new Date(Date.now() + 2 * 60 * 1000));
    const token = await linkFor("delete", session);
    vi.setSystemTime(AT);
    const answer = await press("delete", token);
    expect(answer.status).toBe(200);
    return { session, answer: await answer.json() };
  }

  it("starts a grace period from a link opened with no session, and mails its end and how to cancel", async () => {
    const { answer } = await confirmed();
    const due = DUE.toISOString().slice(0, 10);

    expect(answer).toEqual({ ok: true, note: `Your account will be deleted. From ${due}, we delete your data; until then, sign in to cancel the deletion.`, reload: false });
    expect(registry().tenant("alpha")).toMatchObject({
      status: "pending_deletion",
      status_before_deletion: "active",
      deletion_requested_at: "2026-12-02T06:00:00+00:00",
      deletion_due_at: `${due}T06:00:00+00:00`,
      deletion_reminded_at: null,
    });
    const mail = bound.MAIL.sent.at(-1);
    expect(mail).toMatchObject({ to: "ana@example.com", from: SENDER, replyTo: LEGAL.contacts.support, subject: `Your cyris account will be deleted from ${due}` });
    expect(mail.text).toContain(`https://${DOMAIN}/login`);
    expect(mail.text).not.toMatch(/Cloudflare|Anthropic|Discord/);
  });

  it("shows the reader only the page that cancels it, and refuses every write and read of the settings", async () => {
    const { session } = await confirmed();
    const settings = rowsIn("alpha", "SELECT key, value FROM settings ORDER BY key");

    for (const path of ["/", "/issues", "/settings", "/20261202-1"]) {
      const page = await call(path, { session });
      expect(page.status, path).toBe(200);
      const html = await page.text();
      expect(html, path).toContain("Account paused");
      expect(html).toContain(`You asked to delete your account on 2026-12-02. From ${DUE.toISOString().slice(0, 10)}, we delete your data.`);
      expect(html).toContain(`<input type="hidden" name="form_token" value="${await formToken(session)}">`);
      expect(html).not.toMatch(/Cloudflare|Anthropic|Discord/);
      expect(page.headers.get("Content-Security-Policy")).toContain("form-action 'self'");
    }
    for (const [method, path, body] of [
      ["GET", "/api/settings"],
      ["GET", "/static/settings.js"],
      ["GET", "/api/inbox"],
      ["POST", "/api/settings/values", { values: { "digest.style_prompt": "x" } }],
      ["POST", "/api/account/link", { purpose: "export" }],
    ]) {
      const refused = await call(path, { method, session, formOf: method === "POST" ? session : undefined, body });
      expect(refused.status, path).toBe(409);
      expect((await refused.json()).reason).toBe("deletion_pending");
    }
    expect(rowsIn("alpha", "SELECT key, value FROM settings ORDER BY key")).toEqual(settings);
  });

  it("takes no vote, no source decision and no mail, and downloads no export, while it is pending", async () => {
    let exportToken;
    const { session } = await confirmed(async (asking) => {
      exportToken = await linkFor("export", asking);
    });
    const download = await press("export", exportToken);
    expect(download.status).toBe(409);
    expect((await download.json()).reason).toBe("deletion_pending");
    const voteToken = await registry().voteToken(await tokenHash(session));
    const vote = (body) => call("/api/vote", { method: "POST", body, origin: "null", headers: { "X-Cyris-Vote": voteToken } });

    for (const body of [{ url: "https://news.example/a", vote: "up" }, { source: "Letter", decision: "keep" }]) {
      const refused = await vote(body);
      expect(refused.status).toBe(409);
      expect((await refused.json()).code).toBe("deletion_pending");
    }
    await worker.email(letter("Dropped"));
    expect(rowsIn("alpha", "SELECT id FROM newsletters")).toEqual([]);
    expect(registry().inboundAddress("alpha")).toMatchObject({ address: ALPHA_ADDRESS });
  });

  it("is neither polled nor run by the tick, is still backed up, and is still the operator's to read", async () => {
    await confirmed();
    registry().register("bravo", { status: "paused" });
    const poll = vi.spyOn(dbOf("alpha"), "pollRss");

    await worker.scheduled({ scheduledTime: AT.getTime() });

    expect(poll).not.toHaveBeenCalled();
    expect(registry().runs("alpha")).toEqual([]);
    const BACKUP = { keys: [], put: async (key) => BACKUP.keys.push(key), head: async () => null };
    await backupAll({ ...env, BACKUP }, { now: AT });
    expect(BACKUP.keys).toContain(backupKey("2026-12-02", "alpha"));
    expect((await call("/hosted/tenants/alpha/report", { operator: true })).status).toBe(200);
    // The operator's curl sends no Origin.
    expect((await call("/hosted/tenants/alpha/register?status=active", { method: "POST", operator: true, origin: null })).status).toBe(400);
    expect(registry().tenant("alpha").status).toBe("pending_deletion");
  });

  it("is cancelled from the pending page, giving back everything and the status it had", async () => {
    registry().register("alpha", { status: "paused" });
    const { session } = await confirmed();

    const stale = await call("/account/cancel", { method: "POST", session, form: { form_token: "0".repeat(64) } });
    expect(stale.status).toBe(303);
    expect(stale.headers.get("Location")).toBe("/");
    expect(registry().tenant("alpha").status).toBe("pending_deletion");

    const cancelled = await call("/account/cancel", { method: "POST", session, form: { form_token: await formToken(session) } });

    expect(cancelled.status).toBe(303);
    expect(cancelled.headers.get("Location")).toBe("/settings#cancelled");
    expect(registry().tenant("alpha")).toMatchObject({ status: "paused", status_before_deletion: null, deletion_due_at: null });
    const settings = await call("/settings", { session });
    expect(settings.status).toBe(200);
    expect(await settings.text()).not.toContain("Account paused");
    expect((await call("/api/settings", { session })).status).toBe(200);
    await worker.email(letter("Back"));
    expect(rowsIn("alpha", "SELECT subject FROM newsletters")).toEqual([{ subject: "Back" }]);
  });

  it("reminds the reader once, the configured days before it is due", async () => {
    await confirmed();
    registry().register("bravo", { status: "paused" });
    const sent = bound.MAIL.sent.length;
    const reminderAt = DUE.getTime() - LEGAL.deletion_reminder_days * DAY_MS;

    vi.setSystemTime(new Date(reminderAt - 60 * 60 * 1000));
    await worker.scheduled();
    expect(bound.MAIL.sent.length).toBe(sent);

    vi.setSystemTime(new Date(reminderAt));
    await worker.scheduled();
    vi.setSystemTime(new Date(reminderAt + 60 * 60 * 1000));
    await worker.scheduled();

    expect(bound.MAIL.sent.length).toBe(sent + 1);
    expect(bound.MAIL.sent.at(-1)).toMatchObject({ to: "ana@example.com", subject: `Reminder: your cyris account will be deleted from ${DUE.toISOString().slice(0, 10)}` });
    expect(registry().tenant("alpha").deletion_reminded_at).toBe(new Date(reminderAt).toISOString().replace(".000Z", "+00:00"));
  });

  it("is done by the tick once due, as the operator's deletion is, recorded under the tick's name", async () => {
    const { session } = await confirmed();
    registry().register("bravo", { status: "paused" });
    vi.setSystemTime(new Date(DUE.getTime() - 1000));
    await worker.scheduled();
    expect(registry().tenant("alpha").status).toBe("pending_deletion");

    vi.setSystemTime(DUE);
    await worker.scheduled();

    expect(registry().tenant("alpha").status).toBe("deleted");
    expect(dbOf("alpha").tables()).toEqual({});
    expect(registry().inboundAddress("alpha")).toBeNull();
    expect(registry().members("alpha")).toEqual([]);
    expect(registry().audit("alpha").accesses.map(({ identity, method, path }) => [identity, method, path])).toEqual([
      [TICK_IDENTITY, "TICK", "/hosted/tenants/alpha/delete"],
    ]);
    const after = await call("/", { session });
    expect(after.status).toBe(302);
    const sent = bound.MAIL.sent.length;
    await call("/login", { method: "POST", form: { email: "ana@example.com" } });
    expect(bound.MAIL.sent.length).toBe(sent);
    expect(registry().tenant("bravo").status).toBe("paused");
    expect(dbOf("bravo").tables()).not.toEqual({});
  });

  it("waits for a run the queue still holds, and is done at the next tick after it", async () => {
    await confirmed();
    registry().register("bravo", { status: "paused" });
    registry().ctx.storage.sql.exec(
      "INSERT INTO runs (tenant_id, period, date, origin, state, attempts, queued_at, started_at) VALUES ('alpha', 'morning', '2026-12-15', 'operator', 'running', 1, ?, ?)",
      "2026-12-15T23:00:00+00:00",
      "2026-12-15T23:00:00+00:00",
    );

    vi.setSystemTime(DUE);
    await worker.scheduled();
    expect(registry().tenant("alpha").status).toBe("pending_deletion");

    registry().ctx.storage.sql.exec("UPDATE runs SET state = 'ok', ended_at = started_at WHERE tenant_id = 'alpha'");
    vi.setSystemTime(new Date(DUE.getTime() + 60 * 60 * 1000));
    await worker.scheduled();
    expect(registry().tenant("alpha").status).toBe("deleted");
  });

  // A cancel that lands after the tick listed the pending tenants and before it acted on alpha.
  function cancelAfterListing() {
    const list = TenantRegistry.prototype.tenants;
    const cancels = [];
    vi.spyOn(TenantRegistry.prototype, "tenants").mockImplementation(function (options) {
      const rows = list.call(this, options);
      if (options?.status === "pending_deletion" && !cancels.length) cancels.push(this.cancelDeletion("alpha"));
      return rows;
    });
    return cancels;
  }

  it("keeps a cancel that lands while the tick settles a due deletion", async () => {
    await confirmed();
    registry().register("bravo", { status: "paused" });
    vi.setSystemTime(new Date(DUE.getTime() + 60 * 1000));
    const cancels = cancelAfterListing();

    await worker.scheduled();

    expect(cancels[0].tenant.status).toBe("active");
    expect(registry().tenant("alpha").status).toBe("active");
    expect(dbOf("alpha").tables()).not.toEqual({});
    expect(registry().audit("alpha").accesses).toEqual([]);
  });

  it("mails no reminder for a deletion cancelled while the tick settles it", async () => {
    await confirmed();
    registry().register("bravo", { status: "paused" });
    vi.setSystemTime(new Date(DUE.getTime() - LEGAL.deletion_reminder_days * DAY_MS));
    const sent = bound.MAIL.sent.length;
    cancelAfterListing();

    await worker.scheduled();

    expect(bound.MAIL.sent.length).toBe(sent);
    expect(registry().tenant("alpha")).toMatchObject({ status: "active", deletion_reminded_at: null });
  });

  it("erases at a later tick what a failed erase left, recording each try, until it is done", async () => {
    await confirmed();
    registry().register("bravo", { status: "paused" });
    vi.spyOn(TenantDb.prototype, "erase").mockRejectedValueOnce(new Error("storage hiccup"));

    vi.setSystemTime(DUE);
    await worker.scheduled();
    expect(registry().tenant("alpha")).toMatchObject({ status: "deleted", erased_at: null });
    expect(dbOf("alpha").tables()).not.toEqual({});

    const next = new Date(DUE.getTime() + 60 * 60 * 1000);
    vi.setSystemTime(next);
    await worker.scheduled();
    vi.setSystemTime(new Date(next.getTime() + 60 * 60 * 1000));
    await worker.scheduled();

    expect(dbOf("alpha").tables()).toEqual({});
    expect(registry().tenant("alpha").erased_at).toBe(next.toISOString().replace(".000Z", "+00:00"));
    expect(registry().audit("alpha").accesses.map(({ identity, method, path, at }) => [identity, method, path, at])).toEqual([
      [TICK_IDENTITY, "TICK", "/hosted/tenants/alpha/delete", DUE.toISOString().replace(".000Z", "+00:00")],
      [TICK_IDENTITY, "TICK", "/hosted/tenants/alpha/delete", next.toISOString().replace(".000Z", "+00:00")],
    ]);
  });

  it("erases at the next tick what the operator's deletion left when its erase failed", async () => {
    registry().register("alpha", { status: "paused" });
    vi.spyOn(TenantDb.prototype, "erase").mockRejectedValueOnce(new Error("storage hiccup"));
    await call("/hosted/tenants/bravo/delete", { method: "POST", operator: true, origin: null }).catch(() => null);
    expect(registry().tenant("bravo")).toMatchObject({ status: "deleted", erased_at: null });
    expect(dbOf("bravo").tables()).not.toEqual({});

    await worker.scheduled();

    expect(dbOf("bravo").tables()).toEqual({});
    expect(registry().tenant("bravo").erased_at).toBe("2026-12-02T06:00:00+00:00");
    expect(registry().audit("bravo").accesses.map(({ identity, method }) => [identity, method])).toEqual([
      [OPERATOR, "POST"],
      [TICK_IDENTITY, "TICK"],
    ]);
  });
});

describe("signing out of every device", () => {
  it("ends every session of the reader's tenant, this one with it, and leaves another tenant's", async () => {
    const first = await signIn("ana@example.com");
    vi.setSystemTime(new Date(AT.getTime() + 2 * 60 * 1000));
    const second = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");

    const stale = await call("/api/account/sign-out", { method: "POST", session: first, formOf: bea });
    expect(stale.status).toBe(403);
    const ended = await call("/api/account/sign-out", { method: "POST", session: first, formOf: first });

    expect(ended.status).toBe(200);
    expect(await ended.json()).toEqual({ ok: true, ended: 2 });
    expect(ended.headers.get("Set-Cookie")).toMatch(new RegExp(`^${SESSION_COOKIE}=; Max-Age=0`));
    for (const session of [first, second]) {
      const page = await call("/", { session });
      expect(page.status).toBe(302);
      expect(page.headers.get("Location")).toBe("/login");
    }
    expect((await call("/api/settings", { session: bea })).status).toBe(200);
  });
});

describe("disconnecting every AI tool", () => {
  it("ends the tenant's connection stamp and MCP token, keeps every session, and leaves another tenant's", async () => {
    const ana = await signIn("ana@example.com");
    const bea = await signIn("bea@example.com");
    for (const tenant of ["alpha", "bravo"]) tenantRegistry(env).issueMcpToken(tenant, (tenant === "alpha" ? "a" : "b").repeat(64));
    const stamps = { alpha: (await tenantRegistry(env).connectionStamp(await tokenHash(ana))).stamp, bravo: (await tenantRegistry(env).connectionStamp(await tokenHash(bea))).stamp };

    const stale = await call("/api/account/disconnect-tools", { method: "POST", session: ana, formOf: bea });
    expect(stale.status).toBe(403);
    expect(tenantRegistry(env).mcpTenant("a".repeat(64))).toMatchObject({ tenant: "alpha" });
    const done = await call("/api/account/disconnect-tools", { method: "POST", session: ana, formOf: ana });

    expect(done.status).toBe(200);
    expect(await done.json()).toEqual({ ok: true, connections: 1, mcp_tokens: 1, note: EN["settings.ai_tools_disconnected"] });
    expect(await tenantRegistry(env).connectionStatus("alpha", stamps.alpha)).toBeNull();
    expect(await tenantRegistry(env).connectionStatus("bravo", stamps.bravo)).toBe("active");
    expect(done.headers.get("Set-Cookie")).toBeNull();
    expect(tenantRegistry(env).mcpTenant("a".repeat(64))).toBeNull();
    expect(tenantRegistry(env).mcpTenant("b".repeat(64))).toMatchObject({ tenant: "bravo" });
    for (const session of [ana, bea]) expect((await call("/api/settings", { session })).status).toBe(200);
  });

  it("is the AI tools category's danger button, which posts to it", () => {
    for (const page of Object.values(BUILT.pages)) expect(page.html).toContain('<button class="btn danger" type="button" id="disconnect-tools">');
    expect(BUILT.files["/static/settings.js"].body).toContain('post("/api/account/disconnect-tools")');
  });
});

describe("the settings page's Account category", () => {
  it("is the hosted page's seventh category, with its three actions, and its script spends a link only on a press", () => {
    for (const page of Object.values(BUILT.pages)) {
      expect(page.html).toContain('<a class="label" href="#account" data-tab="account">');
      for (const id of ["export-ask", "sign-out-all", "delete-open", "delete-ask", "delete-confirm", "export-download"]) {
        expect(page.html).toContain(`id="${id}"`);
      }
      expect(page.html).toContain(`data-grace-days="${LEGAL.deletion_grace_days}"`);
    }
    const script = BUILT.files["/static/settings.js"].body;
    expect(script).toContain('post("/api/account/link", {purpose})');
    expect(script).toContain('post("/api/account/sign-out")');
    expect(script).toContain("history.replaceState(null, \"\", `${location.pathname}#account`)");
    expect(script).toContain("armTimer = setTimeout(disarm, 3000)");
  });
});

describe("the operator's alert for an account mail that was not sent", () => {
  const WEBHOOK = "https://discord.com/api/webhooks/1/operator-token";

  it("is posted once for a link that fails, naming its kind and tenant, and the ask still answers 502 account.refused_mail", async () => {
    mailAlertThrottle.reset();
    const session = await signIn("ana@example.com");
    const posts = [];
    env[OPERATOR_WEBHOOK] = WEBHOOK;
    const certs = globalThis.fetch;
    vi.stubGlobal("fetch", async (url, init) => {
      if (url !== WEBHOOK) return certs(url, init);
      posts.push(JSON.parse(init.body).content);
      return new Response(null, { status: 204 });
    });
    const mailed = bound.MAIL.sent.length;
    env.MAIL = { send: async () => Promise.reject(Object.assign(new Error("refused ana@example.com"), { code: "E_RECIPIENT_NOT_ALLOWED" })) };

    const asked = await ask(session, "delete");

    expect(asked.status).toBe(502);
    expect(await asked.json()).toMatchObject({ ok: false, reason: "mail" });
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain(`[alpha] ${WORDING.mail_failed}`);
    expect(posts[0]).toContain(WORDING.mail_kinds.account_delete);
    expect(posts[0]).not.toMatch(/ana@example\.com|E_RECIPIENT|https?:\/\/app\.cyris/);
    expect(bound.MAIL.sent).toHaveLength(mailed);

    posts.length = 0;
    env.MAIL = bound.MAIL;
    expect((await ask(session, "export")).status).toBe(200);
    expect(posts).toEqual([]);
  });

  it("is posted once a window for a reminder that fails at every tick, and again after it", async () => {
    mailAlertThrottle.reset();
    const session = await signIn("ana@example.com");
    vi.setSystemTime(new Date(Date.now() + 2 * 60 * 1000));
    const token = await linkFor("delete", session);
    vi.setSystemTime(AT);
    expect((await press("delete", token)).status).toBe(200);
    registry().register("bravo", { status: "paused" });
    const posts = [];
    env[OPERATOR_WEBHOOK] = WEBHOOK;
    const certs = globalThis.fetch;
    vi.stubGlobal("fetch", async (url, init) => {
      if (url !== WEBHOOK) return certs(url, init);
      posts.push(JSON.parse(init.body).content);
      return new Response(null, { status: 204 });
    });
    env.MAIL = { send: async () => Promise.reject(Object.assign(new Error("refused"), { code: "E_RECIPIENT_NOT_ALLOWED" })) };
    const reminderAt = DUE.getTime() - LEGAL.deletion_reminder_days * DAY_MS;
    const tick = async (at) => {
      vi.setSystemTime(new Date(at));
      await worker.scheduled();
    };

    await tick(reminderAt);
    await tick(reminderAt + 60 * 60 * 1000 - 2000);
    await tick(reminderAt + 30 * 60 * 1000);

    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain(`[alpha] ${WORDING.mail_failed}`);
    expect(posts[0]).toContain(WORDING.mail_kinds.deletion_reminder);
    expect(registry().tenant("alpha").deletion_reminded_at).toBeNull();

    await tick(reminderAt + MAIL_ALERT_WINDOW_MS);

    expect(posts).toHaveLength(2);
  });
});
