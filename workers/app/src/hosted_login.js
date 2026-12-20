// A hosted reader's sign-in pages and the mail that carries the link: an address on the
// operator's invite list asks for a link, opens it, and gets a session for the tenant the
// registry names. docs/decisions/0033-hosted-readers-sign-in-with-a-mailed-link.md. While the
// operator has sign-up open, an address on no list is mailed a link too, whose first sign-in makes
// its tenant, until the registry holds as many tenants as the operator's cap
// (docs/decisions/0111-anyone-may-sign-up-to-the-hosted-service-up-to-the-operators-cap.md).
// No workerd-only imports: vitest runs this under Node.
//
//   GET  /login[?next=P]   the form that asks for a link
//   GET  /login            says so too while sign-up is open and full, with the waitlist's link
//   POST /login            mails a link if the address is on the list, or may sign up now; one
//                          answer either way
//   GET  /login/confirm[?next=P]
//                          the page the link opens: it moves the token from the fragment into a form,
//                          and shows its buttons only below the address the link signs in to
//   POST /login/confirm with lookup=1
//                          that page's look-up: answers the line naming the link's address, as
//                          JSON, and spends nothing (ADR-0116)
//   POST /login/confirm    spends the link, sets the session cookie, and sends the reader to P, the
//                          page that sent them to sign in, or to /, the latest issue of the tenant
//                          the session names (ADR-0029); a self sign-up's link opened once sign-up
//                          is full spends itself, opens nothing and says so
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
// Without it the confirm page and /login show no Google button, and the three Google paths are the
// fixed 404 any path no route serves gets.
//
// With the Worker's Claude client set (`claudeClient`), a reader may sign in with Claude the same way
// (docs/decisions/0105-a-hosted-reader-may-also-sign-in-with-claude.md): `/login/claude`,
// `/login/claude/callback` and `/login/claude/link` are the three paths above under that name, and
// `claudeLinkStart` is the settings page's. The flow, the confirm step, the notice mail and the
// settings page's row are Google's, run once for each provider (`providerStart`, `providerFlow`,
// `pendingLink`). What differs is Claude's own: the callback's `iss`, a nonce, a client secret in a
// JSON token request, and an ID token whose signature is checked against Claude's published keys
// (`claudeSubject`). Its button is drawn only where the Flagship flag `claude-login` is true for the
// request (`claudeShown`, ADR-0109): the operator's rules in the dashboard pick a browser that opened
// /login?claude=preview once, chosen tenants, or everyone. That hides the button and is no access
// control, since Claude refuses a non-tester itself. With the client unset the paths answer 404 and nothing else changes.
//
// With the Worker's two Turnstile settings set (`loginTurnstile`), every response that draws the email
// form that posts to /login draws Cloudflare's widget inside it, and its policy adds Cloudflare's host to
// `script-src` and `frame-src`; POST /login then asks Siteverify about the form's token before
// `signIn` is called, and a request that does not pass issues no link, writes no row and sends no mail.
// Either setting missing, nothing here changes.
//
// The token travels in the link's fragment and then in a POST body, never in a URL a server or
// a log sees, and the confirm page asks for a press: a mail scanner that opens the link spends
// nothing. The page names the link's address above that press, so a reader handed someone else's link
// can tell it is not theirs (ADR-0116). On the way through Google it waits in the flow's own cookie, never in a URL either.
// Every string a reader sees is a key of src/cyris/locales/en.json (ADR-0027).

import EN from "../../../src/cyris/locales/en.json";
import { MessageFormat } from "../../../src/cyris/entrypoints/static/vendor/messageformat.js";
import LEGAL from "./hosted_legal.json";
import BUILT from "./shared_settings.build.json";
import { HELP_PATH, PRIVACY_PATH, TERMS_PATH, paletteRules } from "./hosted_legal.js";
import { PRIVATE_HEADERS, isSitePath } from "./hosted_pages.js";
import { ONBOARDING_PAGE } from "./hosted_onboarding.js";
import { SHARED_PAGE } from "./hosted_shared_settings.js";
import { CLAUDE, GOOGLE } from "./hosted_identity.js";
import { claudeLinkedMessage, googleLinkedMessage, signInMessage } from "./hosted_sign_in_mail.js";
import { returnPath } from "./router.js";
import { TURNSTILE_MAX_TOKEN_CHARS, TURNSTILE_SITEVERIFY_URL, verifyTurnstile } from "./hosted_waitlist.js";
import { CLAUDE_LOGIN_FLAG, flagOn } from "./hosted_flags.js";
import {
  CLAUDE_PREVIEW_COOKIE,
  CLAUDE_PREVIEW_TTL_MS,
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
const CLAUDE_PATH = "/login/claude";
const CLAUDE_CALLBACK_PATH = "/login/claude/callback";
const CLAUDE_LINK_PATH = "/login/claude/link";
// Each provider's paths, the provider each belongs to and the part it plays: `start`, `callback` or
// `link` (the answer to the confirm step); and, for Claude alone, `stopped`, the page a callback that
// stops before its code is exchanged redirects to.
const PROVIDER_PATHS = new Map([
  [GOOGLE_PATH, [GOOGLE, "start"]],
  [GOOGLE_CALLBACK_PATH, [GOOGLE, "callback"]],
  [GOOGLE_LINK_PATH, [GOOGLE, "link"]],
  [CLAUDE_PATH, [CLAUDE, "start"]],
  [CLAUDE_CALLBACK_PATH, [CLAUDE, "callback"]],
  [CLAUDE_LINK_PATH, [CLAUDE, "link"]],
  ["/login/claude/stopped", [CLAUDE, "stopped"]],
]);
export const LOGIN_PATHS = new Set(["/login", "/login/confirm", "/logout", ...PROVIDER_PATHS.keys()]);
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
// The Claude sign-in's, set the same way (ADR-0105). Its client is confidential with a client secret.
export const CLAUDE_SECRETS = ["CYRIS_HOSTED_CLAUDE_CLIENT_ID", "CYRIS_HOSTED_CLAUDE_CLIENT_SECRET"];

// What handleLogin's `google` takes: the client, the callback on the reader host `domain` that the
// client registers, and `fetch`, the call to Google's token endpoint, which a test fakes. Null unless
// both secrets are set, which leaves every page and path as it was without them.
export function googleClient(env, { domain, fetch }) {
  const [id, secret] = GOOGLE_SECRETS.map((name) => env[name]);
  if (!id || !secret || !domain) return null;
  return { name: GOOGLE, id, secret, redirectUri: `https://${domain}${GOOGLE_CALLBACK_PATH}`, fetch };
}

// What handleLogin's `claude` takes, as `googleClient` is made, with `fetch` the call to Claude's
// discovery document, key set and token endpoint, and `flag(context)` whether the Claude flag is true
// for a request of that context (`claudeShown`). Null unless both secrets are set, and then no page shows a Claude button
// and the three Claude paths are the fixed 404.
export function claudeClient(env, { domain, fetch }) {
  const [id, secret] = CLAUDE_SECRETS.map((name) => env[name]);
  if (!id || !secret || !domain) return null;
  return { name: CLAUDE, id, secret, redirectUri: `https://${domain}${CLAUDE_CALLBACK_PATH}`, fetch, flag: (context) => flagOn(env, CLAUDE_LOGIN_FLAG, context) };
}

// The sign-in form's bot check, Cloudflare Turnstile: the hosted Worker's own settings, which
// `scripts/hosted.sh secrets` sets, never SECRETS in index.js, and no container is handed them. The
// secret is grade C; the widget's site key is public (grade B) and is set the same way, as the Google
// client's ID is. Both set, the form draws the widget and POST /login verifies its token before a
// link is issued; either missing, every page and route is as it is without them.
export const LOGIN_TURNSTILE_SECRETS = ["CYRIS_LOGIN_TURNSTILE_SITEKEY", "CYRIS_LOGIN_TURNSTILE_SECRET"];
// The action the widget is drawn with and Siteverify must report, which tells a token made for this
// form from one made for the waitlist's.
// grade A: a label both ends of one widget agree on, tied to the markup `askForm` draws.
const LOGIN_TURNSTILE_ACTION = "login";
// What Cloudflare's implicit rendering loads and frames: the host of Siteverify's own address, whose
// script is at /turnstile/v0/api.js.
const TURNSTILE_ORIGIN = new URL(TURNSTILE_SITEVERIFY_URL).origin;
const TURNSTILE_SCRIPT_URL = `${TURNSTILE_ORIGIN}/turnstile/v0/api.js`;
// The widget's own field, which the script adds to the form it sits in.
const TURNSTILE_FIELD = "cf-turnstile-response";

// What handleLogin's `turnstile` takes: the widget's `sitekey`, the `secret`, the `hostname` a token
// must name, which is the reader host `domain`, and `fetch`, the call to Siteverify, which a test
// fakes. Null unless both settings and the host are set.
export function loginTurnstile(env, { domain, fetch }) {
  const [sitekey, secret] = LOGIN_TURNSTILE_SECRETS.map((name) => (typeof env[name] === "string" ? env[name].trim() : ""));
  if (!sitekey || !secret || !domain) return null;
  return { sitekey, secret, hostname: domain, fetch };
}

// Whether the Siteverify answer for the form's token is a pass: a token made for this widget, on the
// reader host, and any failure or error of the call counts as none.
async function checked(turnstile, form, request) {
  const token = form.get(TURNSTILE_FIELD);
  if (typeof token !== "string" || token.length === 0 || token.length > TURNSTILE_MAX_TOKEN_CHARS) return false;
  return verifyTurnstile({
    token,
    secret: turnstile.secret,
    remoteip: (request.headers.get("CF-Connecting-IP") ?? "").trim() || undefined,
    expectedHostnames: new Set([turnstile.hostname]),
    action: LOGIN_TURNSTILE_ACTION,
    fetchFn: turnstile.fetch,
  });
}

// Google's OpenID Connect endpoints and the issuers its ID tokens name
// (https://developers.google.com/identity/openid-connect/openid-connect).
const GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth";
const GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token";
const GOOGLE_ORIGIN = new URL(GOOGLE_AUTH_URL).origin;
const GOOGLE_ISSUERS = new Set(["https://accounts.google.com", "accounts.google.com"]);

// Claude's, from "How to sign users in" and "Sign-in scopes, tokens, and claims"
// (https://platform.claude.com/docs/en/manage-claude/oauth-apps/sign-in-with-claude-flow): the
// authorization and token endpoints on auth.claude.com, the one issuer, which the callback's `iss`
// and the ID token's name although the redirect comes from auth.claude.com, and the discovery
// document the signing keys' address is read from. An app's ID tokens are signed ES256 unless the
// operator switches it to RS256 in the Claude Console, and only the one algorithm is accepted.
const CLAUDE_AUTH_URL = "https://auth.claude.com/oauth/authorize";
const CLAUDE_TOKEN_URL = "https://auth.claude.com/v1/oauth/token";
const CLAUDE_ORIGIN = new URL(CLAUDE_AUTH_URL).origin;
const CLAUDE_ISSUER = "https://identity.anthropic.com/users";
const CLAUDE_DISCOVERY_URL = `${CLAUDE_ISSUER}/.well-known/openid-configuration`;
const CLAUDE_ALGORITHM = "ES256";
// How long a call to Claude may take, which the docs' examples bound at ten seconds.
// grade A: the docs' own bound on a call to auth.claude.com (ADR-0105).
const CLAUDE_TIMEOUT_MS = 10_000;
// How far a clock may differ from Claude's before an ID token's `nbf` refuses it.
// grade A: two Workers' clocks and Anthropic's agree to the second, so a minute is slack and no more.
const CLAUDE_CLOCK_SKEW_S = 60;

// What differs between the providers' redirects: where the reader is sent, the one origin the page's
// form may leave for, the scope asked and, for one, a nonce and the account chooser. Claude asks
// `openid` alone, which is what `sub` needs (the docs' examples add `email`, which nothing here reads).
const PROVIDERS = {
  [GOOGLE]: { authorize: GOOGLE_AUTH_URL, origin: GOOGLE_ORIGIN, scope: "openid email", prompt: "select_account", nonce: false },
  [CLAUDE]: { authorize: CLAUDE_AUTH_URL, origin: CLAUDE_ORIGIN, scope: "openid", prompt: null, nonce: true },
};

// A provider's two cookies, `__Host-` as the session's is so each is this host's alone.
const flowCookieName = (client) => `__Host-${client.name}_sign_in`;
const linkCookieName = (client) => `__Host-${client.name}_link`;

// The flow's cookie: `state`, the PKCE verifier, the page to return to and, from a link's page, the
// link's own token, until the provider sends the reader back. Lax, since the provider's answer is a
// top-level navigation from another site.
const FLOW_COOKIE_ATTRIBUTES = "Path=/; Secure; HttpOnly; SameSite=Lax";
const flowCookie = (client, value) => `${flowCookieName(client)}=${value}; Max-Age=${GOOGLE_FLOW_TTL_MS / 1000}; ${FLOW_COOKIE_ATTRIBUTES}`;
const clearedFlowCookie = (client) => `${flowCookieName(client)}=; Max-Age=0; ${FLOW_COOKIE_ATTRIBUTES}`;

// The confirm step's cookie (ADR-0103): the link's raw token, the provider's subject and the page to
// return to, from the provider's answer until the reader links or declines, as long as the flow's.
// Unlike the flow's, what it carries was checked here, at the provider's answer, so it is sealed: an
// HMAC keyed with the Worker's client secret for that provider, so no reader can write one with
// another subject or link in it. The secret is also sent to the provider's token endpoint, and shown
// to the people who manage the app there, so whoever holds it could seal one too; ADR-0103 weighs
// that.
const linkCookie = (client, value) => `${linkCookieName(client)}=${value}; Max-Age=${GOOGLE_FLOW_TTL_MS / 1000}; ${FLOW_COOKIE_ATTRIBUTES}`;
const clearedLinkCookie = (client) => `${linkCookieName(client)}=; Max-Age=0; ${FLOW_COOKIE_ATTRIBUTES}`;

const base64url = (bytes) => btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
const unbase64url = (text) => atob(text.replaceAll("-", "+").replaceAll("_", "/"));

// What ties a flow the settings page started to the session that started it: a hash, under a label
// of its own, of the session's form token (hosted_session.js `formToken`), which the settings page's
// route already holds and which only that session's token makes; never the registry's hash of the
// token, which would open the session. The callback binds only for the session the request's own
// cookie carries, and only when this is that session's, so a flow begun by one session cannot bind
// an account to another's address. The Claude docs ask the same of a logged-in reader's link: that
// the account that started it is still the one logged in when the code is exchanged.
const sessionBinding = (client, form) => tokenHash(`${client.name} link\u0000${form}`);
const isHash = (value) => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

// Where the settings page shows how a link from it ended: its Account category, with the notice
// each names (settings.js reads the hash).
export const SETTINGS_LINKED = `${SHARED_PAGE}#google-linked`;
export const SETTINGS_BOUND_ELSEWHERE = `${SHARED_PAGE}#google-elsewhere`;
export const SETTINGS_LINK_FAILED = `${SHARED_PAGE}#google-failed`;
const SETTINGS_ACCOUNT = `${SHARED_PAGE}#account`;
const SETTINGS_CLAUDE = {
  linked: `${SHARED_PAGE}#claude-linked`,
  elsewhere: `${SHARED_PAGE}#claude-elsewhere`,
  failed: `${SHARED_PAGE}#claude-failed`,
  pending: `${SHARED_PAGE}#claude-pending`,
};
const SETTINGS_GOOGLE = { linked: SETTINGS_LINKED, elsewhere: SETTINGS_BOUND_ELSEWHERE, failed: SETTINGS_LINK_FAILED, pending: SETTINGS_LINK_FAILED };
const settingsNotices = (client) => (client.name === CLAUDE ? SETTINGS_CLAUDE : SETTINGS_GOOGLE);

// The value of the request's cookie `name`, or null.
function cookieOf(request, name) {
  for (const part of (request.headers.get("Cookie") ?? "").split(";")) {
    const [held, ...value] = part.trim().split("=");
    if (held === name) return value.join("=");
  }
  return null;
}

// The flow the request's cookie carries, `{state, verifier, next, nonce, token, session}`, `nonce`
// present for a provider that asks one, `token` when the flow began on a link's page and `session`
// when it began on the settings page, neither when it began at /login, or null for none or one of
// the wrong shape. Each value is checked as the start made it, so a cookie a reader wrote in their
// own browser can carry nothing else.
function providerFlow(client, request) {
  const held = cookieOf(request, flowCookieName(client));
  if (held === null) return null;
  try {
    const flow = JSON.parse(unbase64url(held));
    const shaped =
      isToken(flow.state) &&
      isToken(flow.verifier) &&
      typeof flow.next === "string" &&
      (PROVIDERS[client.name].nonce ? isToken(flow.nonce) : flow.nonce === undefined) &&
      (flow.token === undefined || isToken(flow.token)) &&
      (flow.session === undefined || isHash(flow.session)) &&
      !(flow.token && flow.session);
    return shaped ? flow : null;
  } catch {
    return null;
  }
}

// The seal of a confirm cookie's `payload`, as hex, under a label of its own.
async function linkSeal(client, payload) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(client.secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${client.name} link\u0000${payload}`));
  return [...new Uint8Array(mac)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

// The confirm cookie for `pending`, `{id, token, subject, next, expires}`: `id` a random value the
// confirm page's form carries too, `expires` in milliseconds.
async function pendingLinkCookie(client, pending) {
  const payload = base64url(new TextEncoder().encode(JSON.stringify(pending)));
  return linkCookie(client, `${payload}.${await linkSeal(client, payload)}`);
}

// The pending link the request's confirm cookie carries, or null for none, one whose seal is not
// this Worker's, one of the wrong shape and one past its time.
async function pendingLink(client, request, now) {
  const held = cookieOf(request, linkCookieName(client));
  if (held === null) return null;
  const [payload = "", seal = "", ...rest] = held.split(".");
  if (rest.length || !payload || !sameText(seal, await linkSeal(client, payload))) return null;
  try {
    const pending = JSON.parse(unbase64url(payload));
    const shaped =
      isToken(pending.id) && isToken(pending.token) && typeof pending.subject === "string" && pending.subject && typeof pending.next === "string";
    return shaped && pending.expires > now.getTime() ? pending : null;
  } catch {
    return null;
  }
}

// The way to the provider, `{url, cookie}`: a fresh `state` and PKCE verifier (S256), and for Claude a
// `nonce` the ID token must carry, in the flow's cookie with `next` and, from a link's page, the
// link's raw token, never its hash: the registry keeps only hashes so that its rows open nothing, and
// a hash taken back from a cookie would make them credentials again. The callback hashes the token
// itself. From the settings page, `session` is the session's `sessionBinding` in place of a token.
async function providerStart(client, next, { token, session } = {}) {
  const way = PROVIDERS[client.name];
  const flow = {
    state: newToken(),
    verifier: newToken(),
    next,
    ...(way.nonce ? { nonce: newToken() } : {}),
    ...(token ? { token } : {}),
    ...(session ? { session } : {}),
  };
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(flow.verifier));
  const query = new URLSearchParams({
    client_id: client.id,
    redirect_uri: client.redirectUri,
    response_type: "code",
    scope: way.scope,
    state: flow.state,
    ...(way.nonce ? { nonce: flow.nonce } : {}),
    code_challenge: base64url(new Uint8Array(digest)),
    code_challenge_method: "S256",
    ...(way.prompt ? { prompt: way.prompt } : {}),
  });
  return { url: `${way.authorize}?${query}`, cookie: flowCookie(client, base64url(new TextEncoder().encode(JSON.stringify(flow)))) };
}

// Sends the reader to the provider (`providerStart`).
async function startProvider(client, next, token) {
  const { url, cookie } = await providerStart(client, next, { token });
  return redirect(url, cookie);
}

// The settings page's link: the way to the provider, `{url, cookie}`, for the live session whose form
// token is `form`, to come back to the settings page. The page's own script goes to `url`: its policy
// lets no form leave it (hosted_shared_settings.js `sharedPagePolicy`).
export async function googleLinkStart(google, form) {
  return providerStart(google, SHARED_PAGE, { session: await sessionBinding(google, form) });
}

export async function claudeLinkStart(claude, form) {
  return providerStart(claude, SHARED_PAGE, { session: await sessionBinding(claude, form) });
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

// The text of one base64url part of a JWT, parsed as JSON.
const partOf = (part) => JSON.parse(new TextDecoder().decode(Uint8Array.from(unbase64url(part), (c) => c.charCodeAt(0))));

// A call to Claude's side with the timeout the docs' examples use. A redirect is never followed, so
// the client secret in a request is never sent on to another address.
const claudeCall = (claude, url, init = {}) => claude.fetch(url, { redirect: "manual", signal: AbortSignal.timeout(CLAUDE_TIMEOUT_MS), ...init });

// The public key that signed an ID token whose header names `kid`, or null. The keys are read from
// the `jwks_uri` of Claude's discovery document, not hardcoded, and read afresh for each sign-in, so
// a rotated key is never missed and there is no cached set to go stale: the docs' "fetch the keys
// again if none matches" is satisfied by never holding them. Only a P-256 key of the one algorithm.
async function claudeKey(claude, kid) {
  const discovery = await claudeCall(claude, CLAUDE_DISCOVERY_URL);
  if (!discovery.ok) return null;
  const { jwks_uri: uri } = await discovery.json();
  if (typeof uri !== "string" || !uri.startsWith("https://")) return null;
  const keys = await claudeCall(claude, uri);
  if (!keys.ok) return null;
  const jwk = ((await keys.json()).keys ?? []).find((key) => key.kid === kid && key.alg === CLAUDE_ALGORITHM && key.kty === "EC" && key.crv === "P-256");
  if (!jwk) return null;
  return crypto.subtle.importKey("jwk", { kty: jwk.kty, crv: jwk.crv, x: jwk.x, y: jwk.y }, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
}

// The claims of `idToken` once it passes every check the docs name for it (Step 4): its signature, by
// the key its header's `kid` names and only for the one algorithm; `iss`; `aud`, which is this
// client's ID; `exp` in the future; `nbf`, when present, not ahead of now; and `nonce`, which must be
// the flow's. Null for any other. The docs' ES256 signature is the raw `r||s` WebCrypto verifies.
async function claudeClaims(claude, idToken, nonce, now) {
  const parts = String(idToken).split(".");
  if (parts.length !== 3) return null;
  const header = partOf(parts[0]);
  if (header.alg !== CLAUDE_ALGORITHM || typeof header.kid !== "string") return null;
  const key = await claudeKey(claude, header.kid);
  if (!key) return null;
  const signature = Uint8Array.from(unbase64url(parts[2]), (c) => c.charCodeAt(0));
  if (!(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, signature, new TextEncoder().encode(`${parts[0]}.${parts[1]}`)))) return null;
  const claims = partOf(parts[1]);
  const seconds = now.getTime() / 1000;
  const audience = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (claims.iss !== CLAUDE_ISSUER || !audience.includes(claude.id) || !(claims.exp > seconds)) return null;
  if (claims.nbf !== undefined && !(claims.nbf <= seconds + CLAUDE_CLOCK_SKEW_S)) return null;
  if (typeof claims.nonce !== "string" || !sameText(claims.nonce, nonce)) return null;
  return claims;
}

// The Claude subject the authorization `code` stands for, or null when the exchange fails or its ID
// token is refused (`claudeClaims`) or has no subject. The exchange is a JSON body to the token
// endpoint with the client secret in it as `client_secret`, in place of a client assertion (HTTP
// Basic is not supported). Only `sub` is taken, and `sub` is pairwise, stable for one person within
// this app: no scope beyond `openid` is asked, so no email or name is returned to be read. Nothing
// of the answer is logged but a status or an error's name, so no token or code is.
async function claudeSubject(claude, code, flow, now) {
  try {
    const response = await claudeCall(claude, CLAUDE_TOKEN_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        grant_type: "authorization_code",
        code,
        code_verifier: flow.verifier,
        redirect_uri: claude.redirectUri,
        client_id: claude.id,
        client_secret: claude.secret,
      }),
    });
    if (!response.ok) {
      console.error("claude sign-in: the token exchange was refused:", response.status);
      return null;
    }
    const { id_token: idToken } = await response.json();
    const claims = await claudeClaims(claude, idToken, flow.nonce, now);
    // `sub` is an opaque, case-sensitive string of up to 255 ASCII characters.
    return typeof claims?.sub === "string" && /^[\x20-\x7e]{1,255}$/.test(claims.sub) ? claims.sub : null;
  } catch (error) {
    console.error("claude sign-in: the token exchange failed:", String(error?.name ?? "unknown error"));
    return null;
  }
}

// The subject of `code` at `client`'s provider, or null.
const subjectOf = (client, code, flow, now) =>
  client.name === CLAUDE ? claudeSubject(client, code, flow, now) : googleSubject(client, code, flow.verifier, now);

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

// `tellLinked({email, tenant, provider}, at)`: mails `email` that an account of `provider`, Google
// unless it says Claude, was linked to its sign-in at `at` (hosted_sign_in_mail.js
// `googleLinkedMessage`, `claudeLinkedMessage`), from `from` through `mail`, the sign-in's own
// binding and sender, a reply going to the support address the mail names. Called only when a binding
// was added, never for one the address held already, and handed to waitUntil, so the sign-in's
// answer never waits on it or changes with it. A send that fails, or a Worker with no mail binding,
// sender or reader host, is logged and told to the operator through `alert(kind, tenant, cause)` as
// createSignIn tells a failed sign-in mail, naming neither the address nor the account. Answers
// `{sent}` or `{error}`.
export function createLinkedMail({ mail, from, domain, alert }) {
  return async ({ email, tenant = null, provider = GOOGLE }, at) => {
    const tell = (cause) => {
      try {
        alert?.(`${provider}_linked`, tenant, cause)?.catch?.(() => {});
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
      const message = provider === CLAUDE ? claudeLinkedMessage : googleLinkedMessage;
      await mail.send({ to: email, replyTo: support, from, ...message({ domain, at, support, tag: LANGUAGE }) });
    } catch (error) {
      const code = String(error?.code ?? error?.name ?? "unknown error");
      console.error(`${provider} linked mail not sent:`, code);
      tell("send_failed");
      return { error: `the ${provider} linked mail was not sent: ${code}` };
    }
    return { sent: true };
  };
}

// Tells the address a binding of `client`'s provider was just added to, after the answer
// (`createLinkedMail`): `added` is the registry's answer, which names the address only when its row
// is new.
function tellIfLinked(deps, client, added, now) {
  if (!added?.linked || !added.email || !deps.tellLinked) return;
  deps.waitUntil(
    Promise.resolve()
      .then(() => deps.tellLinked({ email: added.email, tenant: added.tenant ?? null, provider: client.name }, now))
      .catch((error) => console.error(`${client.name} linked mail failed:`, String(error?.message ?? error))),
  );
}

// The tokens of docs/design/ui-language.md §2 this page uses, as _tokens.css.j2 has them, its colours
// from each palette (hosted_legal.js `paletteRules`). They draw
// in the system faces; the one web font is Google Sans, in the Google button alone (GOOGLE_STYLE),
// which the page's policy takes from this site like everything else it loads. The OAuth consent page
// (hosted_oauth.js) is the same card.
export const STYLE =
  ":root{--iris:#bfe47a;--iris-plate:#11111a;--iris-rim:#2a2a40;" +
  "--r-tag:999px;--r-field:12px;--r-step:24px;" +
  "--shadow-card:0 24px 70px -30px rgba(0, 0, 0, .55);" +
  "--font-sans:system-ui,-apple-system,sans-serif;--font-mono:ui-monospace,monospace}" +
  paletteRules(["bg", "bg-elev", "surface", "surface-2", "border-strong", "text", "text-dim", "accent"]) +
  "*{margin:0;padding:0;box-sizing:border-box}" +
  "body{background:var(--bg);color:var(--text);font:16px/1.5 var(--font-sans);display:grid;place-items:center;min-height:100vh;padding:24px}" +
  "main{width:100%;max-width:440px;background:color-mix(in srgb, var(--bg-elev) 90%, var(--surface));border:1px solid color-mix(in srgb, var(--border-strong) 75%, transparent);border-radius:var(--r-step);padding:32px;box-shadow:var(--shadow-card)}" +
  "h1{font-size:24px;font-weight:600;letter-spacing:-.025em;line-height:1.3;margin-bottom:16px}p{color:var(--text-dim);margin-bottom:16px}" +
  "label{display:block;font-family:var(--font-sans);font-size:12px;font-weight:500;color:var(--text-dim);margin-bottom:8px}" +
  "input{width:100%;height:48px;padding:0 16px;margin-bottom:16px;background:var(--bg);color:var(--text);border:1px solid var(--border-strong);border-radius:var(--r-field);font:inherit}" +
  "input:focus{border-color:var(--accent)}" +
  "button{height:46px;padding:0 24px;background:var(--accent);color:var(--bg);border:1px solid var(--accent);border-radius:var(--r-tag);font:inherit;font-size:13px;font-weight:600;line-height:1;cursor:pointer}" +
  "button.secondary{background:color-mix(in srgb, var(--surface-2) 75%, transparent);color:var(--text-dim);border-color:var(--border-strong);box-shadow:none}" +
  "button.secondary:hover{color:var(--text)}form+form,.note{margin-top:16px}" +
  "a{color:var(--accent)}.legal{margin:24px 0 0;font-size:13px}";

// The Google button's rules, as the settings page links them (static/google-button.css, which says why
// the button is not drawn in the tokens above), without the comment, and with the face and the G the
// Worker serves to anyone (hosted_shared_settings.js `serveFont`). Only a page with a Google button
// carries it and the policy that lets its font and its G load (pagePolicy).
const GOOGLE_STYLE = BUILT.files["/static/google-button.css"].body.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ").trim();

// This sheet's generic button rule, and the same rule skipping Claude's button, which the buttons page
// asks of a site's own rules: its button is drawn by its own CSS (CLAUDE_STYLE), so no other rule of
// the page may override it (the generic rule's 46px height and glow would). Only a page that draws the
// Claude button is given the second, so every other page, and every response with the button hidden,
// is the sheet it was; its zero specificity (`:where`) leaves every other rule, the Google button's
// and `.peer`'s included, ranked as it was.
const GENERIC_BUTTON_RULE = "button{height:46px;padding:0 24px;";
const SKIPPING_CLAUDE_RULE = "button:where(:not(.claude-button)){height:46px;padding:0 24px;";
if (!STYLE.includes(GENERIC_BUTTON_RULE)) throw new Error("the sign-in sheet's button rule is not the one CLAUDE_STYLE is told to skip");

// The Claude button's rules, as the settings page links them (static/claude-button.css: the buttons
// page's own CSS, whose one change is its font-size line), without the comment. Its logo is inline
// (CLAUDE_MARK), so the page loads nothing for it. Only a page with a Claude button carries it.
const CLAUDE_STYLE = BUILT.files["/static/claude-button.css"].body.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ").trim();

// Claude's logo as the buttons page gives it, inline, in the button's own text.
// https://platform.claude.com/docs/en/manage-claude/oauth-apps/buttons
const CLAUDE_MARK =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">' +
  '<path fill="#D97757" d="M11.376 24L10.776 23.544L10.44 22.8L10.776 21.312L11.16 19.392L11.472 17.856L11.76 15.96 L11.928 15.336L11.904 15.288L11.784 15.312L10.344 17.28L8.16 20.232L6.432 22.056 L6.024 22.224L5.304 21.864L5.376 21.192L5.784 20.616L8.16 17.568L9.6 15.672L10.536 14.592 L10.512 14.448H10.464L4.128 18.576L3 18.72L2.496 18.264L2.568 17.52L2.808 17.28L4.704 15.96 L9.432 13.32L9.504 13.08L9.432 12.96H9.192L8.4 12.912L5.712 12.84L3.384 12.744L1.104 12.624 L0.528 12.504L0 11.784L0.048 11.424L0.528 11.112L1.224 11.16L2.736 11.28L5.016 11.424 L6.672 11.52L9.12 11.784H9.504L9.552 11.616L9.432 11.52L9.336 11.424L6.96 9.84L4.416 8.16 L3.072 7.176L2.352 6.672L1.992 6.216L1.848 5.208L2.496 4.488L3.384 4.56L3.6 4.608 L4.488 5.304L6.384 6.768L8.88 8.616L9.24 8.904L9.408 8.808V8.736L9.24 8.472L7.896 6.024 L6.456 3.528L5.808 2.496L5.64 1.872C5.576 1.656 5.544 1.416 5.544 1.152L6.288 0.144001 L6.696 0L7.704 0.144001L8.112 0.504001L8.736 1.92L9.72 4.152L11.28 7.176L11.736 8.088 L11.976 8.904L12.072 9.168H12.24V9.024L12.36 7.296L12.6 5.208L12.84 2.52L12.912 1.752 L13.296 0.840001L14.04 0.360001L14.616 0.624001L15.096 1.32L15.024 1.752L14.76 3.6 L14.184 6.504L13.824 8.472H14.04L14.28 8.208L15.264 6.912L16.92 4.848L17.64 4.032 L18.504 3.12L19.056 2.688H20.088L20.832 3.816L20.496 4.992L19.44 6.336L18.552 7.464 L17.28 9.168L16.512 10.536L16.584 10.632H16.752L19.608 10.008L21.168 9.744L22.992 9.432 L23.832 9.816L23.928 10.2L23.592 11.016L21.624 11.496L19.32 11.952L15.888 12.768 L15.84 12.792L15.888 12.864L17.424 13.008L18.096 13.056H19.728L22.752 13.272L23.544 13.8 L24 14.424L23.928 14.928L22.704 15.528L21.072 15.144L17.232 14.232L15.936 13.92H15.744 V14.016L16.848 15.096L18.84 16.896L21.36 19.224L21.48 19.8L21.168 20.28L20.832 20.232 L18.624 18.552L17.76 17.808L15.84 16.2H15.72V16.368L16.152 17.016L18.504 20.544 L18.624 21.624L18.456 21.96L17.832 22.176L17.184 22.056L15.792 20.136L14.376 17.952 L13.224 16.008L13.104 16.104L12.408 23.352L12.096 23.712L11.376 24Z"/>' +
  "</svg>";
// The Claude button, dark under the dark palettes and light under the light ones (claude-button.css),
// in a form's submit button; `attributes` is the
// rest of its tag. The label is one of the phrases the buttons page allows (ADR-0105).
const claudeButton = (attributes = "") =>
  `<button type="submit" ${attributes}class="claude-button claude-button-dark">${CLAUDE_MARK}${escape(t("sign_in.claude"))}</button>`;

// With a provider's button drawn, the ways to sign in are peers (owner, 2026-12-17): this site's
// button takes the Google button's colours, outline and 40px height, all as wide as the card
// (ui-language.md §6): its Dark style, and its Light one under the light palettes as
// google-button.css selects them. Claude's button keeps its own design and takes only the card's width.
const PEER_STYLE =
  "form+form.peers{margin-top:12px}" +
  "button.peer{display:flex;align-items:center;justify-content:center;gap:10px;position:relative;width:100%;height:40px;background:#131314;color:#e3e3e3;border-color:#8e918f;border-radius:8px;font-size:14px;font-weight:500;box-shadow:none}" +
  ":root[data-theme=\"light-1\"] button.peer,:root[data-theme=\"light-2\"] button.peer{background:#ffffff;color:#1f1f1f;border-color:#747775}" +
  "@media (prefers-color-scheme: light){:root:not([data-theme]) button.peer{background:#ffffff;color:#1f1f1f;border-color:#747775}}" +
  "button.peer::after{content:'';position:absolute;inset:-2px 0}button.peer:active{opacity:.7}" +
  ".peers .google-button{display:flex;width:100%;justify-content:center}.peers .peer+.google-button{margin-top:12px}" +
  ".peers .claude-button{display:flex;width:100%}.peers .peer+.claude-button,.peers .google-button+.claude-button{margin-top:12px}" +
  // Cyris's ring mark before its words, as each provider's logo is before theirs, at the same size.
  ".peer-mark{flex:none;width:20px;height:20px;fill:var(--iris)}.peer-mark .plate{fill:var(--iris-plate);stroke:var(--iris-rim)}";

// The shapes of the site bar's mark (_brand_mark.html.j2), which tests/test_ui_spec.py holds them to.
const PEER_MARK = '<svg class="peer-mark" viewBox="0 0 128 128" aria-hidden="true" focusable="false"><rect class="plate" x="2" y="2" width="124" height="124" rx="28" stroke-width="4"/><g transform="matrix(.72 0 0 .72 17.92 17.92)"><g class="iris"><path d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(120 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><path transform="rotate(240 64 64)" d="M64 10A54 54 0 0 1 114.068 84.229L83.45 84.142A28 28 0 0 0 75.389 38.421Z"/><circle cx="64" cy="64" r="12"/></g></g></svg>';

// The field that makes a POST to /login/confirm a look-up: it answers the link's address, and
// neither spends the link nor opens anything.
const LOOKUP_FIELD = "lookup";

// Moves the link's token from the fragment into the form, then drops the fragment from the
// address bar and the history, so a later visit or a shared screen does not carry it. It then asks
// this site, in a look-up that spends nothing (LOOKUP_FIELD), which address the link signs in to,
// and shows the form, every button in it, only once that address is written above them: a reader
// given someone else's link sees whose it is before pressing (ADR-0116). A link that opens nothing
// is told so, and so is a look-up that fails on the way or at the Worker: no button either way.
// The address goes in as text (`textContent`), never as markup.
const CONFIRM_SCRIPT =
  "const token = location.hash.slice(1);" +
  "history.replaceState(null, '', location.pathname);" +
  "const show = (id) => { document.getElementById(id).hidden = false; };" +
  "if (!token) show('missing');" +
  "else {" +
  "document.getElementById('token').value = token;" +
  `fetch('/login/confirm', { method: 'POST', body: new URLSearchParams({ token, ${LOOKUP_FIELD}: '1' }), referrerPolicy: 'same-origin' })` +
  ".then((answer) => answer.ok ? answer.json() : Promise.reject())" +
  ".then((link) => {" +
  "document.getElementById('address').textContent = link.text;" +
  "show('confirm');" +
  "})" +
  ".catch(() => show('failed'));" +
  "}";


const sha256Base64 = async (text) =>
  btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)))));
let confirmHash;

// The scripts a sign-in page runs are the head script every page carries (ADR-0114) and
// CONFIRM_SCRIPT, each allowed by its hash. A page with a form
// that leads to a provider also lets a form reach that provider's origin, for each provider whose
// button the page draws and no other: a browser holds the redirect after a form's POST to
// form-action too. It loads the Google button's font and G from this site alone (`'self'`), Claude's
// logo is inline, and no page loads anything from either provider's origin.
// `shown`: the clients whose buttons the page draws. `turnstile`: whether it draws the email form with
// the bot check's widget, which loads its script and frames its challenge from Cloudflare's host, and
// nothing else of it. `connect`: whether the page's script asks this site for anything, which the
// confirm page alone does (its look-up, CONFIRM_SCRIPT); no other page may connect anywhere.
async function pagePolicy({ shown = [], turnstile = false, connect = false } = {}) {
  confirmHash ??= sha256Base64(CONFIRM_SCRIPT);
  const google = shown.some((client) => client.name === GOOGLE);
  return [
    "default-src 'none'",
    `script-src '${BUILT.theme_script.hash}' 'sha256-${await confirmHash}'${turnstile ? ` ${TURNSTILE_ORIGIN}` : ""}`,
    ...(turnstile ? [`frame-src ${TURNSTILE_ORIGIN}`] : []),
    "style-src 'unsafe-inline'",
    ...(connect ? ["connect-src 'self'"] : []),
    ...(google ? ["font-src 'self'", "img-src 'self'"] : []),
    ["form-action 'self'", ...shown.map((client) => PROVIDERS[client.name].origin)].join(" "),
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
async function page(title, body, { status = 200, script = "", cookie = [], shown = [], turnstile = null, connect = false } = {}) {
  const drawn = (name) => shown.some((client) => client.name === name);
  const html =
    `<!doctype html><html lang="${LANGUAGE}"><head><meta charset="utf-8">` +
    '<meta name="referrer" content="same-origin">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<meta name="color-scheme" content="light dark">' +
    BUILT.theme_script.html +
    `<title>${escape(title)}</title><style>${drawn(CLAUDE) ? STYLE.replace(GENERIC_BUTTON_RULE, SKIPPING_CLAUDE_RULE) : STYLE}${drawn(GOOGLE) ? GOOGLE_STYLE : ""}${drawn(CLAUDE) ? CLAUDE_STYLE : ""}${shown.length ? PEER_STYLE : ""}${turnstile ? TURNSTILE_STYLE : ""}</style></head>` +
    `<body><main><h1>${escape(title)}</h1>${body}${legalLinks()}</main>${script && `<script>${script}</script>`}</body></html>`;
  const headers = new Headers({
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    "Content-Security-Policy": await pagePolicy({ shown, turnstile: turnstile !== null, connect }),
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

// The bot check's widget, in the form by Cloudflare's implicit rendering: the script finds the div by its
// class and adds the response field to the form around it, so no inline script is needed.
const TURNSTILE_STYLE = ".cf-turnstile{margin-bottom:16px}";
const turnstileWidget = (turnstile) =>
  `<div class="cf-turnstile" data-sitekey="${escape(turnstile.sitekey)}" data-action="${LOGIN_TURNSTILE_ACTION}"></div>` +
  `<script src="${TURNSTILE_SCRIPT_URL}" async defer></script>`;

// The email form. `turnstile`, when the check is on, adds the widget; a page that draws it passes the
// same value to `page`, whose policy then lets the widget load.
const askForm = (next = "/", paired = false, turnstile = null) =>
  `<form method="post" action="/login"${paired ? ' class="peers"' : ""}><label for="email">${escape(t("sign_in.email_label"))}</label>` +
  '<input id="email" name="email" type="email" autocomplete="email" required>' +
  nextField(next) +
  (turnstile ? turnstileWidget(turnstile) : "") +
  `<button type="submit"${paired ? ' class="peer"' : ""}>${paired ? PEER_MARK : ""}${escape(t("sign_in.send"))}</button></form>`;

const askAgain = () => `<p><a href="/login">${escape(t("sign_in.ask_again"))}</a></p>`;

// The Google button under /login's form, with the page to return to.
const googleForm = (next = "/") =>
  `<form method="post" action="${GOOGLE_PATH}" class="peers">` +
  nextField(next) +
  `<button type="submit" class="google-button">${escape(t("sign_in.google"))}</button></form>`;

// The Claude button under it, the same way (`claudeButton`).
const claudeForm = (next = "/") => `<form method="post" action="${CLAUDE_PATH}" class="peers">${nextField(next)}${claudeButton()}</form>`;

// Whether the Claude button or link field is drawn for this request: whether the flag `claude-login`
// is true for its context, which is `preview`, whether the browser holds the cookie that
// /login?claude=preview sets (or `previewing`, this very request opening it), and `tenantId` when
// the request is signed in. The dashboard's rules decide who that is. This hides a button and is no
// access control: the routes answer all the same, and Claude itself refuses a reader who is not one
// of the app's testers (ADR-0105, ADR-0109). Asked only where a button could be drawn, and a sign-in
// page passes no tenant, as it has no session: a rule on tenant ids reaches signed-in pages alone.
export async function claudeShown(claude, request, { tenant = null, previewing = false } = {}) {
  if (!claude?.flag) return false;
  const context = { preview: previewing || cookieOf(request, CLAUDE_PREVIEW_COOKIE) === "1" };
  if (tenant) context.tenantId = tenant;
  return claude.flag(context);
}

// The cookie `/login?claude=preview` sets: only to say this browser may be drawn the button.
const PREVIEW_COOKIE_ATTRIBUTES = "Path=/; Secure; HttpOnly; SameSite=Lax";
const previewCookie = () => `${CLAUDE_PREVIEW_COOKIE}=1; Max-Age=${CLAUDE_PREVIEW_TTL_MS / 1000}; ${PREVIEW_COOKIE_ATTRIBUTES}`;

// The landing page's waitlist form, on `host`, the landing page's host (router.js
// HOSTED_LANDING_HOST), or null while the Worker names none. `waitlist` is the id website/index.html
// gives the form's section, which tests/test_hosted_config.py holds.
export const waitlistUrl = (host) => (host ? `https://${host}/#waitlist` : null);

// The waitlist's link, where the Worker names the landing page (`waitlist`), else nothing.
const waitlistLink = (waitlist) => (waitlist ? ` <a href="${escape(waitlist)}">${escape(t("sign_in.waitlist"))}</a>` : "");

// /login's page: the form that asks for a link, and a button for each provider the Worker has a
// client for and `shown` names, in the order Google, Claude. With `full`, sign-up is open and has
// reached its cap: the page says a new address cannot sign up now, and links the waitlist, and a
// reader who has one still asks for a link with the same form (ADR-0111).
const loginPage = (next, shown, { full = false, waitlist = null, ...options } = {}) =>
  page(
    t("sign_in.title"),
    `<p>${escape(t("sign_in.intro"))}</p>` +
      (full ? `<p class="note">${escape(t("sign_in.full_notice"))}${waitlistLink(waitlist)}</p>` : "") +
      askForm(next, shown.length > 0, options.turnstile) +
      `${shown.some((client) => client.name === GOOGLE) ? googleForm(next) : ""}` +
      `${shown.some((client) => client.name === CLAUDE) ? claudeForm(next) : ""}`,
    { ...options, shown },
  );

const failedPage = (cookie) =>
  page(t("sign_in.confirm_title"), `<p>${escape(t("sign_in.failed"))}</p>${askAgain()}`, { status: 400, cookie });

// A self sign-up's link opened after sign-up filled or closed: spent, and no tenant made (ADR-0111).
const fullPage = (waitlist, cookie) =>
  page(t("sign_in.full_title"), `<p>${escape(t("sign_in.full_link"))}${waitlistLink(waitlist)}</p>`, { status: 409, cookie });

// What a reader is told at a provider's own words: each is a key of the catalog, written out so the
// catalog's tests read it.
const WORDS = {
  [GOOGLE]: {
    linkTitle: () => t("sign_in.google_link_title"),
    link: (address) => t("sign_in.google_link", { address }),
    confirm: () => t("sign_in.google_link_confirm"),
    decline: () => t("sign_in.google_link_decline"),
    replaced: () => t("sign_in.google_link_replaced"),
    declinedTitle: () => t("sign_in.google_declined_title"),
    declined: () => t("sign_in.google_declined"),
    boundElsewhere: () => t("sign_in.google_bound_elsewhere"),
    unboundTitle: () => t("sign_in.google_unbound_title"),
    unbound: () => t("sign_in.google_unbound"),
  },
  [CLAUDE]: {
    linkTitle: () => t("sign_in.claude_link_title"),
    link: (address) => t("sign_in.claude_link", { address }),
    confirm: () => t("sign_in.claude_link_confirm"),
    decline: () => t("sign_in.claude_link_decline"),
    replaced: () => t("sign_in.claude_link_replaced"),
    declinedTitle: () => t("sign_in.claude_declined_title"),
    declined: () => t("sign_in.claude_declined"),
    boundElsewhere: () => t("sign_in.claude_bound_elsewhere"),
    unboundTitle: () => t("sign_in.claude_unbound_title"),
    unbound: () => t("sign_in.claude_unbound"),
    waits: () => t("sign_in.claude_waits"),
    incomplete: () => t("sign_in.claude_incomplete"),
  },
};

// The confirm step: the address the link was mailed to, which the account will be bound to, so a
// reader who opened someone else's link, forwarded or sent to trick them, sees it is not theirs
// before their account is tied to it for good (ADR-0103). Its form names `binding`, the id of the
// sealed binding it was drawn for: a browser holds one confirm cookie, so a page drawn before another
// link's confirm replaced it must not link the account to that other link's address.
const linkConfirmPage = (client, email, binding, cookies) => {
  const words = WORDS[client.name];
  return page(
    words.linkTitle(),
    `<p>${escape(words.link(email))}</p>` +
      `<form method="post" action="/login/${client.name}/link"><input type="hidden" name="binding" value="${escape(binding)}">` +
      `<button type="submit" name="decision" value="link">${escape(words.confirm())}</button> ` +
      `<button type="submit" name="decision" value="decline" class="secondary">${escape(words.decline())}</button></form>`,
    { cookie: cookies },
  );
};

// A confirm page whose binding a later one in the same browser replaced: nothing is linked, and the
// later page's binding is left as it is.
const replacedLinkPage = (client) =>
  page(WORDS[client.name].linkTitle(), `<p>${escape(WORDS[client.name].replaced())}</p>${askAgain()}`, { status: 409 });

// An account already bound to another address: the link is unspent, and its own Sign in works.
const boundElsewherePage = (client, cookie) =>
  page(t("sign_in.confirm_title"), `<p>${escape(WORDS[client.name].boundElsewhere())}</p>${askAgain()}`, { status: 409, cookie });

// A Claude account the link would bind to an address whose digest has a deletion waiting out its
// grace period: nothing is bound or spent (ADR-0105).
const waitsPage = (client, cookie) =>
  page(t("sign_in.confirm_title"), `<p>${escape(WORDS[client.name].waits())}</p>${askAgain()}`, { status: 409, cookie });

// Where a Claude callback that stops before the code is exchanged sends the reader, so the unspent
// code is not left in the address bar (the docs' Step 2): a fixed page, told what stopped by a fixed
// `reason`, and the flow's cookie cleared.
const CLAUDE_STOPPED_PATH = "/login/claude/stopped";
const stoppedAt = (reason) => `${CLAUDE_STOPPED_PATH}${reason === "incomplete" ? "?reason=incomplete" : ""}`;

// The confirm page's look-up (LOOKUP_FIELD): the line that names the address the link `token` signs in
// to, while it would still open a session, read by `signInLink`, which spends and writes nothing. Only
// a request that holds the link is told the address; any other, spent, past its time or no link at
// all, gets one answer that names nothing. A request from another site never reaches it (crossSite).
async function lookUp(deps, token) {
  const link = isToken(token) ? await deps.signInLink(await tokenHash(token)) : null;
  const headers = { "Content-Type": "application/json", "Cache-Control": "no-store", ...PRIVATE_HEADERS };
  if (!link) return new Response(JSON.stringify({ error: "no sign-in link that would open" }), { status: 400, headers });
  return new Response(JSON.stringify({ text: t("sign_in.confirm_address", { address: link.email }) }), { headers });
}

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

// Answers a request on one of LOGIN_PATHS, or null, the fixed 404, for a provider's path while the
// Worker has no client for it. `deps`: `signIn(email)` (createSignIn's), `waitUntil`,
// `redeem(codeHash, sessionHash, {identity})` (the registry's `redeemSignIn`),
// `identitySignIn(identity, sessionHash)` and `signInLink(codeHash, {identity})` (the registry's,
// which the confirm page's look-up also reads),
// `endSession(sessionHash)`, `linkIdentity(sessionHash, identity)` (the registry's), `tellLinked`
// (`createLinkedMail`'s), `authorize`,
// whether the Worker has OAuth, so a sign-in may return to the consent page, `google`,
// `googleClient`'s, or null, `claude`, `claudeClient`'s, or null, and `turnstile`, `loginTurnstile`'s,
// or null: set, every page that draws the email form carries the bot check's widget, and POST /login
// issues nothing for a request whose token Siteverify does not pass. `signUp()`, optional, the
// registry's `signUp` (`{open, full}`, ADR-0111), and `waitlist`, the landing page's waitlist URL or
// null, word /login while sign-up is full and the page of a self sign-up's link opened too late.
export async function handleLogin(request, deps, { now = new Date() } = {}) {
  const url = new URL(request.url);
  const path = url.pathname;
  // Each client is named for its provider here, whatever built it.
  const google = deps.google ? { ...deps.google, name: GOOGLE } : null;
  const claude = deps.claude ? { ...deps.claude, name: CLAUDE } : null;
  const turnstile = deps.turnstile ?? null;
  const provided = PROVIDER_PATHS.get(path);
  const client = provided ? (provided[0] === GOOGLE ? google : claude) : null;
  if (provided && !client) return null;
  const pages = { authorize: deps.authorize === true };
  const next = returnTo(url.searchParams.get("next"), url.origin, pages);
  const method = request.method === "HEAD" ? "GET" : request.method;
  // The preview address, opened once, sets the cookie that marks this browser as previewing, and the
  // flag is judged for this very response as if it held it.
  const previewing = path === "/login" && method === "GET" && claude !== null && url.searchParams.get("claude") === "preview";
  // The clients whose buttons a page draws, asked for only by a page that draws them: the flag is
  // evaluated at most once, and by no request that draws no button (ADR-0109).
  let drawn = null;
  const shownNow = () => (drawn ??= claudeShown(claude, request, { previewing }).then((on) => [google, on ? claude : null].filter(Boolean)));
  if (method !== "GET" && method !== "POST") return page(t("sign_in.title"), askForm("/", false, turnstile), { status: 405, turnstile });
  if (method === "POST" && crossSite(request)) return refused();

  if (provided) {
    const [, role] = provided;
    if (role === "stopped") return method === "GET" ? stoppedPage(url) : loginPage(next, await shownNow(), { status: 405, turnstile });
    // Not HEAD either at the callback: it spends the provider's one-time code, which only a
    // navigation may do.
    if (role === "callback" ? request.method !== "GET" : method !== "POST") return loginPage(next, await shownNow(), { status: 405, turnstile });
    if (role === "start") return startProvider(client, returnTo((await formOf(request)).get("next"), url.origin, pages));
    if (role === "callback") return providerCallback(request, url, deps, client, shownNow, pages, now);
    return providerLink(request, url, deps, client, pages, now);
  }

  if (path === "/login") {
    if (method === "GET") {
      // Whether to say sign-up is full: a registry that cannot say is taken as not full, so the
      // form is always drawn, with the words that are true when sign-up is closed (ADR-0111).
      let full = false;
      try {
        full = Boolean(deps.signUp && (await deps.signUp())?.full);
      } catch (error) {
        console.error("sign-up state not read; /login drawn as not full:", String(error?.message ?? error));
      }
      return loginPage(next, await shownNow(), { turnstile, full, waitlist: deps.waitlist ?? null, ...(previewing ? { cookie: previewCookie() } : {}) });
    }
    // The registry is asked, and the mail sent, after the answer: the answer and its timing are
    // the same for an address on the list, one off it, and one that may sign up now or not.
    const form = await formOf(request);
    // With the check on, a request that does not pass it is answered before anything is asked of the
    // registry or the mail, so it issues no link, writes no row and sends no mail.
    if (turnstile && !(await checked(turnstile, form, request))) {
      return page(t("sign_in.title"), `<p>${escape(t("sign_in.check_failed"))}</p>${askAgain()}`, { status: 403 });
    }
    const email = normalEmail(form.get("email"));
    if (isEmail(email)) {
      const back = returnTo(form.get("next"), url.origin, pages);
      deps.waitUntil(deps.signIn(email, { next: back }).catch((error) => console.error("sign-in failed:", String(error?.message ?? error))));
    }
    return page(t("sign_in.title"), `<p>${escape(t("sign_in.sent", { minutes: MINUTES }))}</p>${askAgain()}`);
  }

  if (path === "/login/confirm") {
    if (method === "GET") {
      const shown = await shownNow();
      // With a provider, the form's further buttons send the same token there instead of spending it.
      const withGoogle = google
        ? ` <button type="submit" name="provider" value="${GOOGLE}" class="google-button">${escape(t("sign_in.google"))}</button>`
        : "";
      const withClaude = shown.some((each) => each.name === CLAUDE) ? ` ${claudeButton(`name="provider" value="${CLAUDE}" `)}` : "";
      const notes =
        (google ? `<p class="note">${escape(t("sign_in.google_bind"))}</p>` : "") +
        (withClaude ? `<p class="note">${escape(t("sign_in.claude_bind"))}</p>` : "");
      // Drawn hidden, every button with it: the script writes the link's address above the buttons
      // and only then shows them, or shows `failed` for a link that opens nothing (ADR-0116).
      const body =
        `<form id="confirm" method="post" action="/login/confirm"${shown.length ? ' class="peers"' : ""} hidden><p id="address"></p>` +
        `<p>${escape(t("sign_in.confirm_yours"))}</p><input id="token" name="token" type="hidden">` +
        nextField(next) +
        `<button type="submit"${shown.length ? ' class="peer"' : ""}>${shown.length ? PEER_MARK : ""}${escape(shown.length ? t("sign_in.confirm_peer") : t("sign_in.confirm"))}</button>` +
        withGoogle +
        withClaude +
        notes +
        `<p>${escape(t("sign_in.agree"))}</p></form>` +
        `<div id="missing" hidden><p>${escape(t("sign_in.confirm_missing"))}</p>${askAgain()}</div>` +
        `<div id="failed" hidden><p>${escape(t("sign_in.failed"))}</p>${askAgain()}</div>`;
      return page(t("sign_in.confirm_title"), body, { script: CONFIRM_SCRIPT, shown, connect: true });
    }
    const form = await formOf(request);
    const token = form.get("token");
    if (form.has(LOOKUP_FIELD)) return lookUp(deps, token);
    const back = returnTo(form.get("next"), url.origin, pages);
    // A link that would open nothing fails here, before the reader is sent through a provider for it.
    // Whether the button was drawn is no part of it: the choice is the form's field.
    const chosen = [google, claude].find((each) => each && form.get("provider") === each.name);
    if (chosen) {
      return isToken(token) && (await deps.signInLink(await tokenHash(token))) ? startProvider(chosen, back, token) : failedPage();
    }
    const session = newToken();
    const redeemed = isToken(token) ? await deps.redeem(await tokenHash(token), await tokenHash(session)) : null;
    if (redeemed?.full) return fullPage(deps.waitlist);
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

// The page `stoppedAt` sends a reader to: the sign-in did not finish, for a reason a reader can act
// on, which is the same either way: the mailed link still signs them in.
function stoppedPage(url) {
  const words = url.searchParams.get("reason") === "incomplete" ? WORDS[CLAUDE].incomplete() : t("sign_in.failed");
  return page(t("sign_in.confirm_title"), `<p>${escape(words)}</p>${askAgain()}`, { status: 400 });
}

// Where the provider sends the reader back. Refused unless its `state` is the flow cookie's; a reader
// who declined at Google is shown the sign-in page again. From a link's page, an account bound to the
// link's address already is signed in by the link (`redeem`), one bound to another address is told
// so, and any other is asked, on a page that names the address, whether to link it (`providerLink`):
// nothing is spent or bound until the reader answers. From /login, the account is signed in by the
// address a link bound it to (`identitySignIn`), which an account no link bound is told how to do
// once. The flow's cookie is cleared whatever the answer.
//
// Claude's callback is also checked for its `iss`, which must be the one issuer, and an `error` is not
// taken for a decline, since Claude also answers `access_denied` to a reader who cannot approve
// (the docs' Step 2). Each stop before the code is exchanged is a redirect to a fixed page, so the
// code is not left in the address bar.
async function providerCallback(request, url, deps, client, shownNow, pages, now) {
  const claude = client.name === CLAUDE;
  const cleared = clearedFlowCookie(client);
  const flow = providerFlow(client, request);
  const state = url.searchParams.get("state") ?? "";
  if (!flow || !sameText(state, flow.state)) return claude ? redirect(stoppedAt("failed"), cleared) : failedPage(cleared);
  if (flow.session) return settingsLink(request, url, deps, client, flow, now);
  if (claude && url.searchParams.get("iss") !== CLAUDE_ISSUER) return redirect(stoppedAt("failed"), cleared);
  if (url.searchParams.has("error")) {
    return claude
      ? redirect(stoppedAt("incomplete"), cleared)
      : loginPage(returnTo(flow.next, url.origin, pages), await shownNow(), { cookie: cleared, turnstile: deps.turnstile ?? null });
  }
  const subject = await subjectOf(client, url.searchParams.get("code") ?? "", flow, now);
  if (!subject) return failedPage(cleared);
  const identity = { provider: client.name, subject };
  const session = newToken();
  const sessionHash = await tokenHash(session);
  if (flow.token) {
    const codeHash = await tokenHash(flow.token);
    const link = await deps.signInLink(codeHash, { identity });
    if (link?.identity === "other") return boundElsewherePage(client, cleared);
    if (link?.identity === "waits") return waitsPage(client, cleared);
    if (link?.identity === "none") {
      const pending = { id: newToken(), token: flow.token, subject, next: flow.next, expires: now.getTime() + GOOGLE_FLOW_TTL_MS };
      return linkConfirmPage(client, link.email, pending.id, [cleared, await pendingLinkCookie(client, pending)]);
    }
    const redeemed = link && (await deps.redeem(codeHash, sessionHash, { identity }));
    if (redeemed?.full) return fullPage(deps.waitlist, cleared);
    if (!redeemed) return failedPage(cleared);
    tellIfLinked(deps, client, redeemed, now);
  } else if (!(await deps.identitySignIn(identity, sessionHash))) {
    const words = WORDS[client.name];
    const body = `<p>${escape(words.unbound())}</p>${askForm(returnTo(flow.next, url.origin, pages), false, deps.turnstile ?? null)}`;
    return page(words.unboundTitle(), body, { status: 403, cookie: cleared, turnstile: deps.turnstile ?? null });
  }
  return redirect(returnTo(flow.next, url.origin, pages), sessionCookie(session), cleared);
}

// The provider's return to a flow the settings page started: the account is bound to the address of
// the session the request's cookie carries, which must be the session that started the flow and
// still live, and the reader goes back to the settings page, whose Account category says how it
// ended. No confirm step: the session proves the address, as a mailed link does, and the reader chose
// to link from their own settings page. An account bound to another address binds nothing, and a
// Claude account binds nothing while its tenant's deletion is pending. A Google reader who declined
// goes back with nothing said; a Claude callback with an `error` or a wrong `iss` says nothing was
// linked. No session cookie is set or changed.
async function settingsLink(request, url, deps, client, flow, now) {
  const notices = settingsNotices(client);
  const back = (location) => redirect(location, clearedFlowCookie(client));
  if (client.name === CLAUDE && url.searchParams.get("iss") !== CLAUDE_ISSUER) return back(notices.failed);
  if (url.searchParams.has("error")) return back(client.name === CLAUDE ? notices.failed : SETTINGS_ACCOUNT);
  const token = sessionToken(request);
  if (!token || !sameText(await sessionBinding(client, await formToken(token)), flow.session)) return back(notices.failed);
  const subject = await subjectOf(client, url.searchParams.get("code") ?? "", flow, now);
  if (!subject) return back(notices.failed);
  const linked = await deps.linkIdentity(await tokenHash(token), { provider: client.name, subject });
  if (linked?.refused === "deletion_pending") return back(notices.pending);
  if (linked?.refused) return back(notices.elsewhere);
  tellIfLinked(deps, client, linked, now);
  return back(linked ? notices.linked : notices.failed);
}

// The reader's answer on the confirm page. A decline spends and binds nothing, whatever the cookie
// holds, and clears the cookie of the binding its page was drawn for, so this browser cannot link
// that binding later. To link, the confirm cookie must be this Worker's seal and still in time, and
// the binding the form names must be the cookie's, else nothing is linked and a later page's cookie
// is kept; the link is asked again, so one spent since, or an account bound elsewhere since, is
// refused, and a confirm posted a second time finds its link spent. The confirm cookie is cleared
// whatever else the answer is.
async function providerLink(request, url, deps, client, pages, now) {
  const words = WORDS[client.name];
  const cleared = clearedLinkCookie(client);
  const form = await formOf(request);
  const pending = await pendingLink(client, request, now);
  const drawnFor = pending && sameText(form.get("binding") ?? "", pending.id);
  if (form.get("decision") !== "link") {
    // A decline on a page a later one replaced leaves that later page's binding to it.
    const cookie = pending && !drawnFor ? [] : cleared;
    return page(words.declinedTitle(), `<p>${escape(words.declined())}</p>${askAgain()}`, { cookie });
  }
  if (!pending) return failedPage(cleared);
  if (!drawnFor) return replacedLinkPage(client);
  const identity = { provider: client.name, subject: pending.subject };
  const codeHash = await tokenHash(pending.token);
  const link = await deps.signInLink(codeHash, { identity });
  if (link?.identity === "other") return boundElsewherePage(client, cleared);
  if (link?.identity === "waits") return waitsPage(client, cleared);
  const session = newToken();
  const redeemed = link && (await deps.redeem(codeHash, await tokenHash(session), { identity }));
  if (redeemed?.full) return fullPage(deps.waitlist, cleared);
  if (!redeemed) return failedPage(cleared);
  tellIfLinked(deps, client, redeemed, now);
  return redirect(returnTo(pending.next, url.origin, pages), sessionCookie(session), cleared);
}
