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
// With the Worker's Google client set (`googleClient`), a reader may also sign in with Google, bound
// to their address through a mailed link (docs/decisions/0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md):
//
//   POST /login/google     from /login: sends the reader to Google, to sign in with the Google
//                          account a link bound
//   POST /login/confirm with provider=google
//                          from the link's page: sends the reader to Google without spending the
//                          link, which the callback spends, binding the account to its address
//   GET  /login/google/callback
//                          where Google sends the reader back: from /login, opens the session and
//                          returns to P; from a link's page, names the link's address and asks
//                          whether to link the account to it
//   POST /login/google/link
//                          the answer to that question: links the account and spends the link, or
//                          declines, spending and binding nothing
//
// The settings page links an account too, with its session as the proof of the address
// (hosted_shared_settings.js answers its routes): `googleLinkStart` makes the flow's cookie and the
// address at Google its script goes to, and the same callback binds the account to that session's
// address and sends the reader back to the settings page.
//
// Every binding that adds an account to an address, from a link's page or the settings page, mails
// that address that it was linked (`createLinkedMail`), after the answer and whatever the send does.
//
// Without it the confirm page and /login show no Google button, and both Google paths are the
// fixed 404 any path no route serves gets.
//
// The token travels in the link's fragment and then in a POST body, never in a URL a server or
// a log sees, and the confirm page asks for a press: a mail scanner that opens the link spends
// nothing. On the way through Google it waits in the flow's own cookie, never in a URL either.
// Every string a reader sees is a key of src/cyris/locales/en.json (ADR-0027).

import EN from "../../../src/cyris/locales/en.json";
import { MessageFormat } from "../../../src/cyris/entrypoints/static/vendor/messageformat.js";
import LEGAL from "./hosted_legal.json";
import BUILT from "./shared_settings.build.json";
import { HELP_PATH, PRIVACY_PATH, TERMS_PATH } from "./hosted_legal.js";
import { PRIVATE_HEADERS, isSitePath } from "./hosted_pages.js";
import { ONBOARDING_PAGE } from "./hosted_onboarding.js";
import { SHARED_PAGE } from "./hosted_shared_settings.js";
import { googleLinkedMessage, signInMessage } from "./hosted_sign_in_mail.js";
import { returnPath } from "./router.js";
import {
  GOOGLE_FLOW_TTL_MS,
  SIGN_IN_TTL_MS,
  clearedSessionCookie,
  crossSite,
  formToken,
  isEmail,
  isToken,
  newToken,
  normalEmail,
  sameText,
  sessionCookie,
  sessionToken,
  tokenHash,
} from "./hosted_session.js";

const GOOGLE_PATH = "/login/google";
const GOOGLE_CALLBACK_PATH = "/login/google/callback";
const GOOGLE_LINK_PATH = "/login/google/link";
const GOOGLE_PATHS = new Set([GOOGLE_PATH, GOOGLE_CALLBACK_PATH, GOOGLE_LINK_PATH]);
export const LOGIN_PATHS = new Set(["/login", "/login/confirm", "/logout", ...GOOGLE_PATHS]);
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

// The Google sign-in's OAuth client, the hosted Worker's own secrets (grade C): `scripts/hosted.sh
// secrets` sets them, never SECRETS in index.js, and no container is handed them (ADR-0103).
export const GOOGLE_SECRETS = ["CYRIS_HOSTED_GOOGLE_CLIENT_ID", "CYRIS_HOSTED_GOOGLE_CLIENT_SECRET"];

// What handleLogin's `google` takes: the client, the callback on the reader host `domain` that the
// client registers, and `fetch`, the call to Google's token endpoint, which a test fakes. Null unless
// both secrets are set, which leaves every page and path as it was without them.
export function googleClient(env, { domain, fetch }) {
  const [id, secret] = GOOGLE_SECRETS.map((name) => env[name]);
  if (!id || !secret || !domain) return null;
  return { id, secret, redirectUri: `https://${domain}${GOOGLE_CALLBACK_PATH}`, fetch };
}

// Google's OpenID Connect endpoints and the issuers its ID tokens name
// (https://developers.google.com/identity/openid-connect/openid-connect).
const GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth";
const GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token";
const GOOGLE_ORIGIN = new URL(GOOGLE_AUTH_URL).origin;
const GOOGLE_ISSUERS = new Set(["https://accounts.google.com", "accounts.google.com"]);
// The provider an identity row of the registry names.
export const GOOGLE = "google";

// The flow's cookie: `state`, the PKCE verifier, the page to return to and, from a link's page, the
// link's own token, until Google sends the reader back. `__Host-`, as the session's is, so it is
// this host's alone; Lax, since Google's answer is a top-level navigation from another site.
const GOOGLE_COOKIE = "__Host-google_sign_in";
const GOOGLE_COOKIE_ATTRIBUTES = "Path=/; Secure; HttpOnly; SameSite=Lax";
const googleCookie = (value) => `${GOOGLE_COOKIE}=${value}; Max-Age=${GOOGLE_FLOW_TTL_MS / 1000}; ${GOOGLE_COOKIE_ATTRIBUTES}`;
const clearedGoogleCookie = () => `${GOOGLE_COOKIE}=; Max-Age=0; ${GOOGLE_COOKIE_ATTRIBUTES}`;

// The confirm step's cookie (ADR-0103): the link's raw token, Google's subject and the page to return
// to, from Google's answer until the reader links or declines, as long as the flow's. Unlike the
// flow's, what it carries was checked here, at Google's answer, so it is sealed: an HMAC keyed with
// the Worker's Google client secret, so no reader can write one with another subject or link in it.
// The secret is also sent to Google's token endpoint and shown to the Google Cloud project's members,
// so whoever holds it could seal one too; ADR-0103 weighs that.
const LINK_COOKIE = "__Host-google_link";
const linkCookie = (value) => `${LINK_COOKIE}=${value}; Max-Age=${GOOGLE_FLOW_TTL_MS / 1000}; ${GOOGLE_COOKIE_ATTRIBUTES}`;
const clearedLinkCookie = () => `${LINK_COOKIE}=; Max-Age=0; ${GOOGLE_COOKIE_ATTRIBUTES}`;

const base64url = (bytes) => btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
const unbase64url = (text) => atob(text.replaceAll("-", "+").replaceAll("_", "/"));

// What ties a flow the settings page started to the session that started it: a hash, under a label
// of its own, of the session's form token (hosted_session.js `formToken`), which the settings page's
// route already holds and which only that session's token makes; never the registry's hash of the
// token, which would open the session. The callback binds only for the session the request's own
// cookie carries, and only when this is that session's, so a flow begun by one session cannot bind
// an account to another's address.
const sessionBinding = (form) => tokenHash(`google link\u0000${form}`);
const isHash = (value) => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

// Where the settings page shows how a link from it ended: its Account category, with the notice
// each names (settings.js reads the hash).
export const SETTINGS_LINKED = `${SHARED_PAGE}#google-linked`;
export const SETTINGS_BOUND_ELSEWHERE = `${SHARED_PAGE}#google-elsewhere`;
export const SETTINGS_LINK_FAILED = `${SHARED_PAGE}#google-failed`;
const SETTINGS_ACCOUNT = `${SHARED_PAGE}#account`;

// The flow the request's cookie carries, `{state, verifier, next, token, session}`, `token` present
// when the flow began on a link's page and `session` when it began on the settings page, neither
// when it began at /login, or null for none or one of the wrong shape. Each value is checked as the
// start made it, so a cookie a reader wrote in their own browser can carry nothing else.
function googleFlow(request) {
  for (const part of (request.headers.get("Cookie") ?? "").split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name !== GOOGLE_COOKIE) continue;
    try {
      const flow = JSON.parse(unbase64url(value.join("=")));
      const shaped =
        isToken(flow.state) &&
        isToken(flow.verifier) &&
        typeof flow.next === "string" &&
        (flow.token === undefined || isToken(flow.token)) &&
        (flow.session === undefined || isHash(flow.session)) &&
        !(flow.token && flow.session);
      return shaped ? flow : null;
    } catch {
      return null;
    }
  }
  return null;
}

// The seal of a confirm cookie's `payload`, as hex, under a label of its own.
async function linkSeal(google, payload) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(google.secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`google link\u0000${payload}`));
  return [...new Uint8Array(mac)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

// The confirm cookie for `pending`, `{id, token, subject, next, expires}`: `id` a random value the
// confirm page's form carries too, `expires` in milliseconds.
async function pendingLinkCookie(google, pending) {
  const payload = base64url(new TextEncoder().encode(JSON.stringify(pending)));
  return linkCookie(`${payload}.${await linkSeal(google, payload)}`);
}

// The pending link the request's confirm cookie carries, or null for none, one whose seal is not
// this Worker's, one of the wrong shape and one past its time.
async function pendingLink(google, request, now) {
  for (const part of (request.headers.get("Cookie") ?? "").split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name !== LINK_COOKIE) continue;
    const [payload = "", seal = "", ...rest] = value.join("=").split(".");
    if (rest.length || !payload || !sameText(seal, await linkSeal(google, payload))) return null;
    try {
      const pending = JSON.parse(unbase64url(payload));
      const shaped =
        isToken(pending.id) && isToken(pending.token) && typeof pending.subject === "string" && pending.subject && typeof pending.next === "string";
      return shaped && pending.expires > now.getTime() ? pending : null;
    } catch {
      return null;
    }
  }
  return null;
}

// The way to Google, `{url, cookie}`: a fresh `state` and PKCE verifier (S256) in the flow's cookie
// with `next` and, from a link's page, the link's raw token, never its hash: the registry keeps only
// hashes so that its rows open nothing, and a hash taken back from a cookie would make them
// credentials again. The callback hashes the token itself. From the settings page, `session` is
// the session's `sessionBinding` in place of a token.
async function googleStart(google, next, { token, session } = {}) {
  const flow = { state: newToken(), verifier: newToken(), next, ...(token ? { token } : {}), ...(session ? { session } : {}) };
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(flow.verifier));
  const query = new URLSearchParams({
    client_id: google.id,
    redirect_uri: google.redirectUri,
    response_type: "code",
    scope: "openid email",
    state: flow.state,
    code_challenge: base64url(new Uint8Array(digest)),
    code_challenge_method: "S256",
    prompt: "select_account",
  });
  return { url: `${GOOGLE_AUTH_URL}?${query}`, cookie: googleCookie(base64url(new TextEncoder().encode(JSON.stringify(flow)))) };
}

// Sends the reader to Google (`googleStart`).
async function startGoogle(google, next, token) {
  const { url, cookie } = await googleStart(google, next, { token });
  return redirect(url, cookie);
}

// The settings page's link: the way to Google, `{url, cookie}`, for the live session whose form token
// is `form`, to come back to the settings page. The page's own script goes to `url`: its policy lets
// no form leave it (hosted_shared_settings.js `sharedPagePolicy`).
export async function googleLinkStart(google, form) {
  return googleStart(google, SHARED_PAGE, { session: await sessionBinding(form) });
}

// The Google subject the authorization `code` stands for, or null when the exchange fails or its ID
// token is refused: another issuer, another client's audience, past its expiry, or no subject.
// WHY no signature check: the ID token comes straight from Google's token endpoint, over HTTPS,
// in answer to a request this Worker authenticated with its client secret, and Google's OpenID
// Connect guide says such a token can be trusted without validating it
// (https://developers.google.com/identity/openid-connect/openid-connect, "Obtain user information
// from the ID token"). Its email is not read: the address is the mailed link's (ADR-0103).
async function googleSubject(google, code, verifier, now) {
  try {
    const response = await google.fetch(GOOGLE_TOKEN_URL, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        code,
        client_id: google.id,
        client_secret: google.secret,
        redirect_uri: google.redirectUri,
        grant_type: "authorization_code",
        code_verifier: verifier,
      }).toString(),
    });
    if (!response.ok) {
      console.error("google sign-in: the token exchange was refused:", response.status);
      return null;
    }
    const { id_token: idToken } = await response.json();
    const claims = JSON.parse(new TextDecoder().decode(Uint8Array.from(unbase64url(String(idToken).split(".")[1] ?? ""), (c) => c.charCodeAt(0))));
    const audience = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
    if (!GOOGLE_ISSUERS.has(claims.iss) || !audience.includes(google.id) || !(claims.exp * 1000 > now.getTime())) return null;
    return typeof claims.sub === "string" && claims.sub ? claims.sub : null;
  } catch (error) {
    console.error("google sign-in: the token exchange failed:", String(error?.name ?? "unknown error"));
    return null;
  }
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

// `tellLinked({email, tenant}, at)`: mails `email` that a Google account was linked to its sign-in at
// `at` (hosted_sign_in_mail.js `googleLinkedMessage`), from `from` through `mail`, the sign-in's own
// binding and sender, a reply going to the support address the mail names. Called only when a binding
// was added, never for one the address held already, and handed to waitUntil, so the sign-in's
// answer never waits on it or changes with it. A send that fails, or a Worker with no mail binding,
// sender or reader host, is logged and told to the operator through `alert(kind, tenant, cause)` as
// createSignIn tells a failed sign-in mail, naming neither the address nor the account. Answers
// `{sent}` or `{error}`.
export function createLinkedMail({ mail, from, domain, alert }) {
  return async ({ email, tenant = null }, at) => {
    const tell = (cause) => {
      try {
        alert?.("google_linked", tenant, cause)?.catch?.(() => {});
      } catch {
        // An alert that cannot be raised never changes the answer.
      }
    };
    const unset = [!mail && "MAIL binding", !from && "CYRIS_HOSTED_MAIL_FROM", !domain && "CYRIS_STORE_HOSTED_READER_HOST"];
    if (unset.some(Boolean)) {
      tell("unset");
      return { error: `the Worker has no ${unset.filter(Boolean).join(", ")}, so no mail can be sent` };
    }
    try {
      const support = LEGAL.contacts.support;
      await mail.send({ to: email, replyTo: support, from, ...googleLinkedMessage({ domain, at, support, tag: LANGUAGE }) });
    } catch (error) {
      const code = String(error?.code ?? error?.name ?? "unknown error");
      console.error("google linked mail not sent:", code);
      tell("send_failed");
      return { error: `the google linked mail was not sent: ${code}` };
    }
    return { sent: true };
  };
}

// Tells the address a binding was just added to, after the answer (`createLinkedMail`): `added` is
// the registry's answer, which names the address only when its row is new.
function tellIfLinked(deps, added, now) {
  if (!added?.linked || !added.email || !deps.tellLinked) return;
  deps.waitUntil(
    Promise.resolve()
      .then(() => deps.tellLinked({ email: added.email, tenant: added.tenant ?? null }, now))
      .catch((error) => console.error("google linked mail failed:", String(error?.message ?? error))),
  );
}

// The tokens of docs/design/ui-language.md §2 this page uses, as _tokens.css.j2 has them. They draw
// in the system faces; the one web font is Google Sans, in the Google button alone (GOOGLE_STYLE),
// which the page's policy takes from this site like everything else it loads. The OAuth consent page
// (hosted_oauth.js) is the same card.
export const STYLE =
  ":root{--bg:#07070a;--bg-elev:#0d0d12;--surface:#11111a;--surface-2:#161622;--border-strong:#2a2a40;--text:#ebebf2;--text-dim:#8a8aa0;--accent:#c6ff3d;" +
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
  "button.secondary{background:color-mix(in srgb, var(--surface-2) 75%, transparent);color:var(--text-dim);border-color:var(--border-strong);box-shadow:none}" +
  "button.secondary:hover{color:var(--text)}form+form,.note{margin-top:16px}" +
  "a{color:var(--accent)}.legal{margin:24px 0 0;font-size:13px}";

// The Google button's rules, as the settings page links them (static/google-button.css, which says why
// the button is not drawn in the tokens above), without the comment, and with the face and the G the
// Worker serves to anyone (hosted_shared_settings.js `serveFont`). Only a page with a Google button
// carries it and the policy that lets its font and its G load (pagePolicy).
const GOOGLE_STYLE = BUILT.files["/static/google-button.css"].body.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ").trim();

// With Google, the two ways to sign in are peers (owner, 2026-12-17): this site's button takes the
// Google button's colours, outline and 40px height, both as wide as the card (ui-language.md §6).
const PEER_STYLE =
  "form+form.peers{margin-top:12px}" +
  "button.peer{display:block;position:relative;width:100%;height:40px;background:#131314;color:#e3e3e3;border-color:#8e918f;font-size:14px;font-weight:500;box-shadow:none}" +
  "button.peer::after{content:'';position:absolute;inset:-2px 0}button.peer:active{opacity:.7}" +
  ".peers .google-button{display:flex;width:100%;justify-content:center}.peers .peer+.google-button{margin-top:12px}" +
  // The G sits at the left edge, as Google's own button does by default (logo_alignment "left"), so
  // the two buttons' words are centred on one axis.
  ".peers .google-button::before,.peer-mark{position:absolute;left:11px;top:calc(50% - 10px)}" +
  // Cyris's ring mark where the G is on the other, at its size, so neither button looks the heavier.
  ".peer-mark{width:20px;height:20px;fill:var(--accent)}";

// The shapes of the site bar's mark (_brand_mark.html.j2), which tests/test_ui_spec.py holds them to.
const PEER_MARK = '<svg class="peer-mark" viewBox="0 0 128 128" aria-hidden="true" focusable="false"><path d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(120 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(240 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><circle cx="64" cy="64" r="12"/></svg>';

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

// The one script any sign-in page runs is CONFIRM_SCRIPT, allowed by its hash. A page with a form
// that leads to Google also lets a form reach Google: a browser holds the redirect after a form's
// POST to form-action too. It loads the Google button's font and G from this site alone (`'self'`),
// and no page loads anything from Google's.
async function pagePolicy({ google = false } = {}) {
  confirmHash ??= sha256Base64(CONFIRM_SCRIPT);
  return [
    "default-src 'none'",
    `script-src 'sha256-${await confirmHash}'`,
    "style-src 'unsafe-inline'",
    ...(google ? ["font-src 'self'", "img-src 'self'"] : []),
    google ? `form-action 'self' ${GOOGLE_ORIGIN}` : "form-action 'self'",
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
async function page(title, body, { status = 200, script = "", cookie = [], google = false } = {}) {
  const html =
    `<!doctype html><html lang="${LANGUAGE}"><head><meta charset="utf-8">` +
    '<meta name="referrer" content="same-origin">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    `<title>${escape(title)}</title><style>${STYLE}${google ? GOOGLE_STYLE + PEER_STYLE : ""}</style></head>` +
    `<body><main><h1>${escape(title)}</h1>${body}${legalLinks()}</main>${script && `<script>${script}</script>`}</body></html>`;
  const headers = new Headers({
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    "Content-Security-Policy": await pagePolicy({ google }),
    ...PRIVATE_HEADERS,
  });
  for (const each of [cookie].flat()) if (each) headers.append("Set-Cookie", each);
  return new Response(html, { status, headers });
}

function redirect(location, ...cookies) {
  const headers = new Headers({ Location: location, "Cache-Control": "no-store", ...PRIVATE_HEADERS });
  for (const cookie of cookies) headers.append("Set-Cookie", cookie);
  return new Response(null, { status: 303, headers });
}

const askForm = (next = "/", paired = false) =>
  `<form method="post" action="/login"${paired ? ' class="peers"' : ""}><label for="email">${escape(t("sign_in.email_label"))}</label>` +
  '<input id="email" name="email" type="email" autocomplete="email" required>' +
  nextField(next) +
  `<button type="submit"${paired ? ' class="peer"' : ""}>${paired ? PEER_MARK : ""}${escape(t("sign_in.send"))}</button></form>`;

const askAgain = () => `<p><a href="/login">${escape(t("sign_in.ask_again"))}</a></p>`;

// The Google button under /login's form, with the page to return to.
const googleForm = (next = "/") =>
  `<form method="post" action="${GOOGLE_PATH}" class="peers">` +
  nextField(next) +
  `<button type="submit" class="google-button">${escape(t("sign_in.google"))}</button></form>`;

// /login's page: the form that asks for a link, and the Google button when the Worker has a client.
const loginPage = (next, google, options = {}) =>
  page(t("sign_in.title"), `<p>${escape(t("sign_in.intro"))}</p>${askForm(next, Boolean(google))}${google ? googleForm(next) : ""}`, { ...options, google: Boolean(google) });

const failedPage = (cookie) =>
  page(t("sign_in.confirm_title"), `<p>${escape(t("sign_in.failed"))}</p>${askAgain()}`, { status: 400, cookie });

// The confirm step: the address the link was mailed to, which the Google account will be bound to,
// so a reader who opened someone else's link, forwarded or sent to trick them, sees it is not
// theirs before their account is tied to it for good (ADR-0103). Its form names `binding`, the id of
// the sealed binding it was drawn for: a browser holds one confirm cookie, so a page drawn before
// another link's confirm replaced it must not link the account to that other link's address.
const linkConfirmPage = (email, binding, cookies) =>
  page(
    t("sign_in.google_link_title"),
    `<p>${escape(t("sign_in.google_link", { address: email }))}</p>` +
      `<form method="post" action="${GOOGLE_LINK_PATH}"><input type="hidden" name="binding" value="${escape(binding)}">` +
      `<button type="submit" name="decision" value="link">${escape(t("sign_in.google_link_confirm"))}</button> ` +
      `<button type="submit" name="decision" value="decline" class="secondary">${escape(t("sign_in.google_link_decline"))}</button></form>`,
    { cookie: cookies },
  );

// A confirm page whose binding a later one in the same browser replaced: nothing is linked, and the
// later page's binding is left as it is.
const replacedLinkPage = () =>
  page(t("sign_in.google_link_title"), `<p>${escape(t("sign_in.google_link_replaced"))}</p>${askAgain()}`, { status: 409 });

// A Google account already bound to another address: the link is unspent, and its own Sign in works.
const boundElsewherePage = (cookie) =>
  page(t("sign_in.confirm_title"), `<p>${escape(t("sign_in.google_bound_elsewhere"))}</p>${askAgain()}`, { status: 409, cookie });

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

// Answers a request on one of LOGIN_PATHS, or null, the fixed 404, for a Google path while the
// Worker has no Google client. `deps`: `signIn(email)` (createSignIn's), `waitUntil`,
// `redeem(codeHash, sessionHash, {identity})` (the registry's `redeemSignIn`),
// `identitySignIn(identity, sessionHash)` and `signInLink(codeHash, {identity})` (the registry's),
// `endSession(sessionHash)`, `linkIdentity(sessionHash, identity)` (the registry's), `tellLinked`
// (`createLinkedMail`'s), `authorize`,
// whether the Worker has OAuth, so a sign-in may return to the consent page, and `google`,
// `googleClient`'s, or null.
export async function handleLogin(request, deps, { now = new Date() } = {}) {
  const url = new URL(request.url);
  const path = url.pathname;
  const google = deps.google ?? null;
  if (!google && GOOGLE_PATHS.has(path)) return null;
  const pages = { authorize: deps.authorize === true };
  const next = returnTo(url.searchParams.get("next"), url.origin, pages);
  const method = request.method === "HEAD" ? "GET" : request.method;
  if (method !== "GET" && method !== "POST") return page(t("sign_in.title"), askForm(), { status: 405 });
  if (method === "POST" && crossSite(request)) return refused();

  if (path === GOOGLE_PATH) {
    if (method !== "POST") return loginPage(next, google, { status: 405 });
    return startGoogle(google, returnTo((await formOf(request)).get("next"), url.origin, pages));
  }

  if (path === GOOGLE_CALLBACK_PATH) {
    // Not HEAD either: the callback spends Google's one-time code, which only a navigation may do.
    if (request.method !== "GET") return loginPage(next, google, { status: 405 });
    return googleCallback(request, url, deps, google, pages, now);
  }

  if (path === GOOGLE_LINK_PATH) {
    if (method !== "POST") return loginPage(next, google, { status: 405 });
    return googleLink(request, url, deps, google, pages, now);
  }

  if (path === "/login") {
    if (method === "GET") return loginPage(next, google);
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
      // With Google, the form's second button sends the same token there instead of spending it.
      const withGoogle = google
        ? ` <button type="submit" name="provider" value="${GOOGLE}" class="google-button">${escape(t("sign_in.google"))}</button>` +
          `<p class="note">${escape(t("sign_in.google_bind"))}</p>`
        : "";
      const body =
        `<form id="confirm" method="post" action="/login/confirm"${google ? ' class="peers"' : ""} hidden><input id="token" name="token" type="hidden">` +
        nextField(next) +
        `<button type="submit"${google ? ' class="peer"' : ""}>${google ? PEER_MARK : ""}${escape(google ? t("sign_in.confirm_peer") : t("sign_in.confirm"))}</button>` +
        withGoogle +
        `<p>${escape(t("sign_in.agree"))}</p></form>` +
        `<div id="missing" hidden><p>${escape(t("sign_in.confirm_missing"))}</p>${askAgain()}</div>`;
      return page(t("sign_in.confirm_title"), body, { script: CONFIRM_SCRIPT, google: Boolean(google) });
    }
    const form = await formOf(request);
    const token = form.get("token");
    const back = returnTo(form.get("next"), url.origin, pages);
    // A link that would open nothing fails here, before the reader is sent through Google for it.
    if (google && form.get("provider") === GOOGLE) {
      return isToken(token) && (await deps.signInLink(await tokenHash(token))) ? startGoogle(google, back, token) : failedPage();
    }
    const session = newToken();
    const redeemed = isToken(token) ? await deps.redeem(await tokenHash(token), await tokenHash(session)) : null;
    if (!redeemed) return failedPage();
    return redirect(back, sessionCookie(session));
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

// Where Google sends the reader back. Refused unless its `state` is the flow cookie's; a reader who
// declined at Google is shown the sign-in page again. From a link's page, an account bound to the
// link's address already is signed in by the link (`redeem`), one bound to another address is told
// so, and any other is asked, on a page that names the address, whether to link it (`googleLink`):
// nothing is spent or bound until the reader answers. From /login, the account is signed in by the
// address a link bound it to (`identitySignIn`), which an account no link bound is told how to do
// once. The flow's cookie is cleared whatever the answer.
async function googleCallback(request, url, deps, google, pages, now) {
  const cleared = clearedGoogleCookie();
  const flow = googleFlow(request);
  const state = url.searchParams.get("state") ?? "";
  if (!flow || !sameText(state, flow.state)) return failedPage(cleared);
  if (flow.session) return settingsLink(request, url, deps, google, flow, now);
  if (url.searchParams.has("error")) return loginPage(returnTo(flow.next, url.origin, pages), google, { cookie: cleared });
  const subject = await googleSubject(google, url.searchParams.get("code") ?? "", flow.verifier, now);
  if (!subject) return failedPage(cleared);
  const identity = { provider: GOOGLE, subject };
  const session = newToken();
  const sessionHash = await tokenHash(session);
  if (flow.token) {
    const codeHash = await tokenHash(flow.token);
    const link = await deps.signInLink(codeHash, { identity });
    if (link?.identity === "other") return boundElsewherePage(cleared);
    if (link?.identity === "none") {
      const pending = { id: newToken(), token: flow.token, subject, next: flow.next, expires: now.getTime() + GOOGLE_FLOW_TTL_MS };
      return linkConfirmPage(link.email, pending.id, [cleared, await pendingLinkCookie(google, pending)]);
    }
    const redeemed = link && (await deps.redeem(codeHash, sessionHash, { identity }));
    if (!redeemed) return failedPage(cleared);
    tellIfLinked(deps, redeemed, now);
  } else if (!(await deps.identitySignIn(identity, sessionHash))) {
    const body = `<p>${escape(t("sign_in.google_unbound"))}</p>${askForm(returnTo(flow.next, url.origin, pages))}`;
    return page(t("sign_in.google_unbound_title"), body, { status: 403, cookie: cleared });
  }
  return redirect(returnTo(flow.next, url.origin, pages), sessionCookie(session), cleared);
}

// Google's return to a flow the settings page started: the account is bound to the address of the
// session the request's cookie carries, which must be the session that started the flow and still
// live, and the reader goes back to the settings page, whose Account category says how it ended. No
// confirm step: the session proves the address, as a mailed link does, and the reader chose to link
// from their own settings page. An account bound to another address binds nothing. A reader who
// declined at Google goes back with nothing said. No session cookie is set or changed.
async function settingsLink(request, url, deps, google, flow, now) {
  const back = (location) => redirect(location, clearedGoogleCookie());
  if (url.searchParams.has("error")) return back(SETTINGS_ACCOUNT);
  const token = sessionToken(request);
  if (!token || !sameText(await sessionBinding(await formToken(token)), flow.session)) return back(SETTINGS_LINK_FAILED);
  const subject = await googleSubject(google, url.searchParams.get("code") ?? "", flow.verifier, now);
  if (!subject) return back(SETTINGS_LINK_FAILED);
  const linked = await deps.linkIdentity(await tokenHash(token), { provider: GOOGLE, subject });
  if (linked?.refused) return back(SETTINGS_BOUND_ELSEWHERE);
  tellIfLinked(deps, linked, now);
  return back(linked ? SETTINGS_LINKED : SETTINGS_LINK_FAILED);
}

// The reader's answer on the confirm page. A decline spends and binds nothing, whatever the cookie
// holds, and clears the cookie of the binding its page was drawn for, so this browser cannot link
// that binding later. To link, the confirm cookie must be this Worker's seal and still in time, and
// the binding the form names must be the cookie's, else nothing is linked and a later page's cookie
// is kept; the link is asked again, so one spent since, or an account bound elsewhere since, is
// refused, and a confirm posted a second time finds its link spent. The confirm cookie is cleared
// whatever else the answer is.
async function googleLink(request, url, deps, google, pages, now) {
  const cleared = clearedLinkCookie();
  const form = await formOf(request);
  const pending = await pendingLink(google, request, now);
  const drawnFor = pending && sameText(form.get("binding") ?? "", pending.id);
  if (form.get("decision") !== "link") {
    // A decline on a page a later one replaced leaves that later page's binding to it.
    const cookie = pending && !drawnFor ? [] : cleared;
    return page(t("sign_in.google_declined_title"), `<p>${escape(t("sign_in.google_declined"))}</p>${askAgain()}`, { cookie });
  }
  if (!pending) return failedPage(cleared);
  if (!drawnFor) return replacedLinkPage();
  const identity = { provider: GOOGLE, subject: pending.subject };
  const codeHash = await tokenHash(pending.token);
  const link = await deps.signInLink(codeHash, { identity });
  if (link?.identity === "other") return boundElsewherePage(cleared);
  const session = newToken();
  const redeemed = link && (await deps.redeem(codeHash, await tokenHash(session), { identity }));
  if (!redeemed) return failedPage(cleared);
  tellIfLinked(deps, redeemed, now);
  return redirect(returnTo(pending.next, url.origin, pages), sessionCookie(session), cleared);
}
