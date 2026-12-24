// OAuth for the reader host's MCP endpoint, for an AI tool that cannot send the tenant's MCP token
// in a header (ChatGPT's connector takes only OAuth or none). It adds to the bearer and replaces
// nothing: a grant opens what a token that manages sources opens, get_digest, search_articles,
// list_sources, add_sources and remove_sources, and get_forwarding_setup while its flag is on for the
// tenant (ADR-0124), and it never issues, reads or rotates the tenant's MCP token. Why: docs/decisions/0084-a-hosted-readers-ai-tool-can-connect-over-oauth.md; how long a
// grant lives and what ends it: docs/decisions/0088-a-hosted-readers-ai-tool-stays-connected-until-it-idles-or-every-device-is-signed-out.md;
// why a client may also register itself: docs/decisions/0085-a-hosted-readers-ai-tool-can-register-itself-for-oauth.md.
// No workerd-only imports of its own: vitest runs this under Node, the library's through the stub.
//
// On the reader host, only while the Worker has the OAUTH_KV binding:
//   GET  /.well-known/oauth-protected-resource/mcp   RFC 9728 metadata of /mcp (the library's), and the
//        /.well-known/oauth-protected-resource       same document at the root, where ChatGPT's docs look
//   GET  /.well-known/oauth-authorization-server      RFC 8414 metadata (the library's)
//   POST /oauth/register                               RFC 7591 dynamic client registration (the library's)
//   POST /oauth/token                                  code exchange with PKCE, refresh, revocation (the library's),
//                                                      each held to its tenant's connection stamp as /mcp is
//   GET  /authorize?<request>                          the consent page, to a live session of an active tenant
//   POST /authorize  {handle, decision}                the reader's answer
// /oauth/token, /oauth/register and /authorize are limited per client address by OAUTH_LIMIT
// (wrangler.hosted.toml).
//
// The library (@cloudflare/workers-oauth-provider) owns discovery, PKCE, codes and tokens, and keeps
// them in OAUTH_KV. Cyris owns who: the tenant and its connection stamp come from the registry, never
// from anything the client sends, and every request with a grant asks the registry again.

import { AuthorizationError, CimdFetchError, OAuthAuthorizationServer, OAuthError, OAuthResourceServer } from "@cloudflare/workers-oauth-provider";
import { READER_HOST } from "./hosted_hosts.js";
import { AUTHORIZE_PATH, STYLE } from "./hosted_login.js";
import { HELP_PATH, PRIVACY_PATH, TERMS_PATH } from "./hosted_legal.js";
import { MCP_PATH } from "./hosted_mcp.js";
import { PRIVATE_HEADERS } from "./hosted_pages.js";
import { clearedSessionCookie, crossSite, newToken, sameText } from "./hosted_session.js";
import { CATALOGS, translator } from "./hosted_settings.js";
import { acceptedCatalogTag } from "./hosted_settings_rules.js";
import { tenantRegistry } from "./tenant_registry.js";
import { ACTIVE } from "./tenant_status.js";

// The KV namespace the library keeps clients, codes, grants and tokens in, by the name it reads.
// Unbound, the Worker serves no OAuth route and /mcp answers as it did before OAuth.
export const OAUTH_KV = "OAUTH_KV";

// The one scope a grant carries: the tools a token that manages sources has, get_digest,
// list_sources, add_sources and remove_sources.
// grade A: the scope is a branch the code compares (ADR-0084).
export const MCP_SCOPE = "mcp";

// The Workers Rate Limiting binding that caps /oauth/token, /oauth/register and /authorize per
// client address (wrangler.hosted.toml `[[ratelimits]]`, which holds the cap): each answers anyone,
// a token request can make the Worker fetch a URL its client names, and a registration writes a
// client to KV.
export const OAUTH_LIMIT = "OAUTH_LIMIT";

export const TOKEN_PATH = "/oauth/token";
export const REGISTER_PATH = "/oauth/register";
const SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server";
const RESOURCE_METADATA_ROOT = "/.well-known/oauth-protected-resource";
const RESOURCE_METADATA_PATH = `${RESOURCE_METADATA_ROOT}${MCP_PATH}`;
export const OAUTH_SERVER_PATHS = new Set([SERVER_METADATA_PATH, TOKEN_PATH, REGISTER_PATH]);
export const OAUTH_RESOURCE_PATHS = new Set([RESOURCE_METADATA_PATH, RESOURCE_METADATA_ROOT]);
export const OAUTH_LIMITED_PATHS = new Set([TOKEN_PATH, REGISTER_PATH, AUTHORIZE_PATH]);

// The key a request to one of OAUTH_LIMITED_PATHS is counted under: its path and the address
// Cloudflare saw it from. No session or token is known before either is read, and a client's id is
// whatever the caller sends.
export const limitKey = (request) => `${new URL(request.url).pathname} ${request.headers.get("CF-Connecting-IP") ?? ""}`;

// How long a grant lasts with no refresh: from its approval, and again from each refresh.
// grade A: the owner's bound on an idle AI tool (ADR-0088).
const GRANT_IDLE_DAYS = 90;
const GRANT_IDLE_SECONDS = GRANT_IDLE_DAYS * 24 * 60 * 60;
// How long a registered client's record lasts. The library renews it only on a token request past
// half of that, so a term under twice a grant's could take the client from under a live grant.
// grade A: the least that never ends a grant early (ADR-0088).
const REGISTRATION_SECONDS = 2 * GRANT_IDLE_SECONDS;

// The cookie that holds an authorization request while its reader signs in: the request's query,
// on this host alone, for long enough to ask for a sign-in link and open it. The mailed link names
// only /authorize, never the query, so it carries no path or query a stranger chose.
// grade A: a sign-in link lives SIGN_IN_TTL_MS, and the asking comes before it (ADR-0084).
const RESUME_COOKIE = "__Host-cyris_authorize";
export const RESUME_TTL_MS = 30 * 60 * 1000;
// The longest value the cookie holds: the query as encodeURIComponent writes it, which turns each of
// the query's own escapes into three characters. A client's request, its CIMD URL, callback, state,
// PKCE challenge and resource, is a few hundred characters; a cookie holds about four thousand.
// grade A: far over any client's request, under a browser's cookie limit (ADR-0084).
export const RESUME_MAX_CHARS = 2048;
const RESUME_ATTRIBUTES = "Path=/; Secure; HttpOnly; SameSite=Lax";

const servers = new Map();

// The authorization server and the metadata of /mcp, for this Worker's reader host, or null when
// the Worker has no OAUTH_KV or no reader host. Built once per host and isolate. CIMD is on, with no
// last good copy of a document kept in KV, since anyone may name a document at /oauth/token.
// Dynamic client registration is on too, for clients without CIMD (Gemini's web app, grok.com),
// under the library's own redirect rules; a client's record names no reader, and a grant is made
// only at a reader's consent (ADR-0085). A code exchange and a refresh are held to the tenant's
// connection stamp (`grantRefusal`): one that no longer matches is refused and its grant revoked,
// and one whose tenant is not active is refused for now.
export function oauthServer(env) {
  const host = env[READER_HOST];
  if (!env[OAUTH_KV] || !host) return null;
  if (!servers.has(host)) {
    const issuer = `https://${host}`;
    const resource = `${issuer}${MCP_PATH}`;
    const authorization = new OAuthAuthorizationServer({
      issuer,
      resources: [resource],
      authorizeEndpoint: AUTHORIZE_PATH,
      tokenEndpoint: TOKEN_PATH,
      clientRegistrationEndpoint: REGISTER_PATH,
      scopesSupported: [MCP_SCOPE],
      clientIdMetadataDocumentEnabled: true,
      clientIdMetadataDocumentFallback: false,
      refreshTokenTTL: GRANT_IDLE_SECONDS,
      refreshTokenIdleTTL: GRANT_IDLE_SECONDS,
      clientRegistrationTTL: REGISTRATION_SECONDS,
      tokenExchangeCallback: async ({ props, env }) => {
        const refused = await grantRefusal(props, (tenant, stamp) => tenantRegistry(env).connectionStatus(tenant, stamp));
        if (refused === ENDED) throw new OAuthError("invalid_grant", { description: "this connection has ended; connect again" });
        if (refused === INACTIVE) throw new OAuthError("temporarily_unavailable", { description: "the account is not active now" });
      },
    });
    const validate = (env) => (asked, token) => authorization.validateToken(asked, token, env);
    // Only the metadata path reaches it: /mcp is handleMcp's, which takes a grant through `grant`.
    const metadata = new OAuthResourceServer({
      resourceMetadata: { resource, authorization_servers: [issuer], resource_name: "Cyris" },
      requiredScopes: [MCP_SCOPE],
      handler: { fetch: () => new Response(null, { status: 404 }) },
      validateToken: validate,
    });
    const challenge = `Bearer realm="cyris", resource_metadata="${issuer}${RESOURCE_METADATA_PATH}", scope="${MCP_SCOPE}"`;
    // The library answers its own metadata path alone, so the root one is asked as that path.
    const serveMetadata = (request, env, ctx) =>
      metadata.fetch(new URL(request.url).pathname === RESOURCE_METADATA_ROOT ? new Request(`${issuer}${RESOURCE_METADATA_PATH}`, request) : request, env, ctx);
    servers.set(host, { authorization, metadata: { fetch: serveMetadata }, resource, challenge });
  }
  return servers.get(host);
}

const ENDED = "ended";
const INACTIVE = "inactive";

// Why a grant's `props` open nothing now, or null when they open their tenant: ENDED when the
// tenant no longer holds the stamp the grant carries, or it carries none, as one from before
// ADR-0088, which no later request mends; INACTIVE when its tenant is not active, which a resume or
// a cancel does. `connection(tenant, stamp)` is the registry's `connectionStatus`, never cached.
async function grantRefusal(props, connection) {
  const { tenant, stamp } = props ?? {};
  if (typeof tenant !== "string" || typeof stamp !== "string") return ENDED;
  const status = await connection(tenant, stamp);
  if (status === null) return ENDED;
  return status === ACTIVE ? null : INACTIVE;
}

// What a grant's token opens at /mcp: `{tenant, manages_sources}`, what a token that manages sources
// opens, while `grantRefusal` finds nothing against it; else null. `validate(token)` is the
// library's check of the token for /mcp, and `connection(tenant, stamp)` the registry's
// `connectionStatus`, both read on every request and never cached.
export async function grantTenant(token, { validate, connection }) {
  const checked = await validate(token);
  if (!checked?.scope?.includes(MCP_SCOPE)) return null;
  if (await grantRefusal(checked.props, connection)) return null;
  return { tenant: checked.props.tenant, manages_sources: true };
}

const escape = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// The consent card, the sign-in page's own (docs/design/ui-language.md §6 *account*), in `tag`'s
// catalog. Its form may send the reader on to `formTarget`, the client's callback, which a form's
// redirect is held to as much as its action is.
function page(t, tag, title, body, { status = 200, headers = new Headers(), formTarget = "" } = {}) {
  const legal =
    `<p class="legal"><a href="${HELP_PATH}">${escape(t("legal.help"))}</a> · ` +
    `<a href="${PRIVACY_PATH}">${escape(t("legal.privacy"))}</a> · ` +
    `<a href="${TERMS_PATH}">${escape(t("legal.terms"))}</a></p>`;
  const html =
    `<!doctype html><html lang="${escape(tag)}"><head><meta charset="utf-8">` +
    '<meta name="referrer" content="same-origin">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    `<title>${escape(title)}</title><style>${STYLE}${CONSENT_STYLE}</style></head>` +
    `<body><main><h1>${escape(title)}</h1>${body}${legal}</main></body></html>`;
  const policy = ["default-src 'none'", "style-src 'unsafe-inline'", `form-action 'self'${formTarget && ` ${formTarget}`}`, "base-uri 'none'", "frame-ancestors 'none'"];
  const answer = new Headers(headers);
  answer.set("Content-Type", "text/html; charset=utf-8");
  answer.set("Cache-Control", "no-store");
  answer.set("Content-Security-Policy", policy.join("; "));
  for (const [name, value] of Object.entries(PRIVATE_HEADERS)) answer.set(name, value);
  return new Response(html, { status, headers: answer });
}

// The card's two buttons side by side, the second the spec's secondary button (ui-language.md §4
// *button*), which the sign-in sheet styles.
const CONSENT_STYLE = ".actions{display:flex;gap:12px;flex-wrap:wrap}";

const redirect = (location, headers = new Headers()) => {
  const answer = new Headers(headers);
  answer.set("Location", location);
  answer.set("Cache-Control", "no-store");
  for (const [name, value] of Object.entries(PRIVATE_HEADERS)) answer.set(name, value);
  return new Response(null, { status: 302, headers: answer });
};

const resumeCookie = (kept) => `${RESUME_COOKIE}=${kept}; Max-Age=${RESUME_TTL_MS / 1000}; ${RESUME_ATTRIBUTES}`;
const clearedResumeCookie = () => `${RESUME_COOKIE}=; Max-Age=0; ${RESUME_ATTRIBUTES}`;

// The authorization request the resume cookie holds, as a query, or null.
function resumedQuery(request) {
  for (const part of (request.headers.get("Cookie") ?? "").split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name !== RESUME_COOKIE) continue;
    const kept = value.join("=");
    if (kept.length > RESUME_MAX_CHARS) return null;
    try {
      return new URLSearchParams(decodeURIComponent(kept)).toString() || null;
    } catch {
      return null;
    }
  }
  return null;
}

// Answers /authorize. `deps`: `api`, the library's helpers (`getOAuthApi`); `connect(sessionHash)`,
// the registry's `connectionStamp`; `session`, the registry's
// live session for the request or null, its tenant's status with it, `sessionHash`, its key, and
// `formToken`, the session's form token (hosted_session.js), which the consent form carries back, so
// an answer is taken only from the session the card was shown to; `stale`, whether the request
// brought a cookie that opened nothing; `language(tenant)`, the
// catalog tag the tenant's interface language reaches (ADR-0102); `forwarding(tenant)`, optional, whether
// the forwarding flag is on for the tenant (ADR-0124); and `log(what, fields)`, a line that names no token.
// A HEAD answers the status and headers its GET would, with no body. It goes no further than a GET's
// checks: no lookup of the client, no consent written to KV, and no request kept or dropped from the
// resume cookie; only a stale session cookie is cleared, as a GET clears it.
export async function handleAuthorize(request, deps) {
  const head = request.method === "HEAD";
  const answered = await authorize(request, deps, head);
  return head ? new Response(null, { status: answered.status, headers: answered.headers }) : answered;
}

async function authorize(request, deps, head) {
  const url = new URL(request.url);
  const method = head ? "GET" : request.method;
  const { session } = deps;
  // Signed out: the request waits in this browser's cookie while the reader signs in, and the
  // sign-in comes back to /authorize, which picks it up. Nothing of the client is fetched for a
  // visitor with no session.
  if (!session) {
    const headers = new Headers();
    if (deps.stale) headers.append("Set-Cookie", clearedSessionCookie());
    const kept = encodeURIComponent(url.search.slice(1));
    if (method === "GET" && !head && kept && kept.length <= RESUME_MAX_CHARS) headers.append("Set-Cookie", resumeCookie(kept));
    if (method === "GET") return redirect(`/login?next=${encodeURIComponent(AUTHORIZE_PATH)}`, headers);
    const t = translator("en");
    return page(t, "en", t("oauth.failed_title"), `<p>${escape(t("oauth.signed_out"))}</p>`, { status: 401, headers });
  }

  const tag = await deps.language(session.tenant_id);
  const t = translator(tag);
  const failed = (text, status = 400, headers) => page(t, tag, t("oauth.failed_title"), `<p>${escape(text)}</p>`, { status, headers });
  if (method !== "GET" && method !== "POST") return failed(t("oauth.invalid"), 405);
  if (method === "POST" && crossSite(request)) return failed(t("oauth.invalid"), 403);
  // Only an active tenant's reader may connect a tool: a grant would open nothing for any other. A
  // tenant whose deletion is pending never gets here: the router shows its reader the page that
  // cancels it, as every page of the site does.
  if (session.status !== ACTIVE) return failed(t("oauth.inactive"), 409);

  try {
    if (method === "POST") return await answerConsent(request, deps, () => failed(t("oauth.expired")));
    if (url.search.length <= 1) {
      const query = resumedQuery(request);
      const headers = new Headers(head ? {} : { "Set-Cookie": clearedResumeCookie() });
      return query ? redirect(`${AUTHORIZE_PATH}?${query}`, headers) : failed(t("oauth.nothing"), 400, headers);
    }
    // The card, or for a HEAD its headers alone: a card the library would refuse is not known
    // without the lookup a HEAD does not make.
    return head ? page(t, tag, "", "") : await consentPage(request, deps, t, tag);
  } catch (error) {
    // A request the library validated as far as the client's own callback goes back there with
    // the error; any other it refused, or a client whose document could not be read, is told here.
    if (error instanceof AuthorizationError && error.redirectTo) return redirect(error.redirectTo);
    if (error instanceof AuthorizationError || error instanceof CimdFetchError) {
      deps.log("oauth authorize refused", { tenant: session.tenant_id, error: error instanceof CimdFetchError ? "client document" : error.code });
      return failed(t("oauth.invalid"));
    }
    throw error;
  }
}

// The answer past OAUTH_LIMIT, with `Retry-After`: at the token and registration endpoints, which a
// client reads, an OAuth error body (RFC 6749 §5.2's shape; the library answers its own transient
// refusals `temporarily_unavailable`); at the consent page, which a browser opens, the card, in the
// catalog the request's Accept-Language reaches, since the limit is asked before any session is read.
export function limitedAnswer(request) {
  const headers = new Headers({ "Cache-Control": "no-store", "Retry-After": "60" });
  if (new URL(request.url).pathname !== AUTHORIZE_PATH) {
    headers.set("Content-Type", "application/json");
    const body = { error: "temporarily_unavailable", error_description: "too many requests; try again in a minute" };
    return new Response(JSON.stringify(body), { status: 429, headers });
  }
  const tag = acceptedCatalogTag(request.headers.get("Accept-Language"), Object.keys(CATALOGS));
  const t = translator(tag);
  headers.set("Vary", "Accept-Language");
  return page(t, tag, t("oauth.failed_title"), `<p>${escape(t("oauth.limited"))}</p>`, { status: 429, headers });
}

// The consent card for a request the library validated: who asks, where access goes, what it
// opens and what it does not, and which account it opens. While the forwarding flag is on for the
// session's tenant, what it opens includes the newsletter address (ADR-0124); off, the card is as
// it was.
async function consentPage(request, { api, session, formToken, forwarding }, t, tag) {
  const asked = await api.parseAuthRequest(request);
  const described = await api.describeConsent(asked);
  const consent = await api.beginConsent(asked);
  const client = described.clientName;
  const lines = [
    described.clientDomain ? t("oauth.published", { client, domain: described.clientDomain }) : t("oauth.unverified", { client }),
    t("oauth.redirect", { host: described.redirectHost }),
    described.redirectIsLoopback ? t("oauth.loopback") : null,
    t("oauth.can"),
    typeof forwarding === "function" && (await forwarding(session.tenant_id)) === true ? t("oauth.can_forwarding") : null,
    t("oauth.cannot"),
    t("oauth.account", { email: session.email }),
    t("oauth.lasts", { days: String(GRANT_IDLE_DAYS) }),
  ].filter(Boolean);
  const body =
    lines.map((line) => `<p>${escape(line)}</p>`).join("") +
    `<form method="post" action="${AUTHORIZE_PATH}"><input type="hidden" name="handle" value="${escape(consent.handle)}">` +
    `<input type="hidden" name="form" value="${escape(formToken)}">` +
    `<p class="actions"><button type="submit" name="decision" value="approve">${escape(t("oauth.allow"))}</button>` +
    `<button type="submit" name="decision" value="deny" class="secondary">${escape(t("oauth.deny"))}</button></p></form>`;
  return page(t, tag, t("oauth.title", { client }), body, { headers: consent.headers, formTarget: new URL(described.redirectUri).origin });
}

// The reader's answer. Allowed, the grant names the session's tenant and its connection stamp, and
// nothing that holds the reader's address: its user is an opaque value made for it alone, which the
// library writes into its keys and tokens. Denied, the client is told so.
async function answerConsent(request, { api, connect, session, sessionHash, formToken, log }, expired) {
  const form = new URLSearchParams(await request.text().catch(() => ""));
  const handle = form.get("handle") ?? "";
  if (!sameText(form.get("form") ?? "", formToken)) return expired();
  try {
    if (form.get("decision") !== "approve") {
      const denied = await api.denyConsent(request, handle);
      return redirect(denied.redirectTo, denied.headers);
    }
    const approved = await api.approveConsent(request, handle, { scope: [MCP_SCOPE] });
    const props = await connect(sessionHash);
    if (!props) return expired();
    const { redirectTo } = await api.completeAuthorization({
      request: approved.request,
      userId: newToken(),
      metadata: {},
      scope: [MCP_SCOPE],
      props,
    });
    log("oauth grant", { tenant: session.tenant_id, client: approved.request.clientId });
    return redirect(redirectTo, approved.headers);
  } catch (error) {
    // The handle expired, was spent, or came from another browser: the reader starts again.
    if (error instanceof AuthorizationError) return expired();
    throw error;
  }
}
