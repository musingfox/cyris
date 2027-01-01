import { afterEach, beforeEach, describe, it, expect } from "vitest";
import { createHash } from "node:crypto";
import { env } from "cloudflare:workers";
import EN from "../../../src/cyris/locales/en.json" with { type: "json" };
import ZH_HANT from "../../../src/cyris/locales/zh-Hant.json" with { type: "json" };
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import PALETTES from "../../../src/cyris/adapters/output/palettes.json" with { type: "json" };
import POLICY from "../src/hosted_settings_policy.json" with { type: "json" };
import worker from "../src/hosted.js";
import { AUDIT_KEPT_DAYS } from "../src/hosted_audit.js";
import { PRIVATE_HEADERS } from "../src/hosted_pages.js";
import BUILT from "../src/shared_settings.build.json" with { type: "json" };
import { CONSENT_TTL_MS, GOOGLE_FLOW_TTL_MS, RESUME_TTL_MS, SESSION_COOKIE, SESSION_TTL_MS } from "../src/hosted_session.js";
import { namespace, registryNamespace } from "./sql_storage.js";

// The hosted Worker's entry, hosted.js, over a real registry: the pages must answer before any
// sign-in, so no session, Access JWT or mail binding is given. (Chrome language by session or
// Accept-Language: hosted_feedback.test.js.)
// The hosted Worker's reader host, and its operator host, which serves only the operator's routes.
const DOMAIN = "app.cyris.example";
const OPERATOR_DOMAIN = "ops.cyris.example";
const ORIGIN = `https://${DOMAIN}`;
const PAGES = { "/privacy": "privacy.", "/terms": "terms." };

let bound;

beforeEach(() => {
  bound = { REGISTRY: registryNamespace(), TENANT_DB: namespace() };
  Object.assign(env, bound, { CYRIS_STORE_HOSTED_READER_HOST: DOMAIN, CYRIS_STORE_HOSTED_OPERATOR_HOST: OPERATOR_DOMAIN });
});

afterEach(() => {
  for (const key of Object.keys(env)) delete env[key];
});

const call = (path, { method = "GET", headers = {} } = {}) =>
  worker.fetch(new Request(`${ORIGIN}${path}`, { method, headers }), env, { waitUntil: () => {} });

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// The text between a message's placeholders, as the page escapes it: what a page that shows the
// message must contain, whatever the placeholders were given.
const fragments = (message) =>
  message
    .split(/\{\$\w+\}/)
    .map((part) => part.trim())
    .filter(Boolean)
    .map(escape);

// One language's block of a page: its <article lang>.
const block = (html, tag) => new RegExp(`<article class="doc" id="${tag}" lang="${tag}">(.*?)</article>`, "s").exec(html)?.[1];

// docs/design/ui-language.md §2: dark-1 on :root, each other palette on its data-theme, and light-1
// where the system asks for light and the reader chose none.
const PALETTE_RULES = [
  ["dark-1", ":root"],
  ["dark-2", ':root[data-theme="dark-2"]'],
  ["light-1", ':root[data-theme="light-1"]'],
  ["light-2", ':root[data-theme="light-2"]'],
  ["light-1", "@media (prefers-color-scheme: light){:root:not([data-theme])"],
];

describe("the Worker's own sheets", () => {
  it.each(["/privacy", "/login"])("give %s every palette, each with every colour its rules use", async (path) => {
    const style = /<style>(.*?)<\/style>/s.exec(await (await call(path)).text())[1];
    const used = [...new Set([...style.matchAll(/var\(--([\w-]+)\)/g)].map((m) => m[1]))].filter((name) => name in PALETTES["dark-1"]);
    expect(used.length).toBeGreaterThan(0);

    for (const [palette, selector] of PALETTE_RULES) {
      const body = style.split(`${selector}{`).slice(1).map((rest) => rest.split("}")[0]).join(";");
      const declared = Object.fromEntries(body.split(";").map((d) => [d.slice(0, d.indexOf(":")), d.slice(d.indexOf(":") + 1)]));
      const scheme = palette.startsWith("light") ? "light" : "dark";
      expect({ selector, scheme: declared["color-scheme"], ...Object.fromEntries(used.map((n) => [n, declared[`--${n}`]])) }).toEqual({
        selector,
        scheme,
        ...Object.fromEntries(used.map((n) => [n, PALETTES[palette][n]])),
      });
    }
  });
});

describe("the privacy policy and terms", () => {
  it.each(Object.keys(PAGES))("answer GET %s with HTML to a request with no session", async (path) => {
    const response = await call(path);

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Type")).toBe("text/html; charset=utf-8");
    expect(response.headers.get("Set-Cookie")).toBeNull();
    expect(await response.text()).toMatch(/^<!doctype html><html lang="en">/);
  });

  it.each(Object.keys(PAGES))("answer %s to a stale session as to none, reading no session", async (path) => {
    const response = await call(path, { headers: { Cookie: `${SESSION_COOKIE}=${"x".repeat(43)}` } });

    expect(response.status).toBe(200);
    // A /t/ request with this cookie would clear it; the legal pages never look at it.
    expect(response.headers.get("Set-Cookie")).toBeNull();
  });

  it.each(Object.keys(PAGES))("carry %s the sign-in pages' private headers, uncached", async (path) => {
    const [page, signIn] = [await call(path), await call("/login")];

    for (const [name, value] of Object.entries(PRIVATE_HEADERS)) {
      expect(page.headers.get(name)).toBe(value);
      expect(page.headers.get(name)).toBe(signIn.headers.get(name));
    }
    expect(page.headers.get("Cache-Control")).toBe("no-store");
  });

  it.each(Object.keys(PAGES))("serve %s under a policy that runs no script but the theme's and allows only its own style", async (path) => {
    const response = await call(path);
    const html = (await response.text()).replace(BUILT.theme_script.html, "");
    const policy = response.headers.get("Content-Security-Policy");
    const style = /<style>(.*?)<\/style>/s.exec(html)[1];
    const hash = createHash("sha256").update(style).digest("base64");

    expect(policy.split("; ")).toEqual([
      "default-src 'none'",
      `script-src '${BUILT.theme_script.hash}'`,
      `style-src 'sha256-${hash}'`,
      "form-action 'none'",
      "base-uri 'none'",
      "frame-ancestors 'none'",
    ]);
    expect(html).not.toMatch(/<script|<link|<img|<form|\sstyle="/);
    expect(html).not.toMatch(/https?:\/\//);
  });

  it.each(Object.keys(PAGES))("answer HEAD %s with the page's headers and no body", async (path) => {
    const response = await call(path, { method: "HEAD" });

    expect(response.status).toBe(200);
    expect(response.headers.get("Content-Security-Policy")).toMatch(/^default-src 'none'/);
    expect(await response.text()).toBe("");
  });

  it.each(["POST", "PUT", "DELETE", "PATCH"])("refuse %s on both pages", async (method) => {
    for (const path of Object.keys(PAGES)) {
      const response = await call(path, { method });

      expect(response.status).toBe(405);
      expect(response.headers.get("Allow")).toBe("GET, HEAD");
      expect(response.headers.get("X-Robots-Tag")).toBe(PRIVATE_HEADERS["X-Robots-Tag"]);
    }
  });
});

describe("the two languages of a legal page", () => {
  it.each(Object.entries(PAGES))("show %s in Traditional Chinese first, then in English", async (path, prefix) => {
    const html = await (await call(path)).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];
    // The description is the head's, in the page's English chrome (below); every other key is a block's.
    const keys = Object.keys(EN).filter((key) => key.startsWith(prefix) && key !== `${prefix}description`);

    expect(keys.length).toBeGreaterThan(5);
    expect(html.indexOf('lang="zh-Hant">')).toBeLessThan(html.indexOf('<article class="doc" id="en"'));
    for (const key of keys) {
      expect(ZH_HANT[key]?.source, key).toBe(EN[key]);
      for (const part of fragments(ZH_HANT[key].text)) expect(chinese, key).toContain(part);
      for (const part of fragments(EN[key])) expect(english, key).toContain(part);
    }
  });

  it.each(Object.keys(PAGES))("say on %s, in both languages, that the Chinese text prevails", async (path) => {
    const html = await (await call(path)).text();
    const notice = /<div class="notice">(.*?)<\/div>/s.exec(html)[1];

    expect(notice).toContain(`<p lang="zh-Hant">${escape(ZH_HANT["legal.prevails"].text)}</p>`);
    expect(notice).toContain(`<p lang="en">${escape(EN["legal.prevails"])}</p>`);
    expect(html.indexOf(notice)).toBeLessThan(html.indexOf("<article"));
  });

  it.each(Object.entries(PAGES))("title %s with the authoritative heading, its translation beside it", async (path, prefix) => {
    const html = await (await call(path)).text();
    const [original, translation] = [ZH_HANT[`${prefix}title`].text, EN[`${prefix}title`]];

    expect(html).toContain(`<h1 class="display" lang="zh-Hant">${original}</h1>`);
    expect(html).toContain(`<p class="heading" lang="en">${translation}</p>`);
    expect(html).toContain(`<title>${original} · ${translation}</title>`);
    expect(html).toContain(`<meta name="description" content="${escape(EN[`${prefix}description`])}">`);
  });
});

describe("what the privacy policy states", () => {
  it("names the session cookie and its lifetime as the Worker sets them", async () => {
    const html = await (await call("/privacy")).text();
    const days = SESSION_TTL_MS / (24 * 60 * 60 * 1000);

    for (const tag of ["zh-Hant", "en"]) {
      expect(block(html, tag)).toContain(SESSION_COOKIE);
      expect(block(html, tag)).toMatch(new RegExp(`\\b${days} (天|days)`));
    }
  });

  it("gives the backup's retention as the operator sets it, on the cloud host's storage and the operator's computer", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain(`to the cloud host&#39;s storage as a backup. We set each export to expire ${LEGAL.backup_days} days after it is uploaded`);
    expect(chinese).toContain(`匯出到雲端服務供應商的儲存空間作為備份，我們把每份匯出檔設定為上傳 ${LEGAL.backup_days} 天後到期`);
    expect(html).not.toMatch(/backblaze|\bB2\b/i);
  });

  // scripts/pull_hosted_backup.py deletes a local set on the `backup_days`th day after its date,
  // and refuses to run unless FileVault encrypts it (ADR-0066, docs/hosted-tenants.md §11.5).
  it("says each daily backup's copy on the operator's computer is encrypted and deleted by backup_days", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("A copy of each day&#39;s backup is also kept on the operator&#39;s own computer, whose disk is encrypted");
    expect(english).toContain(`we delete each copy at the latest ${LEGAL.backup_days} days after the date of its backup`);
    expect(chinese).toContain("每天的備份也會在營運者自己的電腦上保留一份複本，該電腦的磁碟經過加密");
    expect(chinese).toContain(`每份複本最遲在備份日期後第 ${LEGAL.backup_days} 天刪除`);
    for (const tag of ["zh-Hant", "en"]) expect(block(html, tag)).not.toMatch(/FileVault|Mac\b|Apple/);
  });

  it("gives a deleted row's longest stay in the backups as the export's lifetime and R2's removal", async () => {
    const html = await (await call("/privacy")).text();
    // R2 removes an expired object typically within 24 hours, so "within 30 days" was a day short.
    const most = LEGAL.backup_days + Math.ceil(LEGAL.backup_removal_hours / 24);

    expect(most).toBeGreaterThan(LEGAL.backup_days);
    expect(block(html, "en")).toContain(`within ${LEGAL.backup_removal_hours} hours of that`);
    expect(block(html, "en")).toContain(`for up to about ${most} days`);
    expect(block(html, "zh-Hant")).toContain(`保留約 ${most} 天`);
    expect(html).not.toMatch(/leaves the backups within|從備份中消失/);
  });

  it("states how long a deletion takes, and how long the cloud host keeps the logs", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain(`we finish within ${LEGAL.deletion_days} days of your request`);
    expect(chinese).toContain(`收到請求後 ${LEGAL.deletion_days} 天內完成`);
    expect(english).toContain(`The cloud host keeps these logs for up to ${LEGAL.log_days} days`);
    expect(chinese).toContain(`雲端服務供應商保存這些日誌最長 ${LEGAL.log_days} 天`);
  });

  it("deletes on a request, on the end of access, and after a reminded spell without a sign-in", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];
    const { deletion_days: days, inactive_months: months, inactive_reminder_days: reminder } = LEGAL;

    expect(english).toContain(`We delete it within ${days} days after you ask us to (see “Your rights”) or after we end your access.`);
    expect(english).toContain(`once you have gone ${months} months without signing in: ${reminder} days before that`);
    expect(english).toContain("signing in once starts the count again");
    // The registry records the date of each sign-in, so the policy no longer says the count has not started.
    expect(english).not.toContain("does not yet record the date you last signed in");
    expect(english).toContain("the date you last signed in,");
    expect(chinese).toContain(`我們終止您的使用權限時，我們會在其後 ${days} 天內刪除`);
    expect(chinese).toContain(`您連續 ${months} 個月沒有登入時，我們也會刪除：屆滿前 ${reminder} 天`);
    expect(chinese).not.toContain("還不記錄您最後一次登入的日期");
    expect(chinese).toContain("您最後一次登入的日期，");
    expect(english).toContain(`If the beta is to end, we tell you at least ${LEGAL.end_notice_days} days before`);
  });

  it("says the registry keeps whether and when a reader turned the issue mail off, in both languages", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("whether and when you turned the issue mail off.");
    expect(chinese).toContain("您是否關閉、何時關閉精選郵件。");
    expect(EN["privacy.kept_account"]).toBe(
      "Your email address, the digest it may sign in to, when you were invited or signed up, the date you last signed in, and whether and when you turned the issue mail off.",
    );
  });

  it("sends a reader to the settings page for a copy or a deletion, with the deletion's grace period", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];
    const grace = LEGAL.deletion_grace_days;

    expect(english).not.toContain("There is no page for this yet");
    expect(chinese).not.toContain("目前還沒有可自行處理的頁面");
    expect(english).toContain("You can download a copy of your data, or ask to delete it, yourself under Account on your settings page");
    expect(english).toContain(`everything in your digest pauses for ${grace} days, and you can sign in and cancel until they are up`);
    expect(chinese).toContain("您可以在設定頁的「帳號」自行下載資料的複本，或要求刪除");
    expect(chinese).toContain(`您精選摘要的一切暫停 ${grace} 天，期間您可以登入並取消`);
    expect(grace).toBeLessThan(LEGAL.deletion_days);
  });

  // The settings page's Account category lists the same (account.stays_*).
  it("names what a deletion leaves behind, by category", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    for (const left of [
      "the daily backups",
      "the service's logs",
      "what services outside cyris received (see “Who else receives it”)",
      "the run records, AI spend and schedule kept under your digest's id, and the delivery record of each issue we mailed (whether it was sent, why it failed if it did, how many tries, and when)",
      "the record of each access by the operator's tools",
    ]) {
      expect(english).toContain(escape(left));
    }
    for (const left of [
      "每日備份",
      "服務日誌",
      "cyris 以外的服務收到的資訊（見「還有誰會收到」）",
      "以精選摘要代號記錄的執行紀錄、AI 費用與排程，以及我們寄出的每一期的寄送紀錄（是否寄出、若失敗的原因、嘗試次數與時間）",
      "營運者工具每次存取的紀錄",
    ]) {
      expect(chinese).toContain(left);
    }
    // A failed run's alert is a message in the operator's channel, not a row the registry keeps.
    expect(english).not.toContain("failed-run alerts");
    expect(chinese).not.toContain("執行失敗警示");
  });

  it("names the delivery record of a mailed issue, and says it holds no address or mail", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain(
      "For each issue we mail, we also keep a record of the mailing: whether it was sent, why it failed if it did, how many tries it took, and when. It holds no email address and no mail content.",
    );
    expect(chinese).toContain("我們寄出的每一期也會留下一筆寄送紀錄：是否寄出、若失敗的原因、嘗試次數與時間。其中不含電子郵件地址，也不含郵件內容。");
  });

  it("names the list that keeps a revoked address from signing up again, and that an own deletion adds nothing to it", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("on a list that keeps that address from signing up again by itself");
    expect(english).toContain("Deleting your own account does not put your address on it.");
    expect(english).toContain("the list of addresses kept from signing up");
    expect(chinese).toContain("使該地址無法自行再次註冊");
    expect(chinese).toContain("不得自行註冊的地址名單");
  });

  it("answers a request within the periods of the Act's Article 13", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];
    const { see, change } = LEGAL.answer_days;

    expect(english).toContain(`within ${see} days, and a request to complete, correct or stop within ${change} days`);
    expect(english).toContain(`at most ${see} and ${change} more days`);
    expect(chinese).toContain(`會在 ${see} 天內答覆`);
    expect(chinese).toContain(`會在 ${change} 天內答覆`);
  });

  it("promises a mail to the reader once it learns of a security incident", async () => {
    const html = await (await call("/privacy")).text();

    // 個資法第 12 條 runs from 知悉 (learning of it), not from an investigation's end.
    expect(block(html, "en")).toContain("When we learn that your personal data has been stolen");
    expect(block(html, "zh-Hant")).toContain("我們知悉您的個人資料被竊取");
  });

  it.each(Object.keys(PAGES))("link every contact address on %s as mail, in both languages", async (path) => {
    const html = await (await call(path)).text();

    for (const tag of ["zh-Hant", "en"]) {
      for (const address of Object.values(LEGAL.contacts)) {
        expect(block(html, tag)).toContain(`<a href="mailto:${address}">${address}</a>`);
      }
    }
  });
});

describe("who else receives a reader's data", () => {
  // The provider within a category may change, so neither page names one (product owner, 2026-12-02).
  const NAMES = [/Cloudflare/i, /Anthropic/i, /Discord/i, /Google/i, /Turnstile/i, /Workers Logs/i, /\bR2\b/i, /Claude/i, /Haiku/i];
  // Google and Claude are the exceptions, since the sign-in's own buttons name them (ADR-0103,
  // ADR-0105): these messages name them, and no other sentence does. The deletion and retention
  // paragraphs name Claude for the one thing it does differently from every other row.
  const GOOGLE_MESSAGES = ["privacy.kept_google", "privacy.recipient_google", "privacy.cookies"];
  const CLAUDE_MESSAGES = ["privacy.kept_claude", "privacy.recipient_claude", "privacy.cookies", "privacy.deletion", "privacy.retention"];
  const withoutGoogle = (html) =>
    [...GOOGLE_MESSAGES, ...CLAUDE_MESSAGES]
      .flatMap((key) => [...fragments(EN[key]), ...fragments(ZH_HANT[key].text)])
      .reduce((left, part) => left.replaceAll(part, ""), html);

  it.each(Object.keys(PAGES))("names no provider, product or model on %s, in either language or its head", async (path) => {
    const html = withoutGoogle(await (await call(path)).text());
    const model = new RegExp(POLICY.model.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i");

    for (const name of [...NAMES, model]) {
      for (const tag of ["zh-Hant", "en"]) expect(block(html, tag), `${tag} ${name}`).not.toMatch(name);
      expect(html, `${path} ${name}`).not.toMatch(name);
    }
  });

  it("names Google, whose button the sign-in shows, as what Google sign-in keeps and as a recipient, in both languages", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    for (const key of GOOGLE_MESSAGES) {
      for (const part of fragments(EN[key])) expect(english).toContain(part);
      for (const part of fragments(ZH_HANT[key].text)) expect(chinese).toContain(part);
    }
    expect(english).toContain(escape("Nothing else Google returns is kept: not the account's email address, name or picture. It is used only to sign you in."));
    expect(english).toContain("It is deleted when you unlink it on your settings page, when your address is taken off the list of readers, or when your account is deleted");
    expect(english).toContain("Google learns that you signed in to cyris with your Google account.");
    expect(chinese).toContain("Google 傳回的其他資料一概不保存，包括該帳號的電子郵件地址、名稱與頭像。它只用來讓您登入。");
    expect(chinese).toContain("Google 會得知您用您的 Google 帳號登入了 cyris。");
    // The kept item follows the sign-ins; the recipient is in the list of who else receives it.
    const items = [...english.matchAll(/<li>(.*?)<\/li>/gs)].map((m) => m[1]);
    expect(items.findIndex((item) => item.startsWith("A Google account, if you link one"))).toBe(items.findIndex((item) => item.startsWith("Your sign-ins:")) + 1);
    expect(items.some((item) => item.startsWith("If you choose Continue with Google"))).toBe(true);
  });

  it("names Anthropic, whose Claude button the sign-in shows, as what Claude sign-in keeps and as a recipient, in both languages", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    for (const key of ["privacy.recipient_claude"]) {
      for (const part of fragments(EN[key])) expect(english).toContain(part);
      for (const part of fragments(ZH_HANT[key].text)) expect(chinese).toContain(part);
    }
    // What is kept: the subject id with the address and the time, nothing else, deleted on unlink, at
    // once on a deletion request and with the rest of the data otherwise, and not in the backups.
    const kept = EN["privacy.kept_claude"].replace("{$grace}", String(LEGAL.deletion_grace_days));
    expect(english).toContain(escape(kept));
    expect(english).toContain("the id Claude gives that account (its subject id), kept with your email address and the time you linked it");
    expect(english).toContain("not the account&#39;s email address or name");
    expect(english).toContain(`It is also deleted at once when you confirm the deletion of your account, without waiting for the ${LEGAL.deletion_grace_days} days, and cancelling that deletion does not bring it back.`);
    expect(english).toContain("It is not in the daily backups.");
    expect(chinese).toContain("它不會放進每日備份。");
    expect(chinese).toContain(`不等 ${LEGAL.deletion_grace_days} 天的緩衝期結束，之後即使取消刪除也不會恢復`);
    expect(english).toContain("Anthropic, which runs Claude, learns that you signed in to cyris with your Claude account.");
    expect(chinese).toContain("經營 Claude 的 Anthropic 會得知您用您的 Claude 帳號登入了 cyris。");
    // The kept item follows Google's, and the recipient follows Google's too.
    const items = [...english.matchAll(/<li>(.*?)<\/li>/gs)].map((m) => m[1]);
    expect(items.findIndex((item) => item.startsWith("A Claude account, if you link one"))).toBe(items.findIndex((item) => item.startsWith("A Google account, if you link one")) + 1);
    expect(items.findIndex((item) => item.startsWith("If you choose Continue with Claude"))).toBe(items.findIndex((item) => item.startsWith("If you choose Continue with Google")) + 1);
  });

  it("says in the deletion and retention paragraphs that a Claude link goes at once and is not in the registry's backup", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("A Claude account linked to your address is the exception: it is deleted at once, when you confirm, and cancelling the deletion does not bring it back.");
    expect(chinese).toContain("連結到您地址的 Claude 帳號是例外：您一確認就立即刪除，之後即使取消刪除也不會恢復。");
    expect(english).toContain(`within ${LEGAL.backup_removal_hours} hours of that. The registry&#39;s export leaves out linked Claude accounts.`);
    expect(chinese).toContain("登記庫的匯出不含已連結的 Claude 帳號。");
  });

  it("names no Claude preview cookie: the preview address is gone, so the cookies sentence lists the session's and the two sign-in flows' alone", async () => {
    const html = await (await call("/privacy")).text();

    for (const tag of ["en", "zh-Hant"]) expect(block(html, tag), tag).not.toMatch(/claude_preview|preview address|預覽網址/);
  });

  it("is dated, in the one file that holds the date, no earlier than the day the Claude sign-in was added", () => {
    expect(LEGAL.updated).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(LEGAL.updated >= "2026-12-17").toBe(true);
  });

  it("names the cookies of a provider's sign-in and of connecting an AI tool, and their lifetimes, as the Worker sets them", async () => {
    const html = await (await call("/privacy")).text();
    const minutes = GOOGLE_FLOW_TTL_MS / 60_000;

    expect(block(html, "en")).toContain(
      `While you continue with Google or Claude, one cookie carries that sign-in to the provider and back, and one holds the provider&#39;s answer while you confirm which address to link, each lasting at most ${minutes} minutes. While you connect an AI tool, one cookie holds the tool&#39;s request while you sign in, for at most ${RESUME_TTL_MS / 60_000} minutes, and one ties your answer to the request you were shown, for at most ${CONSENT_TTL_MS / 60_000} minutes.`,
    );
    expect(block(html, "zh-Hant")).toContain(`每個最長保留 ${minutes} 分鐘`);
    expect(block(html, "zh-Hant")).toContain(`保存該工具的請求，最長保留 ${RESUME_TTL_MS / 60_000} 分鐘`);
  });

  it("names each recipient by its category, in both languages", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("The cloud host hosts the service and stores the data above, the logs and the daily backups included.");
    expect(english).toContain("A language model writes the summaries.");
    expect(english).toContain("goes to the operator through a message notification service.");
    expect(chinese).toContain("雲端服務供應商代管本服務並儲存上述資料，包括日誌與每日備份");
    expect(chinese).toContain("語言模型負責撰寫摘要。");
    expect(chinese).toContain("透過訊息通知服務送給營運者。");
  });

  // Every embedder call embeds titles: a run's vote_similarity.judge_by_votes while the reader's
  // switch is on, and the operator's `cyris --tenant <id> vote-sim|topic-sim|embed-compare`
  // (ADR-0036), which embed the tenant's stored titles whatever the switch says.
  it("says embedding models receive titles, not text, at a run with the switch on and at the operator's check", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("Embedding models receive titles of your digest&#39;s articles, not their text.");
    expect(english).toContain("Each run while Vote similarity is on (it is off by default)");
    expect(english).toContain("A similarity check the operator runs on your digest also sends titles of its articles.");
    expect(english).not.toContain("only if you turn on Vote similarity");
    expect(chinese).toContain("embedding 模型會收到您精選摘要中文章的標題，但不會收到內文。");
    expect(chinese).toContain("開啟「投票相似度」時（預設為關閉）");
    expect(chinese).toContain("營運者對您的精選摘要做相似度檢查時，也會送出其中文章的標題。");
    expect(chinese).not.toContain("只有在您於設定頁開啟「投票相似度」時");
  });

  // The settings page's Account category says the same (account.stays_outside).
  it("says what services outside cyris received is retained outside our control, in both languages", async () => {
    const html = await (await call("/privacy")).text();
    const outside = (tag, heading) =>
      new RegExp(`<section><h2 class="heading">${heading}</h2><ul>[^]*?</ul><p>(.*?)</p></section>`).exec(block(html, tag))?.[1];

    expect(outside("en", EN["privacy.recipients_heading"])).toBe(
      "We do not control how services outside cyris, including but not limited to language models, embedding models and message notifications, retain what they receive.",
    );
    expect(outside("zh-Hant", ZH_HANT["privacy.recipients_heading"].text)).toBe("cyris 以外的服務（包含但不限於語言模型、embedding 模型與訊息通知）如何留存收到的資訊，不在我們的管理範圍內。");
  });
});

describe("one reader to a digest", () => {
  it.each(Object.keys(PAGES))("is all %s assumes: no shared digest, no deletion only for a sole reader", async (path) => {
    const html = await (await call(path)).text();

    expect(html).not.toMatch(/more than one (invited )?reader|only reader|several readers|which reader/i);
    expect(html).not.toMatch(/不只一位|唯一的讀者|多位讀者|哪一位讀者/);
  });

  it("says so on the privacy policy, in both languages", async () => {
    const html = await (await call("/privacy")).text();

    expect(block(html, "en")).toContain("Each digest has one reader.");
    expect(block(html, "zh-Hant")).toContain("每份精選摘要只有一位讀者。");
  });
});

describe("changes and disputes", () => {
  it.each(Object.entries(PAGES))("mails the reader before a change to %s takes effect", async (path) => {
    const html = await (await call(path)).text();
    const days = LEGAL.notice_days;

    expect(block(html, "en")).toMatch(new RegExp(`write to the address you sign in with at least ${days} days before`));
    expect(block(html, "zh-Hant")).toContain(`生效至少 ${days} 天前`);
  });

  it("ends the beta only after a mailed notice, unless an urgent case stops it", async () => {
    const html = await (await call("/terms")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];
    const days = LEGAL.end_notice_days;

    expect(english).toContain(`We end the beta itself only after writing to the address you sign in with at least ${days} days before`);
    expect(english).toContain("Only an urgent case, such as a security incident or a requirement of the law");
    expect(english).toContain("we then write to you afterwards");
    expect(chinese).toContain(`本測試版本身的結束，我們會在至少 ${days} 天前寄信`);
    expect(chinese).toContain("並在事後寄信通知您");
    expect(html).not.toMatch(/without notice|不需事先通知/);
  });

  it("mails a reader whose access it ends, who may still ask for a copy", async () => {
    const html = await (await call("/terms")).text();

    expect(block(html, "en")).toContain("When we do, we write to tell you, and until your data is deleted you can still ask for a copy of it.");
    expect(block(html, "zh-Hant")).toContain("終止時我們會寄信通知您，資料刪除之前，您仍可要求取得複本。");
  });

  it("names no court of its own in the terms", async () => {
    const html = await (await call("/terms")).text();

    expect(html).toContain("the court is the one the laws of the Republic of China (Taiwan) name");
    expect(html).not.toMatch(/District Court|地方法院/);
  });

  it("mails ahead only a change that affects the reader, in both pages", async () => {
    const [privacy, terms] = [await (await call("/privacy")).text(), await (await call("/terms")).text()];
    const days = LEGAL.notice_days;

    expect(block(privacy, "en")).toContain(`If a change affects your rights, or how we collect, process or use your data, including what we collect and who receives it, we also write to the address you sign in with at least ${days} days`);
    expect(block(privacy, "zh-Hant")).toContain("變更若影響您的權利，或影響我們蒐集、處理或利用您資料的方式");
    expect(block(terms, "en")).toContain(`If a change affects your rights or obligations, we write to the address you sign in with at least ${days} days`);
    expect(block(terms, "zh-Hant")).toContain("變更若影響您的權利或義務");
  });

  it("lets the operator look at a digest when the law requires it", async () => {
    const html = await (await call("/privacy")).text();

    expect(block(html, "en")).toContain("to deal with abuse, or when the law requires it.");
    expect(block(html, "zh-Hant")).toContain("處理濫用行為，或依法律要求，才");
  });

  it("says each access by the operator's tools is recorded, and for how long, in both languages", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).not.toContain("do not yet keep a record");
    expect(english).toContain(
      "Each time the operator reads or changes your digest through the service&#39;s operator tools, the routine report above included, the service records it before they act: who used them, when, and what they asked for.",
    );
    // The daily backup's copies are read with Cloudflare's own tools, or on the operator's computer,
    // which no record covers.
    expect(english).toContain("A daily backup copy read directly from storage, or on the operator&#39;s own computer, outside those tools, is not recorded.");
    expect(english).toContain(`kept under your digest&#39;s id for ${AUDIT_KEPT_DAYS} days, also after a deletion`);
    expect(english).toContain("and the record of each access by the operator&#39;s tools, until its own period ends");
    expect(chinese).not.toContain("還不會記錄");
    expect(chinese).toContain("營運者每次透過服務的營運工具讀取或修改您的精選摘要（包括上述的例行報告），服務都會在動作之前留下紀錄");
    expect(chinese).toContain("直接從儲存空間或在營運者自己的電腦上讀取的每日備份複本不經過這些工具，不會留下紀錄。");
    expect(chinese).toContain(`保存 ${AUDIT_KEPT_DAYS} 天`);
    expect(chinese).toContain("以及營運者工具每次存取的紀錄");
  });

  it("says a query's values are masked, but not that the record can hold none of them", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).not.toContain("copies none of your data");
    expect(english).toContain("A database query is recorded by its shape, with its values masked, though a value the operator writes as a single word can stay in it.");
    expect(chinese).not.toContain("不會複製您的任何資料");
    expect(chinese).toContain("資料庫查詢只記錄其結構，其中的值會被遮蔽，但營運者寫成單一字詞的值可能留在紀錄中。");
  });

  it("lets the operator use a de-identified record of what readers follow and how they read, in the use section", async () => {
    const html = await (await call("/privacy")).text();
    // The section "What we use it for" opens with its heading, in each language's block.
    const section = (tag, heading) => new RegExp(`<section><h2 class="heading">${heading}</h2>(.*?)</section>`, "s").exec(block(html, tag))?.[1];
    const [chinese, english] = [section("zh-Hant", "資料的用途"), section("en", "What we use it for")];

    expect(english).toContain("to learn how each issue is read so as to improve the service, and to answer you.");
    expect(english).toContain(
      "We may also keep a de-identified record of what readers follow and how they read: the sources and topics their digests hold, and the reading record (the date and time of day an issue is opened, how many hours after the issue was made, whether an AI tool read it, how long it is read, which layers are reached and finished, how many links are opened), never linked to a reader&#39;s email address, to a digest&#39;s newsletter address or to a digest&#39;s id.",
    );
    expect(english).toContain(
      "This record is used to analyse how the service is used, and may be handed to analytics tools; the source record may also be used to fetch a public source once for everyone who follows it.",
    );
    expect(english).not.toContain("for two purposes only");
    expect(chinese).toContain("了解各期怎麼被閱讀，用來改善服務，以及回覆您的詢問");
    expect(chinese).toContain(
      "我們也可能保存讀者所追蹤內容與閱讀情形的去識別化紀錄：精選摘要所含的來源與主題，以及閱讀紀錄（打開的日期與時段、距該期產出幾小時、是否由 AI 工具讀取、看了多久、到過與看完哪幾層、點開幾個連結），絕不與讀者的電子郵件地址、精選摘要的電子報地址或精選摘要代號連結。",
    );
    expect(chinese).toContain("這份紀錄用於分析服務的使用情形，可能交給分析工具處理；來源紀錄另可用於讓同一個公開來源只抓取一次、供所有追蹤者共用。");
  });

  it("says in What we keep how a reader's reading of each issue is recorded, and what the record leaves out", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain(
      "and how you read each issue: when you open it, how long the page is in the foreground, which layers you reach and finish, how many links you open, and the times an AI tool reads it; this record holds no IP address, device or link address.",
    );
    expect(chinese).toContain(
      "以及您怎麼閱讀每一期：何時打開、頁面在前景多久、到過與看完哪幾層、點開幾個連結、用 AI 工具讀取的時間；這份紀錄不含 IP、裝置與連結網址。",
    );
  });

  it("says the operator routinely queries the reading record, after the routine report, not as part of it", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("but not their bodies. The operator also routinely queries the reading record of each issue.");
    expect(chinese).toContain("但不含內文。營運者也會例行查詢各期的閱讀紀錄。");
  });

  it("lists the de-identified record among what remains after a deletion, before the operator's access record", async () => {
    const html = await (await call("/privacy")).text();

    for (const [tag, runs, record, access] of [
      ["zh-Hant", "以精選摘要代號記錄的執行紀錄", "去識別化的紀錄，其中不含您的電子郵件地址、電子報地址或精選摘要代號，不隨帳號刪除；", "以及營運者工具每次存取的紀錄"],
      ["en", "the run records, AI spend and schedule", "the de-identified record, which holds none of your email address, newsletter address or digest id and is not deleted with your account;", "and the record of each access"],
    ]) {
      const page = block(html, tag);
      const items = [...page.matchAll(/<li>(.*?)<\/li>/gs)].map((m) => m[1]);
      const at = (start) => items.findIndex((item) => item.startsWith(start));
      expect(at(record), tag).toBeGreaterThan(-1);
      expect(at(record), tag).toBe(at(runs) + 1);
      expect(at(access), tag).toBe(at(record) + 1);
    }
  });

  it("says an AI tool may get the newsletter address and send it to its model, in both languages (ADR-0124)", async () => {
    const html = await (await call("/privacy")).text();

    expect(EN["privacy.recipient_mcp"]).toMatch(/newsletter address/);
    expect(EN["privacy.recipient_mcp"]).toMatch(/language model that tool uses/);
    expect(ZH_HANT["privacy.recipient_mcp"].text).toContain("電子報收信地址");
    expect(block(html, "en")).toContain("get your newsletter address");
    expect(block(html, "zh-Hant")).toContain("取得您的電子報收信地址");
  });

  it("says the issue mail is sent, and how to turn it off and back on, in both languages, after the use paragraph", async () => {
    const html = await (await call("/privacy")).text();

    for (const [tag, message, first, last] of [
      ["zh-Hant", ZH_HANT["privacy.use_mailed"].text, ZH_HANT["privacy.use"].text, ZH_HANT["privacy.use_followed"].text],
      ["en", EN["privacy.use_mailed"], EN["privacy.use"], EN["privacy.use_followed"]],
    ]) {
      const page = block(html, tag);
      const paragraphs = [...page.matchAll(/<p>(.*?)<\/p>/gs)].map((m) => m[1]);
      const at = paragraphs.findIndex((text) => text.includes(LEGAL.contacts.support));
      expect(at, tag).toBeGreaterThan(-1);
      for (const part of fragments(message)) expect(paragraphs[at], tag).toContain(part);
      expect(paragraphs[at - 1], tag).toBe(escape(first));
      expect(paragraphs[at + 1], tag).toBe(escape(last));
    }
  });

  it("dates the pages by hosted_legal.json, and the date moved with the text's last change", async () => {
    const html = await (await call("/privacy")).text();

    expect(LEGAL.updated).toBe("2027-01-02");
    expect(html).toContain(`最後更新：${LEGAL.updated}`);
    expect(html).toContain(`Last updated ${LEGAL.updated}`);
  });

  it("discloses waitlist signups and the check of the waitlist form in both languages", async () => {
    const html = await (await call("/privacy")).text();
    const [chinese, english] = [block(html, "zh-Hant"), block(html, "en")];

    expect(english).toContain("Waitlist signups:");
    expect(english).toContain("SHA-256 hash of your IP address");
    expect(english).toContain("checks each submission of the waitlist form and, while the service&#39;s sign-in check is on, each request for a sign-in link");
    expect(chinese).toContain("候補名單登記：");
    expect(chinese).toContain("IP 位址的 SHA-256 雜湊值");
    expect(chinese).toContain("檢查候補名單表單的每次送出；本服務的登入檢查啟用時，也檢查每次索取登入連結的請求，以阻擋自動化程式的提交");
  });

  // A digest page contacts the sites of its articles' pictures
  // (privacy.recipient_browser), so the cookie section speaks only for the service and points
  // there instead of denying any tracker.
  it("speaks for the service's own tools and points to the sites a digest page contacts", async () => {
    const html = await (await call("/privacy")).text();

    expect(block(html, "en")).toContain(
      "Its pages carry no third-party analytics, advertising or tracking tools; the service itself records how you read, see “What we keep”. The other sites a digest page contacts",
    );
    expect(block(html, "zh-Hant")).toContain(
      "頁面上不放第三方的分析、廣告或追蹤工具；本服務自己記錄您怎麼閱讀，見「我們保存的資料」。精選摘要頁面會連線到的其他網站",
    );
    expect(block(html, "en")).not.toContain("uses no analytics");
    expect(block(html, "zh-Hant")).not.toContain("也不使用分析、廣告或追蹤工具");
    expect(block(html, "en")).toContain("A digest page loads each article&#39;s picture from other sites");
    expect(block(html, "zh-Hant")).toContain("精選摘要頁面會從其他網站載入每篇文章的圖片");
    expect(block(html, "en")).toContain(
      "The settings page and this page load nothing from any other site. The sign-in pages load nothing from any other site either, except that, while the service checks its sign-in form to block automated requests, they load that check from the cloud host.",
    );
    expect(block(html, "zh-Hant")).toContain(
      "設定頁與本頁不從任何其他網站載入內容。登入頁同樣不從其他網站載入內容，唯一的例外是：本服務對登入表單啟用防止自動化請求的檢查時，登入頁會從雲端服務供應商載入該檢查。",
    );
    expect(html).not.toMatch(/no third-party trackers|沒有第三方追蹤工具/);
  });
});

describe("the way to the legal pages", () => {
  it.each(["/login", "/login/confirm", "/logout"])("is on the sign-in page %s", async (path) => {
    const html = await (await call(path)).text();

    expect(html).toContain('<a href="/privacy">');
    expect(html).toContain('<a href="/terms">');
  });

  // 消保法第 13 條 asks that the terms be made plain where they are agreed to: the confirm form is
  // the step that signs a reader in.
  it("says beside the confirm button that signing in agrees to the terms", async () => {
    const html = await (await call("/login/confirm")).text();

    expect(html).toMatch(/<button type="submit">[^<]*<\/button><p>By signing in, you agree to the Terms and have read the Privacy policy\.<\/p><\/form>/);
  });

  it.each(Object.keys(PAGES))("leads from %s to the other page and to the sign-in", async (path) => {
    const html = await (await call(path)).text();

    expect(html).toContain(`<a class="label" href="${path}" aria-current="page">`);
    for (const other of [...Object.keys(PAGES), "/login"].filter((href) => href !== path)) {
      expect(html).toContain(`<a class="label" href="${other}">`);
    }
  });
});
