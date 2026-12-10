// A hosted reader's sign-in pages and the mail that carries the link: an address on the
// operator's invite list asks for a link, opens it, and gets a session for the tenant the
// registry names. docs/decisions/0033-hosted-readers-sign-in-with-a-mailed-link.md.
// No workerd-only imports: vitest runs this under Node.
//
//   GET  /login[?next=P]   the form that asks for a link
//   POST /login            mails a link if the address is on the list; one answer either way
//   GET  /login/confirm[?next=P]
//                          the page the link opens: it moves the token from the fragment into a form
//   POST /login/confirm    spends the link, sets the session cookie, and sends the reader to P, the
//                          page that sent them to sign in, or to /, the latest issue of the tenant
//                          the session names (ADR-0029)
//   GET  /logout           the sign-out button
//   POST /logout           ends the session
//
// The token travels in the link's fragment and then in a POST body, never in a URL a server or
// a log sees, and the confirm page asks for a press: a mail scanner that opens the link spends
// nothing. Every string a reader sees is a key of src/cyris/locales/en.json (ADR-0027).

import EN from "../../../src/cyris/locales/en.json";
import { MessageFormat } from "../../../src/cyris/entrypoints/static/vendor/messageformat.js";
import LEGAL from "./hosted_legal.json";
import { HELP_PATH, PRIVACY_PATH, TERMS_PATH } from "./hosted_legal.js";
import { PRIVATE_HEADERS, isSitePath } from "./hosted_pages.js";
import { ONBOARDING_PAGE } from "./hosted_onboarding.js";
import { SHARED_PAGE } from "./hosted_shared_settings.js";
import { signInMessage } from "./hosted_sign_in_mail.js";
import { returnPath } from "./router.js";
import {
  SIGN_IN_TTL_MS,
  clearedSessionCookie,
  crossSite,
  isEmail,
  isToken,
  newToken,
  normalEmail,
  sessionCookie,
  sessionToken,
  tokenHash,
} from "./hosted_session.js";

export const LOGIN_PATHS = new Set(["/login", "/login/confirm", "/logout"]);
// The OAuth consent page (hosted_oauth.js), which a sign-in it sent the reader to returns to.
export const AUTHORIZE_PATH = "/authorize";

// The tenant's own language is in its database, which no one signed out may read, so the
// sign-in, its pages and its mail, is worded in English.
const LANGUAGE = "en";
const formatters = new Map();
const raise = (error) => {
  throw error;
};

function t(key, values = {}) {
  if (!(key in EN)) throw new Error(`${key} is not in en.json`);
  if (!formatters.has(key)) formatters.set(key, new MessageFormat(LANGUAGE, EN[key], { bidiIsolation: "none" }));
  return formatters.get(key).format(values, raise);
}

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const MINUTES = String(SIGN_IN_TTL_MS / 60_000);

// Where a sign-in returns to: `next`, when it is a page of the reader site on `origin` (the
// settings page, the onboarding wizard, a path of the site's own shape, hosted_pages.js
// `isSitePath`, or, with `authorize`, while the Worker has OAuth, the consent page), else `/`.
// Another host, `//host`, a full URL and any path no page has fall back, and only the path is kept,
// never a query, so the sign-in is never an open redirect and a mail carries no path a stranger
// chose but a page's. The consent page's request waits in a cookie of its own (hosted_oauth.js).
export function returnTo(next, origin, { authorize = false } = {}) {
  const { pathname } = new URL(returnPath(next, origin), origin);
  const page = pathname === SHARED_PAGE || pathname === ONBOARDING_PAGE || isSitePath(pathname) || (authorize && pathname === AUTHORIZE_PATH);
  return page ? pathname : "/";
}

// `next` as a query string, for a page other than `/`.
const nextQuery = (next) => (next === "/" ? "" : `?next=${encodeURIComponent(next)}`);
const nextField = (next) => (next === "/" ? "" : `<input name="next" type="hidden" value="${escape(next)}">`);

// The mail's link and its words (hosted_sign_in_mail.js): the token in the fragment, the page to
// return to in the query (`returnTo`), the form to ask again, and the privacy policy and terms
// (hosted_legal.js), each an absolute URL on the reader host, in a text part and an HTML part. An
// invitation, the operator's alone, has its own subject and words. A reply goes to the operator's
// support address, the one the legal pages name, never to the sender. `authorize` is `returnTo`'s.
export function signInMail({ to, domain, token, next = "/", invitation = false, authorize = false }) {
  const link = `https://${domain}/login/confirm${nextQuery(returnTo(next, `https://${domain}`, { authorize }))}#${token}`;
  return { to, replyTo: LEGAL.contacts.support, ...signInMessage({ link, domain, invitation, tag: LANGUAGE }) };
}

// `signIn(email, {invitation, next})`: issues a link for `email` through `issue(email, codeHash,
// {invitation})` (the registry's `issueSignIn`) and mails it from `from` through `mail`, the Email
// Service binding, to return to `next` (`returnTo`). `invitation` is the operator's invite route
// alone; /login never sets it. It changes the mail's words, never the link.
// `alert(kind, tenant, cause)`, optional, tells the operator of a send that failed, `kind` the mail's
// (`sign_in` or `invitation`), `tenant` null while none is known, `cause` `unset` or `send_failed`
// (hosted_alerts.js `mailFailureAlert`). It names neither the address, the link nor the token, and
// is not awaited, so the answer is the same whether or not it posts, and the wiring posts a repeat
// of the same alert once a window (hosted.js `mailAlert`); a registry's refusal is no failure and
// tells no one.
// Answers `{sent, tenant, expires_at}`, `tenant` null for an address invited with no tenant yet,
// whose first sign-in makes one (ADR-0064), `{refused}` when the registry issued none (an address off
// the list, or a reader's ask within the gap or past a cap on asking), or `{error}` when the
// Worker cannot mail or the mail was refused. The token exists only here and in the mail; an
// error names the binding's code, never the token or the address. `authorize` is `returnTo`'s.
export function createSignIn({ issue, mail, from, domain, alert, authorize = false }) {
  return async (rawEmail, { invitation = false, next = "/" } = {}) => {
    const unset = [!mail && "MAIL binding", !from && "CYRIS_HOSTED_MAIL_FROM", !domain && "CYRIS_STORE_HOSTED_READER_HOST"];
    const kind = invitation ? "invitation" : "sign_in";
    const tell = (tenant, cause) => {
      try {
        alert?.(kind, tenant, cause)?.catch?.(() => {});
      } catch {
        // An alert that cannot be raised never changes the answer.
      }
    };
    if (unset.some(Boolean)) {
      tell(null, "unset");
      return { error: `the Worker has no ${unset.filter(Boolean).join(", ")}, so no link can be mailed` };
    }
    const email = normalEmail(rawEmail);
    const token = newToken();
    const issued = await issue(email, await tokenHash(token), { invitation });
    if (issued.refused) {
      // A cap reached is the operator's to see, since it may hold a reader's own link back; the
      // line names the cap, never the address.
      if (issued.capped) console.warn(`sign-in mail held: the ${issued.capped} cap on asking is reached`);
      return { refused: issued.refused };
    }
    try {
      await mail.send({ ...signInMail({ to: email, domain, token, next, invitation, authorize }), from });
    } catch (error) {
      const code = String(error?.code ?? error?.name ?? "unknown error");
      console.error("sign-in mail not sent:", code);
      tell(issued.tenant, "send_failed");
      return { error: `the sign-in mail was not sent: ${code}` };
    }
    return { sent: true, tenant: issued.tenant, expires_at: issued.expires_at };
  };
}

// The tokens of docs/design/ui-language.md §2 this page uses, as _tokens.css.j2 has them. No web
// font: the page's policy loads nothing from another site, so it keeps the system faces. The OAuth
// consent page (hosted_oauth.js) is the same card.
export const STYLE =
  ":root{--bg:#07070a;--bg-elev:#0d0d12;--surface:#11111a;--border-strong:#2a2a40;--text:#ebebf2;--text-dim:#8a8aa0;--accent:#c6ff3d;" +
  "--r-tag:999px;--r-field:12px;--r-step:24px;" +
  "--glow-primary:0 0 28px -8px color-mix(in srgb, var(--accent) 50%, transparent);--shadow-card:0 24px 70px -30px rgba(0, 0, 0, .55);" +
  "--font-sans:system-ui,-apple-system,sans-serif;--font-mono:ui-monospace,monospace}" +
  "*{margin:0;padding:0;box-sizing:border-box}" +
  "body{background:var(--bg);color:var(--text);font:16px/1.5 var(--font-sans);display:grid;place-items:center;min-height:100vh;padding:24px}" +
  "main{width:100%;max-width:440px;background:color-mix(in srgb, var(--bg-elev) 90%, var(--surface));border:1px solid color-mix(in srgb, var(--border-strong) 75%, transparent);border-radius:var(--r-step);padding:32px;box-shadow:var(--shadow-card)}" +
  "h1{font-size:24px;font-weight:600;letter-spacing:-.025em;line-height:1.3;margin-bottom:16px}p{color:var(--text-dim);margin-bottom:16px}" +
  "label{display:block;font-family:var(--font-mono);font-size:12px;font-weight:500;letter-spacing:.1em;text-transform:uppercase;color:var(--text-dim);margin-bottom:8px}" +
  "input{width:100%;height:48px;padding:0 16px;margin-bottom:16px;background:var(--bg);color:var(--text);border:1px solid var(--border-strong);border-radius:var(--r-field);font:inherit}" +
  "input:focus{border-color:var(--accent)}" +
  "button{height:46px;padding:0 24px;background:var(--accent);color:var(--bg);border:1px solid var(--accent);border-radius:var(--r-tag);font:inherit;font-size:13px;font-weight:600;line-height:1;cursor:pointer;box-shadow:var(--glow-primary)}" +
  "a{color:var(--accent)}.legal{margin:24px 0 0;font-size:13px}";

// Moves the link's token from the fragment into the form, then drops the fragment from the
// address bar and the history, so a later visit or a shared screen does not carry it.
const CONFIRM_SCRIPT =
  "const token = location.hash.slice(1);" +
  "history.replaceState(null, '', location.pathname);" +
  "document.getElementById('token').value = token;" +
  "document.getElementById(token ? 'confirm' : 'missing').hidden = false;";

const sha256Base64 = async (text) =>
  btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))));
let confirmHash;

// The one script any sign-in page runs is CONFIRM_SCRIPT, allowed by its hash.
async function pagePolicy() {
  confirmHash ??= sha256Base64(CONFIRM_SCRIPT);
  return [
    "default-src 'none'",
    `script-src 'sha256-${await confirmHash}'`,
    "style-src 'unsafe-inline'",
    "form-action 'self'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}

// Every sign-in page links the help page, the privacy policy and terms, which a reader may read
// before signing in.
const legalLinks = () =>
  `<p class="legal"><a href="${HELP_PATH}">${escape(t("sign_in.help"))}</a> · ` +
  `<a href="${PRIVACY_PATH}">${escape(t("sign_in.privacy"))}</a> · ` +
  `<a href="${TERMS_PATH}">${escape(t("sign_in.terms"))}</a></p>`;

// Every response is `Referrer-Policy: no-referrer` (PRIVATE_HEADERS), under which a browser posts
// a form with `Origin: null` (Fetch, "append a request `Origin` header") and crossSite refuses it.
// `same-origin` sends this origin to this site and still no referrer anywhere else; a form has no
// `referrerpolicy` attribute, so the page declares it for itself.
async function page(title, body, { status = 200, script = "", cookie } = {}) {
  const html =
    `<!doctype html><html lang="${LANGUAGE}"><head><meta charset="utf-8">` +
    '<meta name="referrer" content="same-origin">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    `<title>${escape(title)}</title><style>${STYLE}</style></head>` +
    `<body><main><h1>${escape(title)}</h1>${body}${legalLinks()}</main>${script && `<script>${script}</script>`}</body></html>`;
  const headers = new Headers({
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    "Content-Security-Policy": await pagePolicy(),
    ...PRIVATE_HEADERS,
  });
  if (cookie) headers.append("Set-Cookie", cookie);
  return new Response(html, { status, headers });
}

function redirect(location, cookie) {
  const headers = new Headers({ Location: location, "Cache-Control": "no-store", ...PRIVATE_HEADERS });
  if (cookie) headers.append("Set-Cookie", cookie);
  return new Response(null, { status: 303, headers });
}

const askForm = (next = "/") =>
  `<form method="post" action="/login"><label for="email">${escape(t("sign_in.email_label"))}</label>` +
  '<input id="email" name="email" type="email" autocomplete="email" required>' +
  nextField(next) +
  `<button type="submit">${escape(t("sign_in.send"))}</button></form>`;

const askAgain = () => `<p><a href="/login">${escape(t("sign_in.ask_again"))}</a></p>`;

const refused = () =>
  new Response(JSON.stringify({ error: "a sign-in form is sent from this site" }), {
    status: 403,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...PRIVATE_HEADERS },
  });

// The form fields of a POST, or an empty set for a body that is not a form.
async function formOf(request) {
  try {
    return new URLSearchParams(await request.text());
  } catch {
    return new URLSearchParams();
  }
}

// Answers a request on one of LOGIN_PATHS. `deps`: `signIn(email)` (createSignIn's), `waitUntil`,
// `redeem(codeHash, sessionHash)` (the registry's `redeemSignIn`), `endSession(sessionHash)`, and
// `authorize`, whether the Worker has OAuth, so a sign-in may return to the consent page.
export async function handleLogin(request, deps) {
  const url = new URL(request.url);
  const path = url.pathname;
  const pages = { authorize: deps.authorize === true };
  const next = returnTo(url.searchParams.get("next"), url.origin, pages);
  const method = request.method === "HEAD" ? "GET" : request.method;
  if (method !== "GET" && method !== "POST") return page(t("sign_in.title"), askForm(), { status: 405 });
  if (method === "POST" && crossSite(request)) return refused();

  if (path === "/login") {
    if (method === "GET") return page(t("sign_in.title"), `<p>${escape(t("sign_in.intro"))}</p>${askForm(next)}`);
    // The registry is asked, and the mail sent, after the answer: the answer and its timing are
    // the same for an address on the list and one off it.
    const form = await formOf(request);
    const email = normalEmail(form.get("email"));
    if (isEmail(email)) {
      const back = returnTo(form.get("next"), url.origin, pages);
      deps.waitUntil(deps.signIn(email, { next: back }).catch((error) => console.error("sign-in failed:", String(error?.message ?? error))));
    }
    return page(t("sign_in.title"), `<p>${escape(t("sign_in.sent", { minutes: MINUTES }))}</p>${askAgain()}`);
  }

  if (path === "/login/confirm") {
    if (method === "GET") {
      const body =
        `<form id="confirm" method="post" action="/login/confirm" hidden><input id="token" name="token" type="hidden">` +
        nextField(next) +
        `<button type="submit">${escape(t("sign_in.confirm"))}</button>` +
        `<p>${escape(t("sign_in.agree"))}</p></form>` +
        `<div id="missing" hidden><p>${escape(t("sign_in.confirm_missing"))}</p>${askAgain()}</div>`;
      return page(t("sign_in.confirm_title"), body, { script: CONFIRM_SCRIPT });
    }
    const form = await formOf(request);
    const token = form.get("token");
    const session = newToken();
    const redeemed = isToken(token) ? await deps.redeem(await tokenHash(token), await tokenHash(session)) : null;
    if (!redeemed) {
      return page(t("sign_in.confirm_title"), `<p>${escape(t("sign_in.failed"))}</p>${askAgain()}`, { status: 400 });
    }
    return redirect(returnTo(form.get("next"), url.origin, pages), sessionCookie(session));
  }

  // /logout
  if (method === "GET") {
    const body = `<form method="post" action="/logout"><button type="submit">${escape(t("sign_in.sign_out"))}</button></form>`;
    return page(t("sign_in.sign_out_title"), body);
  }
  const token = sessionToken(request);
  if (token) await deps.endSession(await tokenHash(token));
  return redirect("/login", clearedSessionCookie());
}
