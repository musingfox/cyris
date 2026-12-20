// A hosted reader's sign-in: the single-use link a mail carries, the session cookie it turns into,
// and the rules both keep. Why a mailed link and not Cloudflare Access, and why the cookie is
// shaped as it is: docs/decisions/0033-hosted-readers-sign-in-with-a-mailed-link.md.
// No workerd-only imports: vitest runs this under Node.
//
// No token is stored: the registry (tenant_registry.js) keeps each one's SHA-256 and nothing
// else, so its rows open no session. No token is logged either, and no URL carries one: the
// link's token rides in the fragment, which a browser never sends.

import { crossSite } from "./cross_site.js";

export { crossSite };

// `__Host-`: the browser takes it only with Secure, Path=/ and no Domain, so it is this host's
// alone and no other host under workers.dev can set or read it.
export const SESSION_COOKIE = "__Host-reader_session";

// How long a sign-in link opens a session, and the least time between two links a reader's asks
// get for one address, so a stranger cannot fill a listed inbox by asking again and again.
// grade A: a link only has to outlive the walk from the inbox to the press, and the gap keeps a
// stranger from filling an inbox (ADR-0033).
export const SIGN_IN_TTL_MS = 15 * 60 * 1000;
export const SIGN_IN_GAP_MS = 60 * 1000;
// How long the link in the operator's invitation mail opens a session. An invitation is read when
// its reader next looks at that inbox, not within a quarter hour, and a reader can ask for a
// fresh link at /login with the address at any time. The link stays single-use.
// grade A: a reader opens an invitation within a few days, or asks again (ADR-0079).
export const INVITE_TTL_MS = 3 * 24 * 60 * 60 * 1000;
// The most sign-in links readers may ask for at /login: one address in any hour, and one tenant
// in any 24 hours. Past one, no link is issued and the answer to /login is the one it always is.
// The operator's invitation counts against neither and is held by neither, so the operator can
// always invite, or re-invite a reader a stranger has held. No budget is shared between tenants:
// a flood of any number of tenants holds only those, and every other tenant's reader is still
// mailed (ADR-0060). A session lasts 14 days, so a reader needs one link a fortnight: three an
// hour covers a second device and a mistyped confirm, and ten a day covers a day of both. A
// stranger asking in a reader's name holds that reader until an hour after the asking stops, or,
// past ten in a day, until those asks are a day old. The cost of a flood is at most ten mails a
// day per tenant: for every tenant of a 100-tenant beta held for a month, 30,000 mails, about
// ten dollars past Workers Paid's included 3,000. That bound is per tenant. An ask for an address
// on no list while sign-up is open (ADR-0111) has no tenant: it is held per address alone, three
// an hour and ten a day for that address, so nothing here bounds how many new addresses one
// stranger asks for. What bounds those is the form's Turnstile check (`loginTurnstile`,
// hosted_login.js), which runs before any link is issued, self sign-ups' included, once the
// operator sets its two values; the operator turns it on before opening sign-up. Without it each
// new address asked for is mailed, up to the Email Service's own quota.
// grade A: no one asking at /login can spend more than a tenant's share of the operator's Email
// Service quota, or hold another tenant's reader out at all (ADR-0060).
export const SIGN_IN_ADDRESS_CAP = 3;
export const SIGN_IN_TENANT_DAILY_CAP = 10;
export const SIGN_IN_HOUR_MS = 60 * 60 * 1000;
export const SIGN_IN_DAY_MS = 24 * 60 * 60 * 1000;
// How long a session lasts from the sign-in that made it.
// grade A: not extended by use, so a lost device's session ends within two weeks without a revoke
// (ADR-0033).
export const SESSION_TTL_MS = 14 * 24 * 60 * 60 * 1000;
// How long a reader has at Google, or at Claude, to choose an account, and to answer the confirm step
// after: the life of each of a provider's two sign-in cookies (hosted_login.js), which the privacy
// policy states (hosted_legal.js).
// grade A: choosing an account takes a minute, and a link's token in the cookie should not outlive
// the detour by much (ADR-0103, ADR-0105).
export const GOOGLE_FLOW_TTL_MS = 10 * 60 * 1000;
// The cookie that remembers a browser once opened /login?claude=preview, and how long it does: it is
// the `preview` of the context the flag `claude-login` is judged with, so a dashboard rule can draw the
// Claude button to such a browser alone (hosted_login.js `claudeShown`, ADR-0105, ADR-0109).
// `__Host-`, as the session's is.
// grade A: a tester opens the preview address once a month at most, and a longer memory outlives the
// testing it is for (ADR-0105).
export const CLAUDE_PREVIEW_COOKIE = "__Host-claude_preview";
export const CLAUDE_PREVIEW_TTL_MS = 30 * 24 * 60 * 60 * 1000;
// How long a page's vote token lasts from the page view that made it, within its session's own
// lifetime (ADR-0039). The token sits in the page, where a script injected into it could read it
// and send it away; this bounds how long a stolen token votes from somewhere else. Twelve hours
// covers an issue read the day it arrives, since the default schedule runs twice a day, and a
// reload makes a fresh one.
// grade A: bounds how long a token sent out of its page votes from elsewhere, and covers an issue
// read the day it arrives (ADR-0039).
export const VOTE_TOKEN_TTL_MS = 12 * 60 * 60 * 1000;

// What a reader's account link does, and the only thing it does: a link mailed to confirm a
// deletion cannot download an export, and one mailed for an export cannot confirm a deletion
// (hosted_account.js, ADR-0061). It is a sign-in link's sibling: the same token, its SHA-256 kept
// and nothing else, SIGN_IN_TTL_MS to live, spent once, and asked for within SIGN_IN_GAP_MS and
// SIGN_IN_TENANT_DAILY_CAP, but it opens no session.
// grade A: each purpose is a branch the code compares (ADR-0061).
export const ACCOUNT_DELETE = "delete";
export const ACCOUNT_EXPORT = "export";
export const ACCOUNT_PURPOSES = [ACCOUNT_DELETE, ACCOUNT_EXPORT];

// 32 random bytes, base64url without padding: 43 characters.
const TOKEN = /^[A-Za-z0-9_-]{43}$/;

export function newToken() {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

export const isToken = (value) => typeof value === "string" && TOKEN.test(value);

// What the registry keys a link or a session by: the token's SHA-256, as hex.
export async function tokenHash(token) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

// Whether two texts are equal, comparing every character of the longer, so a MAC's or a token's
// check takes the same time wherever it first differs.
export function sameText(a, b) {
  let diff = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return diff === 0;
}

// The settings page's form token, which the Worker puts in the page as `FORM_TOKEN_META` and every
// settings write sends back as `FORM_TOKEN_HEADER` (hosted_shared_settings.js, ADR-0060). It is the
// SHA-256 of the session's own token under a label of its own, so it is bound to the session the
// page was served to: once another session's cookie replaces it in the browser, as when one reader
// signs out and another signs in, a write from the old page carries a token the new session's is
// not, and is refused, rather than saved to the new session's tenant. The registry keeps only the
// session token's plain SHA-256, from which this cannot be made.
export const FORM_TOKEN_META = "cyris-form-token";
export const FORM_TOKEN_HEADER = "X-Cyris-Form-Token";
export const formToken = (sessionToken) => tokenHash(`settings form\u0000${sessionToken}`);

// The session token the request's cookie carries, or null for none or one of the wrong shape.
export function sessionToken(request) {
  for (const part of (request.headers.get("Cookie") ?? "").split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name === SESSION_COOKIE) return isToken(value.join("=")) ? value.join("=") : null;
  }
  return null;
}

// Lax, not Strict: a reader opens the digest from a link in a mail, and a tenant page is served
// sandboxed (`SITE_POLICY`, hosted_pages.js), so each click from one page to the next leaves an opaque
// origin. A Strict cookie is sent on neither, and the reader would be asked to sign in again.
const ATTRIBUTES = "Path=/; Secure; HttpOnly; SameSite=Lax";

export const sessionCookie = (token) => `${SESSION_COOKIE}=${token}; Max-Age=${SESSION_TTL_MS / 1000}; ${ATTRIBUTES}`;

export const clearedSessionCookie = () => `${SESSION_COOKIE}=; Max-Age=0; ${ATTRIBUTES}`;

// An address as the registry keys it: trimmed and lower-cased, so one mailbox is one row.
export const normalEmail = (raw) => (typeof raw === "string" ? raw.trim().toLowerCase() : "");

// The shape of an address, and RFC 5321's 254 characters: enough to refuse a typo, not a check
// that the mailbox exists. No control or format character either (Unicode's Cc and Cf, U+202E and
// U+200B among them): the link's page writes the address out (ADR-0116), and one that draws nothing
// or turns the text after it around could make an address read there as another.
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const INVISIBLE = /[\p{Cc}\p{Cf}]/u;
export const isEmail = (email) => email.length <= 254 && EMAIL.test(email) && !INVISIBLE.test(email);

// Whether a browser sent this request from this origin's own page: an `Origin` that is this one,
// and nothing that says another site sent it. Stricter than `!crossSite`, which lets a request
// with no `Origin` through for curl: a tenant's settings change only from its settings page, so
// no `Origin`, and the sandboxed pages' `null`, are refused too (ADR-0040).
export function sameOrigin(request) {
  return request.headers.get("Origin") === new URL(request.url).origin && !crossSite(request);
}
