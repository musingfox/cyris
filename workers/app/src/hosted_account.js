// A hosted reader's account: an export of their data, a sign-out of every device, and their own
// deletion, which waits a grace period before the tick does it. Why a mailed link, why the grace
// period pauses everything, and why the link works with no session:
// docs/decisions/0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md.
// No workerd-only imports: vitest runs this under Node.
//
// On the reader host, with no session needed: the link is the credential.
//   GET  /account/confirm[?lang=T]   the page a mailed link opens (`#<purpose>.<token>`); a
//                                    browser with a live session is sent on to /settings, where
//                                    the settings page shows the same panel
//   POST /account/delete  {token}    spends a delete link and starts its tenant's grace period
//   POST /account/export  {token}    spends an export link and answers its tenant's dump
// To a live session, for its own tenant:
//   POST /account/cancel             ends the grace period (a form on the pending page)
//   POST /api/account/link {purpose} mails a delete or an export link (the settings page)
//   POST /api/account/sign-out       ends every session of the tenant (the settings page)
//   POST /api/account/disconnect-tools  ends every AI tool of the tenant (the settings page)
//   GET  /api/account/google         whether a Google account signs the session's address in
//   POST /api/account/google/link    the way to Google to link one to it, which the page goes to
//   POST /api/account/google/unlink  every Google account bound to it unlinked
//                                    (the settings page; the three only while the Worker has its
//                                    Google client, ADR-0103, and a 404 without it)
//   GET  /api/account/claude         the same three for a Claude account (ADR-0105), under the
//   POST /api/account/claude/link    Worker's Claude client; the first answers 404 as well to a
//   POST /api/account/claude/unlink  request the link field is not drawn to (ADR-0109), while no Claude
//                                    account is linked
//   every page of the reader site    while the deletion is pending, the page that cancels it
//
// The token rides in the link's fragment and then in a POST body, never in a URL a server or a
// log sees, and every page asks for a press before it spends one: a mail scanner that opens the
// link spends nothing. Every string a reader sees is a key of src/cyris/locales/*.json, worded in
// the catalog the tenant's interface language reaches (ADR-0027, ADR-0102).

import BUILT from "./shared_settings.build.json";
import LEGAL from "./hosted_legal.json";
import { BACKUP_MOST_DAYS, PRIVACY_PATH, TERMS_PATH } from "./hosted_legal.js";
import { PRIVATE_HEADERS } from "./hosted_pages.js";
import { CATALOGS, bodyOf, refusalText, translator } from "./hosted_settings.js";
import {
  ACCOUNT_DELETE,
  ACCOUNT_EXPORT,
  ACCOUNT_PURPOSES,
  SIGN_IN_TENANT_DAILY_CAP,
  SIGN_IN_TTL_MS,
  clearedSessionCookie,
  crossSite,
  isToken,
  newToken,
  normalEmail,
  sameOrigin,
  sameText,
  tokenHash,
} from "./hosted_session.js";
import { dayIn } from "./router.js";
import { PENDING_DELETION } from "./tenant_status.js";

export const CONFIRM_PATH = "/account/confirm";
export const CANCEL_PATH = "/account/cancel";
const ACTION_PATHS = { [ACCOUNT_DELETE]: "/account/delete", [ACCOUNT_EXPORT]: "/account/export" };
export const ACCOUNT_PATHS = new Set([CONFIRM_PATH, CANCEL_PATH, ...Object.values(ACTION_PATHS)]);
export const LINK_API = "/api/account/link";
export const SIGN_OUT_API = "/api/account/sign-out";
export const DISCONNECT_API = "/api/account/disconnect-tools";
export const GOOGLE_API = "/api/account/google";
export const GOOGLE_LINK_API = "/api/account/google/link";
export const GOOGLE_UNLINK_API = "/api/account/google/unlink";
export const CLAUDE_API = "/api/account/claude";
export const CLAUDE_LINK_API = "/api/account/claude/link";
export const CLAUDE_UNLINK_API = "/api/account/claude/unlink";
export const CLAUDE_APIS = new Set([CLAUDE_API, CLAUDE_LINK_API, CLAUDE_UNLINK_API]);
export const GOOGLE_APIS = new Set([GOOGLE_API, GOOGLE_LINK_API, GOOGLE_UNLINK_API]);
// Where the settings page takes a reader once the cancel has landed: its Account category, with
// the notice that says so (settings.js reads the hash).
export const CANCELLED_PAGE = "/settings#cancelled";

// The identity the audit log records the tick's deletion of a tenant under, beside the operator's
// (hosted_audit.js): no operator asked for it, so none is named, and no Access identity, an email
// address or a service token's `.access` id, can take it.
// grade A: the audit log names every actor, and the tick is one no operator list holds (ADR-0061).
export const TICK_IDENTITY = "system:hourly-tick";

const DAY_MS = 24 * 60 * 60 * 1000;
const MINUTES = String(SIGN_IN_TTL_MS / 60_000);
const GRACE = String(LEGAL.deletion_grace_days);
const MOST = String(BACKUP_MOST_DAYS);

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// A catalog tag this Worker words in, or English: a link's `lang` names the tenant's.
const catalogOf = (tag) => (Object.hasOwn(CATALOGS, tag ?? "") ? tag : "en");

// The day a registry stamp falls on in `timeZone`, the tenant's schedule's, or UTC for a tenant
// with none: the date a page or a mail names for it, and never its hour, which the tick decides.
export const dateOf = (at, timeZone) => dayIn(timeZone || "UTC", new Date(at));

// A JSON answer, private and never stored.
const json = (body, status = 200, headers = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...PRIVATE_HEADERS, ...headers },
  });
const refused = (error, reason, status) => json({ ok: false, error, reason }, status);

// The mails. Each is from the sign-in's sender, with its reply going to the support address the
// legal pages name, in the tenant's catalog, and names the privacy policy and terms.

const legalLines = (t, domain) =>
  [t("account_mail.privacy", { url: `https://${domain}${PRIVACY_PATH}` }), t("account_mail.terms", { url: `https://${domain}${TERMS_PATH}` })].join("\n");

const mailOf = (to, subject, lines) => ({ to, replyTo: LEGAL.contacts.support, subject, text: lines.join("\n\n") });

// The mail a link rides in: the token in the fragment, after the purpose the page shows, and the
// tenant's catalog in the query, so the page a browser with no session opens speaks it too.
export function accountLinkMail({ to, tag, domain, purpose, token }) {
  const t = translator(catalogOf(tag));
  const link = `https://${domain}${CONFIRM_PATH}?lang=${encodeURIComponent(catalogOf(tag))}#${purpose}.${token}`;
  const once = t("account_mail.once", { minutes: MINUTES });
  if (purpose === ACCOUNT_DELETE) {
    const lines = [t("account_mail.delete_open"), link, once, t("account_mail.delete_grace", { grace: GRACE }), t("account_mail.delete_ignore")];
    return mailOf(to, t("account_mail.delete_subject"), [...lines, legalLines(t, domain)]);
  }
  const lines = [t("account_mail.export_open"), link, once, t("account_mail.export_ignore")];
  return mailOf(to, t("account_mail.export_subject"), [...lines, legalLines(t, domain)]);
}

// The mail that a grace period has started, or, with `reminder`, that it ends in
// LEGAL.deletion_reminder_days: the day the deletion is due and how to cancel it.
export function deletionMail({ to, tag, domain, row, reminder = false }) {
  const t = translator(catalogOf(tag));
  const date = dateOf(row.deletion_due_at, row.timezone);
  const [subject, opening] = reminder
    ? [t("account_mail.reminder_subject", { date }), t("account_mail.reminder_body", { date })]
    : [t("account_mail.pending_subject", { date }), t("account_mail.pending_body", { date })];
  const lines = [
    opening,
    t("account_mail.paused"),
    t("account_mail.cancel_how", { login: `https://${domain}/login` }),
    t("account_mail.backups", { most: MOST }),
    legalLines(t, domain),
  ];
  return mailOf(to, subject, lines);
}

// Sends the mail `build(domain)` makes, from `from` through `mail`, the Email Service binding, and
// answers `{sent}` or `{error}`, named by the binding's code alone, never the token or the address.
// A failed send, or a config with no mail binding, sender or reader host, is told to the operator
// through `alert(kind, tenant, cause)` (hosted_alerts.js `mailFailureAlert`), optional: `kind` and
// `tenant` are the caller's, `{kind, tenant}` as the second argument, and the alert names neither
// the address, the link nor the token. It is not awaited, so the answer is the same whether or not
// it posts.
export function createMailer({ mail, from, domain, alert }) {
  return async (build, { kind, tenant = null } = {}) => {
    const tell = (cause) => {
      try {
        alert?.(kind, tenant, cause)?.catch?.(() => {});
      } catch {
        // An alert that cannot be raised never changes the answer.
      }
    };
    const unset = [!mail && "MAIL binding", !from && "CYRIS_HOSTED_MAIL_FROM", !domain && "CYRIS_STORE_HOSTED_READER_HOST"];
    if (unset.some(Boolean)) {
      tell("unset");
      return { error: `the Worker has no ${unset.filter(Boolean).join(", ")}, so nothing can be mailed` };
    }
    try {
      await mail.send({ ...build(domain), from });
    } catch (error) {
      const code = String(error?.code ?? error?.name ?? "unknown error");
      console.error("account mail not sent:", code);
      tell("send_failed");
      return { error: `the account mail was not sent: ${code}` };
    }
    return { sent: true };
  };
}

// `askLink(tenant, email, purpose, tag)`: issues an account link through `issue(tenant, email,
// purpose, codeHash)` (the registry's `issueAccountLink`) and mails it with `send` (createMailer's).
// Answers `{sent}`, the registry's `{refused, code}`, or the mailer's `{error}`.
export function createAccountLinks({ issue, send }) {
  return async (tenant, email, purpose, tag) => {
    const token = newToken();
    const issued = await issue(tenant, normalEmail(email), purpose, await tokenHash(token));
    if (issued.refused) return issued;
    const kind = purpose === ACCOUNT_DELETE ? "account_delete" : "account_export";
    return send((domain) => accountLinkMail({ to: issued.email, tag, domain, purpose, token }), { kind, tenant });
  };
}

// The settings page's account writes, after hosted_shared_settings.js has checked the origin and
// the form token. `account`: `ask(purpose)`, the session's createAccountLinks call,
// `signOutAll()`, the registry's `signOutEverywhere` for its tenant, and `disconnectTools()`, its
// `disconnectTools`.

const ASK_REFUSALS = {
  gap: (t) => refused(t("account.refused_gap"), "gap", 429),
  cap: (t) => refused(t("account.refused_cap", { cap: String(SIGN_IN_TENANT_DAILY_CAP) }), "cap", 429),
  pending: (t) => refused(t("account.refused_pending"), "deletion_pending", 409),
};

export async function askAccountLink(t, request, account) {
  const read = await bodyOf(request);
  if (read.refused) return json({ ok: false, error: refusalText(t, read.refused) }, 400);
  const purpose = read.body?.purpose;
  if (!ACCOUNT_PURPOSES.includes(purpose)) return json({ ok: false, error: refusalText(t, { reason: "body" }) }, 400);
  const answer = await account.ask(purpose);
  if (answer.refused) return (ASK_REFUSALS[answer.code] ?? ASK_REFUSALS.pending)(t);
  if (answer.error) return refused(t("account.refused_mail"), "mail", 502);
  const sent = { minutes: MINUTES };
  return json({ ok: true, note: purpose === ACCOUNT_DELETE ? t("account.delete_mail_sent", sent) : t("account.export_mail_sent", sent) });
}

// Every session of the tenant ends, this one with it, and this session's cookie is cleared; the
// page then goes to /login. The AI tools stay connected (ADR-0091).
export async function signOutAll(account) {
  const { ended } = await account.signOutAll();
  return json({ ok: true, ended }, 200, { "Set-Cookie": clearedSessionCookie() });
}

// Every AI tool of the tenant is disconnected, its OAuth connections and its MCP token, and every
// session stays signed in (ADR-0091).
export async function disconnectTools(t, account) {
  const { connections, mcp_tokens } = await account.disconnectTools();
  return json({ ok: true, connections, mcp_tokens, note: t("settings.ai_tools_disconnected") });
}

// The settings page's Google row (ADR-0103), after hosted_shared_settings.js has checked the origin
// and the form token of a write. `google`: `linked()`, the registry's `identityLinked` for the
// session, `start()`, hosted_login.js `googleLinkStart` for it, and `unlink()`, the registry's
// `unlinkIdentities` for it. Each answers null once the session is no longer live.

// The words for an ended session are one for both providers.
const googleGone = (t) => refused(t("account.google_failed"), "session", 409);

export async function googleState(t, google) {
  const answer = await google.linked();
  return answer ? json({ ok: true, linked: answer.linked }) : googleGone(t);
}

// The address at Google the page's script goes to, with the flow's cookie set now; the account is
// bound when Google sends the reader back (hosted_login.js `settingsLink`).
export async function linkGoogle(google) {
  const { url, cookie } = await google.start();
  return json({ ok: true, url }, 200, { "Set-Cookie": cookie });
}

export async function unlinkGoogle(t, google) {
  const answer = await google.unlink();
  return answer ? json({ ok: true, linked: false, note: t("account.google_unlinked") }) : googleGone(t);
}

// The same three for the Claude row (ADR-0105): `claude` has `linked()`, `start()`, `unlink()` as
// `google` does, and `address`, the session's own.
export async function claudeState(t, claude) {
  const answer = await claude.linked();
  if (!answer) return googleGone(t);
  // The signed-in address comes with it, for the page to show beside the link button, so the reader
  // sees which account Claude would be linked to (the docs' advice for a logged-in reader's link).
  return json({ ok: true, linked: answer.linked, address: claude.address });
}

export async function linkClaude(claude) {
  const { url, cookie } = await claude.start();
  return json({ ok: true, url }, 200, { "Set-Cookie": cookie });
}

export async function unlinkClaude(t, claude) {
  const answer = await claude.unlink();
  return answer ? json({ ok: true, linked: false, note: t("account.claude_unlinked") }) : googleGone(t);
}

// The account pages: the pending page and the page a link opens with no session. Neither is the
// settings page, so each carries the built style.css itself, inline, with its own layout after it
// (docs/design/ui-language.md §6 *account*), and loads nothing but this Worker's fonts.

const STYLE =
  BUILT.files["/static/fonts/fonts.css"].body +
  BUILT.files["/static/style.css"].body +
  "\nbody { font-size: calc(14px * var(--type-scale)); line-height: 1.6; min-height: 100vh; }" +
  "\na { color: inherit; }" +
  "\nbutton { font: inherit; color: inherit; }" +
  "\n.page { max-width: 1240px; margin: 0 auto; padding: var(--s-12) var(--s-4) var(--s-20); }" +
  "\n.solo { max-width: var(--measure); display: grid; gap: var(--s-8); }" +
  "\n.body { font-size: calc(18px * var(--type-scale)); line-height: 1.65; color: var(--text-dim); }" +
  "\n.actions-line { display: flex; align-items: center; gap: var(--s-4); flex-wrap: wrap; }" +
  "\n.actions-line form { display: contents; }" +
  "\na.inline { color: var(--text); }" +
  "\n@media (max-width: 720px) { .page { padding-top: var(--s-8); } }\n";

// The link page's one script: the fragment's purpose and token into the page, the fragment out of
// the address bar and the history, then the press, which spends the link. Deleting takes the
// spec's destructive confirm: the first press arms the button for 3 seconds, the second acts.
const LINK_SCRIPT = `
const [purpose, token] = location.hash.slice(1).split(".");
history.replaceState(null, "", location.pathname + location.search);
const panel = document.getElementById(purpose === "delete" || purpose === "export" ? purpose + "-panel" : "");
const shown = panel && /^[A-Za-z0-9_-]{43}$/.test(token || "") ? panel : document.getElementById("missing");
shown.hidden = false;
const button = shown.querySelector("button");
const notice = shown.querySelector(".notice");
const say = (kind, text) => { notice.className = kind === "err" ? "notice err" : "notice"; notice.textContent = text; notice.hidden = false; };
let armed = null;
async function act() {
  button.disabled = true;
  say("busy", button.dataset.busy);
  try {
    const res = await fetch(location.pathname.replace("/confirm", "/" + purpose) + location.search, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({token}), referrerPolicy: "same-origin",
    });
    if (purpose === "export" && res.ok) {
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await res.blob());
      link.download = (res.headers.get("Content-Disposition") || "").split('filename="')[1]?.slice(0, -1) || "cyris-export.jsonl.gz";
      link.click();
      return say("ok", button.dataset.done);
    }
    const data = await res.json();
    say(data.ok ? "ok" : "err", data.note || data.error);
    if (!data.ok) button.disabled = false;
  } catch {
    button.disabled = false;
    say("err", button.dataset.failed);
  }
}
if (button) button.addEventListener("click", () => {
  if (purpose !== "delete") return act();
  if (!armed) {
    button.classList.add("armed");
    button.textContent = button.dataset.armed;
    armed = setTimeout(() => { armed = null; button.classList.remove("armed"); button.textContent = button.dataset.label; }, 3000);
    return;
  }
  clearTimeout(armed);
  armed = null;
  button.classList.remove("armed");
  button.textContent = button.dataset.label;
  act();
});
`;

const sha256Base64 = async (text) =>
  btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))));
let hashes;

// Each account page's policy: its one style block, the head script every page carries (ADR-0114)
// and, on the link page, its one script, by their hashes; the fonts, fetches and form posts to this origin alone.
export async function accountPolicy() {
  hashes ??= Promise.all([sha256Base64(STYLE), sha256Base64(LINK_SCRIPT)]);
  const [style, script] = await hashes;
  return [
    "default-src 'none'",
    `script-src '${BUILT.theme_script.hash}' 'sha256-${script}'`,
    `style-src 'sha256-${style}'`,
    "font-src 'self'",
    "connect-src 'self'",
    "form-action 'self'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}

// One account page: the site bar, whose one link is `nav`, the page head and `body`. Its forms
// post with this origin: every response is `Referrer-Policy: no-referrer`, under which a browser
// posts a form with `Origin: null`, so the page declares `same-origin` for itself (hosted_login.js).
async function accountPage({ tag, t, title, body, nav, script = false, status = 200, headers = {} }) {
  const html =
    `<!DOCTYPE html><html lang="${tag}"><head><meta charset="UTF-8">` +
    '<meta name="viewport" content="width=device-width, initial-scale=1.0"><meta name="color-scheme" content="light dark">' +
    BUILT.theme_script.html +
    '<meta name="referrer" content="same-origin">' +
    `<title>${escape(title)}</title><meta name="description" content="${escape(t("account.intro"))}">` +
    `<style>${STYLE}</style></head><body>` +
    '<header class="site-bar"><div class="site-bar-inner">' +
    '<a class="brand"><svg class="brand-mark" viewBox="0 0 128 128" aria-hidden="true" focusable="false"><rect class="plate" x="2" y="2" width="124" height="124" rx="28" stroke-width="4"/><g transform="matrix(.72 0 0 .72 17.92 17.92)"><g class="iris"><path d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(120 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(240 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><circle cx="64" cy="64" r="12"/></g></g></svg><span class="brand-name">Cyris</span></a>' +
    `<nav class="site-nav" aria-label="${escape(t("site.nav"))}">${nav}</nav></div></header>` +
    `<main class="page"><div class="page-head"><span class="label">${escape(t("settings.tab_account"))}</span>` +
    `<h1 class="display">${escape(title)}</h1></div>${body}</main>` +
    `${script ? `<script>${LINK_SCRIPT}</script>` : ""}</body></html>`;
  return new Response(html, {
    status,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": await accountPolicy(),
      ...PRIVATE_HEADERS,
      ...headers,
    },
  });
}

const list = (items) => `<ul class="small account-list">${items.map((item) => `<li>${escape(item)}</li>`).join("")}</ul>`;

// The only page a reader whose deletion is pending sees, on every page of the reader site: the
// days it was asked for and is due, what is paused, a primary Cancel deletion that posts the
// session's form token, and Sign out. `row` is the tenant's registry row.
export function pendingPage({ tag, row, formToken }) {
  const t = translator(catalogOf(tag));
  const asked = dateOf(row.deletion_requested_at, row.timezone);
  const date = dateOf(row.deletion_due_at, row.timezone);
  const signOut = `<a class="label signout-link" href="/logout">${escape(t("site.sign_out"))}</a>`;
  const body =
    '<div class="solo">' +
    `<p class="body">${escape(t("account.pending_dates", { asked, date }))}</p>` +
    `<div class="field"><span class="label">${escape(t("account.paused_label"))}</span>` +
    list([t("account.paused_issues"), t("account.paused_rss"), t("account.paused_mail")]) +
    "</div>" +
    `<div class="field"><span class="label">${escape(t("account.cancel"))}</span>` +
    `<p class="small">${escape(t("account.cancel_help"))}</p>` +
    `<div class="actions-line"><form method="post" action="${CANCEL_PATH}">` +
    `<input type="hidden" name="form_token" value="${escape(formToken)}">` +
    `<button class="btn primary" type="submit">${escape(t("account.cancel"))}</button></form>` +
    `<a class="btn secondary" href="/logout">${escape(t("site.sign_out"))}</a></div></div>` +
    `<p class="small">${escape(t("account.pending_backups", { most: MOST }))} ` +
    `<a class="inline" href="${PRIVACY_PATH}">${escape(t("account.privacy"))}</a></p>` +
    "</div>";
  return accountPage({ tag, t, title: t("account.pending_title"), body, nav: signOut });
}

// The page a link opens in a browser with no session, in the catalog the link names: one panel
// per purpose, hidden until the script reads the fragment, and a line for a page opened without
// one. The delete panel names no date: the tenant, and its time zone, are the token's, which only
// the press sends; the answer names it.
function linkPage(tag) {
  const t = translator(tag);
  const button = (kind, label, busy) =>
    `<button class="btn ${kind}" type="button" data-label="${escape(label)}" data-armed="${escape(t("account.confirm_delete"))}" ` +
    `data-busy="${escape(busy)}" data-done="${escape(t("account.downloaded"))}" ` +
    `data-failed="${escape(t("account.unreachable"))}">${escape(label)}</button>`;
  const panel = (id, title, lines, action) =>
    `<div class="panel" id="${id}" hidden><div class="panel-head"><span class="label">${escape(title)}</span></div>` +
    `<div class="panel-body">${lines}<div class="actions-line">${action}<div class="notice" role="status" hidden></div></div></div></div>`;
  const body =
    '<div class="solo">' +
    panel(
      "delete-panel",
      t("account.confirm_delete_title"),
      list([t("account.confirm_paused"), t("account.link_until", { grace: GRACE }), t("account.link_from", { grace: GRACE, most: MOST })]),
      button("danger", t("account.delete"), t("account.confirming")),
    ) +
    panel(
      "export-panel",
      t("account.download_title"),
      `<p class="small">${escape(t("account.download_what"))}</p><p class="small">${escape(t("account.download_once"))}</p>`,
      button("primary", t("account.download"), t("account.downloading")),
    ) +
    `<div id="missing" hidden><p class="body">${escape(t("account.link_missing"))}</p></div>` +
    "</div>";
  const signIn = `<a class="label signin-link" href="/login">${escape(t("site.sign_in"))}</a>`;
  return accountPage({ tag, t, title: t("account.link_title"), body, nav: signIn, script: true });
}

// GET /account/confirm, and the POSTs a link's press makes. `deps`: `session()`, the request's live
// session or null (hosted_router.js `liveSession`), `redeem(codeHash, purpose)` (the registry's
// `redeemAccountLink`), `exportDump(tenant)`, the tenant's dump as the daily backup makes it, each
// issue's content kept and the pages of its older issues left out (TenantDb.exportDump,
// ADR-0066), `language(tenant)`, the catalog its interface language reaches, and
// `deletionStarted({tenant, email, row})`, which mails that the grace period has started and is
// handed to waitUntil.
export async function handleAccountLink(request, path, deps) {
  const url = new URL(request.url);
  const tag = catalogOf(url.searchParams.get("lang"));
  if (path === CONFIRM_PATH) {
    if (request.method !== "GET" && request.method !== "HEAD") return json({ error: `${path} takes GET` }, 405);
    // A signed-in browser reads the link on the settings page: no Location fragment, so the
    // browser keeps the link's own on the redirect (Fetch, "HTTP-redirect fetch").
    if (await deps.session()) {
      return new Response(null, { status: 302, headers: { Location: "/settings", "Cache-Control": "no-store", ...PRIVATE_HEADERS } });
    }
    return linkPage(tag);
  }
  const purpose = Object.keys(ACTION_PATHS).find((key) => ACTION_PATHS[key] === path);
  const t = translator(tag);
  if (request.method !== "POST") return json({ error: `${path} takes POST` }, 405);
  if (!sameOrigin(request)) return json({ ok: false, error: refusalText(t, { reason: "cross_origin" }), reason: "cross_origin" }, 403);
  const read = await bodyOf(request);
  const token = read.body?.token;
  const failed = purpose === ACCOUNT_DELETE ? t("account.delete_link_failed") : t("account.export_link_failed");
  if (!isToken(token)) return refused(failed, "link", 400);
  const answer = await deps.redeem(await tokenHash(token), purpose);
  if (!answer) return refused(failed, "link", 400);
  if (answer.refused) return refused(t("account.refused_pending"), "deletion_pending", 409);
  if (purpose === ACCOUNT_EXPORT) {
    const bytes = await deps.exportDump(answer.tenant);
    const name = `cyris-export-${dateOf(new Date().toISOString(), "UTC")}.jsonl.gz`;
    return new Response(bytes, {
      status: 200,
      headers: {
        "Content-Type": "application/gzip",
        "Content-Disposition": `attachment; filename="${name}"`,
        "Cache-Control": "no-store",
        ...PRIVATE_HEADERS,
      },
    });
  }
  deps.waitUntil(deps.deletionStarted(answer).catch((error) => console.error("deletion mail failed:", String(error?.message ?? error))));
  const session = await deps.session();
  const note = scheduledNote(translator(catalogOf(await deps.language(answer.tenant))), answer.row);
  return json({ ok: true, note, reload: session?.tenant_id === answer.tenant });
}

// What the press that started a grace period answers, in the tenant's own catalog: the day it is due.
const scheduledNote = (t, row) => t("account.deletion_scheduled", { date: dateOf(row.deletion_due_at, row.timezone) });

// POST /account/cancel, the pending page's form: a live session's own tenant only, from this
// origin's page, with the form token the page was served for, and only while its deletion is
// pending. A page served to another session, or a tenant with nothing pending, is sent to `/`,
// which shows where it stands.
export async function handleCancel(request, { session, formToken, cancel }) {
  const home = (location) => new Response(null, { status: 303, headers: { Location: location, "Cache-Control": "no-store", ...PRIVATE_HEADERS } });
  if (request.method !== "POST") return json({ error: `${CANCEL_PATH} takes POST` }, 405);
  if (crossSite(request) || !sameOrigin(request)) return json({ error: "a cancel is posted from this site" }, 403);
  if (!session) return home("/login");
  const form = new URLSearchParams(await request.text().catch(() => ""));
  if (!sameText(form.get("form_token") ?? "", formToken) || session.status !== PENDING_DELETION) return home("/");
  const answer = await cancel(session.tenant_id);
  return home(answer.refused ? "/" : CANCELLED_PAGE);
}

// The audit log's record of the tick's deletion of `tenant`, or of its erase again: under
// TICK_IDENTITY, at the path of the operator's own delete route.
const tickAccess = (tenant) => ({ identity: TICK_IDENTITY, tenant, method: "TICK", path: `/hosted/tenants/${tenant}/delete` });

// The tick's part in a pending deletion, for one `row` of the registry's `pending_deletion`
// tenants at `now`: once it is due, the deletion, which the registry decides and does in one turn
// (`deleteDue`), so a cancel it took after `row` was read is kept, and records in the audit log
// under TICK_IDENTITY before it acts (ADR-0056), as the operator's deletion is done (ADR-0059);
// then `erase`, which empties the tenant's object. Before then, LEGAL.deletion_reminder_days ahead,
// one reminder to each member while the registry still holds the same deletion pending, marked
// once every one is sent, so a failed send is tried again at the next tick. A deletion the
// registry refuses, a run held, is tried again at the next tick too, and an erase that fails by
// `finishErase`. Answers what it did. `deps`: `deleteDue(tenant, access)`, `erase(tenant)`,
// `tenant(tenant)`, `members(tenant)`, `language(tenant)`, `send` (createMailer's) and
// `reminded(tenant)`.
export async function settleDeletion(row, now, deps) {
  const due = Date.parse(row.deletion_due_at);
  if (now.getTime() >= due) {
    const answer = await deps.deleteDue(row.id, tickAccess(row.id));
    if (answer.refused) return { tenant: row.id, held: answer.refused };
    await deps.erase(row.id);
    return { tenant: row.id, deleted: true };
  }
  if (row.deletion_reminded_at || now.getTime() < due - LEGAL.deletion_reminder_days * DAY_MS) return { tenant: row.id };
  const tag = await deps.language(row.id);
  const members = await deps.members(row.id);
  const current = await deps.tenant(row.id);
  if (current?.status !== PENDING_DELETION || current.deletion_due_at !== row.deletion_due_at || current.deletion_reminded_at) {
    return { tenant: row.id };
  }
  const sent = await Promise.all(
    members.map(({ email }) => deps.send((domain) => deletionMail({ to: email, tag, domain, row, reminder: true }), { kind: "deletion_reminder", tenant: row.id })),
  );
  if (sent.some((answer) => answer.error)) return { tenant: row.id, held: "a reminder was not sent" };
  await deps.reminded(row.id);
  return { tenant: row.id, reminded: sent.length };
}

// The tick's erase again of `row`, a tenant the registry holds as deleted whose object is not
// known emptied: a deletion, the operator's or the tick's own, whose erase failed or was cut off.
// TenantDb.erase empties nothing more on an object already emptied. Recorded in the audit log
// under TICK_IDENTITY before it acts, each try its own record, and held while the log refuses.
// `deps`: `recordAccess(access)` and `erase(tenant)`, which marks it done in the registry.
export async function finishErase(row, deps) {
  const record = await Promise.resolve()
    .then(() => deps.recordAccess(tickAccess(row.id)))
    .catch(() => null);
  if (!Number.isInteger(record?.recorded)) return { tenant: row.id, held: "the audit log did not record the erase" };
  await deps.erase(row.id);
  return { tenant: row.id, erased: true };
}

// The tick's expiry of one test account past its day (ADR-0129), `row` of the registry's
// `expiredTestAccounts` with `id`, its tenant's or, for one that never signed in, its address. The
// registry decides and removes in one turn (`expireTest`), recording a tenant's deletion in the audit
// log first, as a due deletion is, and holding one with a run for a later tick; then `erase` empties
// the tenant's object, tried again by `finishErase` if it fails. Nothing is mailed. Answers what it
// did. `deps`: `expireTest(email, access)` and `erase(tenant)`.
export async function settleTestAccount(row, deps) {
  const answer = await deps.expireTest(row.email, row.tenant_id ? tickAccess(row.tenant_id) : null);
  if (answer.refused) return { tenant: row.id, held: answer.refused };
  if (answer.tenant) await deps.erase(answer.tenant.id);
  return { tenant: row.id, expired: true };
}
