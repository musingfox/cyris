// The hosted Worker's doors, matched by host before path (hosted_hosts.js, ADR-0033). The reader
// host serves the readers, at its root: a tenant's site takes a tenant session and never an
// Access JWT, and serves the tenant that session names, which no URL does (ADR-0029); the sign-in
// takes neither; /api/vote takes a page's vote token and neither of the two (hosted_vote.js,
// ADR-0039), and /api/read the same token in its body (hosted_read.js); /mcp takes a tenant's MCP token, or an OAuth grant's token while the Worker has OAuth, and neither either (hosted_mcp.js, ADR-0067, ADR-0084), and /authorize, the grant's consent page, a session (hosted_oauth.js); /help, /privacy and /terms need no credential, and word their site bar from a live session's
// tenant when they get one, else from Accept-Language (hosted_legal.js); every page a signed-in
// reader gets carries the feedback link in its site bar (hosted_feedback.js); every other path there, a
// /hosted/ one included, is a 404. The operator host, wholly behind Access, serves the /hosted/
// routes alone, each of which still takes the Access JWT, by router.js's own check (ADR-0015), of
// an identity `CYRIS_HOSTED_OPERATORS` names (ADR-0037), and never reads a session; every other
// path there is a 404, so it never sets a reader's cookie. Any other host is a 404 throughout. So
// no tenant session opens an operator route, whatever Access covers, no path falls through from
// one host's routes to the other's, and a request with neither credential learns nothing, not
// even which tenants exist. Why the two: docs/decisions/0033-hosted-readers-sign-in-with-a-mailed-link.md.
// No workerd-only imports: vitest runs this under Node.
//
// On the operator host:
//   GET  /hosted/build                                      the commit this Worker was deployed from, whether the
//                                                           registry answers, and how many tenants it holds, for
//                                                           the release's check after a deploy (ADR-0119)
//   GET  /hosted/spend[?month=YYYY-MM]                      every tenant's AI spend in a UTC month
//   GET  /hosted/issue-mails                               every tenant's latest issue mail record: its state, reason and
//                                                           attempts, and no address (ADR-0099)
//   GET  /hosted/dashboard                                  a read-only page of every tenant, the pending
//                                                           invitations, the waitlist and the Worker's traffic (hosted_dashboard.js)
//   POST /hosted/backup                                     today's backup, now (hosted_backup.js)
//   GET  /hosted/inactive                                   the readers past inactive_months without a sign-in, and those
//                                                           within inactive_reminder_days of it (hosted_inactive.js)
//   GET  /hosted/waitlist                                   hosted waitlist entries in signup order
//   POST /hosted/waitlist/remove {"email": E}               remove an address from the waitlist
//   POST /hosted/invite {"email": E}                        invite E with no tenant: its first sign-in makes one
//   GET  /hosted/invites                                    the addresses invited so that have not signed in yet
//   POST /hosted/invite/revoke {"email": E}                 take such an address off the list, with its links
//   POST /hosted/test-account                               a test reader at an address the Worker makes, and its
//                                                           sign-in link, answered and never mailed (ADR-0128)
//   GET  /hosted/test-accounts                              those test readers, each with its tenant, when it was
//                                                           made and the tenant's status (ADR-0129)
//   GET  /hosted/sign-up                                    the sign-up cap, how many tenants count against it,
//                                                           and whether sign-up is open and full (ADR-0111)
//   POST /hosted/sign-up?cap=N                              set the cap: N tenants, 0 to close sign-up
//   GET  /hosted/sign-up/denied                             the addresses the operator revoked, which may not
//                                                           sign themselves up again (ADR-0111)
//   POST /hosted/sign-up/denied/remove {"email": E}         take E off that list
//   POST /hosted/tenants/<tenant>/register[?status=S]       register a tenant, or set its status
//   POST /hosted/tenants/<tenant>/schedule?times=T&timezone=Z[&daily_run_cap=N][&max_digest_times=M]
//                                                           the tenant's digest hours, run cap and most hours
//   POST /hosted/tenants/<tenant>/seed                      the schema, settings and sources
//   POST /hosted/tenants/<tenant>/run?period=P[&date=D]     queue one run of the tenant's digest
//   POST /hosted/tenants/<tenant>/poll                      one poll of the tenant's RSS buffer
//   GET  /hosted/tenants/<tenant>/report                    what the tenant's database holds
//   POST /hosted/tenants/<tenant>/budget?usd=N              the tenant's monthly AI allowance
//   POST /hosted/tenants/<tenant>/query                     one {sql, params} on its database
//   GET  /hosted/tenants/<tenant>/address                   the tenant's newsletter address
//   POST /hosted/tenants/<tenant>/rotate-address            a new address; every old one revoked
//   POST /hosted/tenants/<tenant>/revoke-address            every address revoked, none issued
//   POST /hosted/tenants/<tenant>/newsletter-source?name=N&from=A[&homepage=H][&lane=L]
//                                                           a newsletter source for its mail
//   GET  /hosted/tenants/<tenant>/page                      the page its readers' / serves, for the operator
//   POST /hosted/tenants/<tenant>/invite   {"email": E}     put E on the invite list and mail it a link
//   POST /hosted/tenants/<tenant>/revoke   {"email": E}     take E off the list, ending its sessions
//   GET  /hosted/tenants/<tenant>/members                   the tenant's invite list
//   POST /hosted/tenants/<new>/restore?date=D&from=T        T's export of day D into the new id <new>
//   GET  /hosted/tenants/<tenant>/deletion                  what deleting the tenant would remove
//   POST /hosted/tenants/<tenant>/delete                    delete the tenant's data, for good (ADR-0059)
//   GET  /hosted/tenants/<tenant>/audit                     the audit log's records for the tenant (hosted_audit.js)
//   POST /hosted/tenants/<tenant>/mcp-token                 a new MCP token for the tenant, shown once; its old one revoked
//   POST /hosted/tenants/<tenant>/mcp-revoke                the tenant's MCP token revoked (hosted_mcp.js, ADR-0067)
//
// On the reader host, each to a session, for the session's own tenant:
//   GET  /, /issues, /<YYYYMMDD>-<n>, /<YYYYMMDD>-<n>-raw, /favicon.svg
//                                                           the tenant's site: its latest issue, archive, issues,
//                                                           raw pages and icon (hosted_pages.js)
//   GET  /interest                                          the interest map its run wrote (ADR-0048); off for
//                                                           now: no page, the fixed 404 (hosted_pages.js INTEREST_MAP_ENABLED)
//   GET  /onboarding                                        the onboarding wizard every edition shares (ADR-0064);
//                                                           / sends a tenant with no issue yet here, and /settings
//                                                           one with no source, but from the wizard's own Finish
//   /api/onboarding/*, POST /run?period=P&date=D            the wizard's JSON and its start of the first issue
//                                                           (hosted_onboarding.js)
//   GET  /tour?step=S&from=F                                the tour's demo issue, the same for every tenant,
//                                                           from the wizard's quiet page or the settings page's
//                                                           replay entries (hosted_tour.js, ADR-0093)
//   GET  /tour/settings?step=S&from=F                       the tour's demo settings page, from the issue's
//                                                           chapter 1 or the Inbox's replay, with the reader's
//                                                           own newsletter address (hosted_tour.js, ADR-0093,
//                                                           ADR-0098, ADR-0100)
//   GET  /settings                                          the settings page every edition shares
//   /api/settings, /api/settings/values, /api/{sources,topics}, /api/account/..., /static/...
//                                                           that page's JSON and files (hosted_shared_settings.js, ADR-0043);
//                                                           its fonts, /static/fonts/*.woff2, to anyone
//   POST /account/cancel                                    the end of a pending deletion (hosted_account.js, ADR-0061)
//   while the tenant's deletion is pending, every page above is the page that cancels it, and
//   every JSON route and file is refused
//   /login, /login/confirm, /logout                         the sign-in (hosted_login.js)
//   GET /account/confirm, POST /account/{delete,export}     a mailed account link, to anyone holding
//                                                           one (hosted_account.js, ADR-0061)
//   GET  /help, /privacy, /terms                            the help page, privacy policy and terms, to anyone
//                                                           (hosted_legal.js)
//   POST /waitlist                                          join the hosted waitlist (hosted_waitlist.js)
//   GET, HEAD /unsubscribe?token=T                          the page of a hosted issue mail's unsubscribe link, to anyone;
//                                                           it changes nothing (hosted_unsubscribe.js, ADR-0125)
//   POST /unsubscribe?token=T                               turns that member's issue mail off, by the token alone: no
//                                                           cookie, Origin or form token, since the mail provider posts it
//   POST /api/vote   {url, vote}                            a reader's vote, by a vote token (hosted_vote.js)
//   POST /api/vote   {source, decision}                     a reader's source decision, the same way
//   POST /api/read   {token, view, visible_ms, clicks, layers}  a page's reading report, by a vote token in the body
//   POST /mcp                                               the tenant's digest, and for a token that manages
//                                                           sources its sources, for its reader's own AI tool, by the
//                                                           tenant's MCP token, no cookie (hosted_mcp.js, ADR-0067, ADR-0076);
//                                                           and as a token that manages sources does by an OAuth
//                                                           grant's token (ADR-0084)
//   only while the Worker has OAuth (hosted_oauth.js, ADR-0084, ADR-0085), else the fixed 404:
//   GET  /.well-known/oauth-protected-resource[/mcp], /.well-known/oauth-authorization-server,
//   POST /oauth/token, POST /oauth/register                 the library's discovery, token and registration
//                                                           endpoints, to anyone
//   GET, POST /authorize                                    the consent page, to a live session, for its own tenant;
//                                                           it, /oauth/token and /oauth/register limited per client address

import { ACCOUNT_PATHS, CANCEL_PATH, handleAccountLink, handleCancel } from "./hosted_account.js";
import { dashboardPage } from "./hosted_dashboard.js";
import { hostRole } from "./hosted_hosts.js";
import { DOCUMENT_PATHS, handleLegal } from "./hosted_legal.js";
import { AUTHORIZE_PATH, LOGIN_PATHS, confirmUrl, handleLogin } from "./hosted_login.js";
import { ONBOARDING_PAGE, isOnboardingApi } from "./hosted_onboarding.js";
import { TOUR_PAGE, TOUR_SETTINGS_PAGE } from "./hosted_tour.js";
import { statementShape } from "./hosted_audit.js";
import { admitOperator, operatorIdentity, unsetOperators } from "./hosted_operators.js";
import { ARCHIVE_PAGE, INTEREST_MAP_ENABLED, INTEREST_PAGE, PRIVATE_HEADERS, READ_PATH, VOTE_PATH, isSitePath, privateHeaders, siteHeaders } from "./hosted_pages.js";
import { SHARED_PAGE, isFontPath, isSharedPath, serveFont } from "./hosted_shared_settings.js";
import { MCP_PATH, connectCommand, handleMcp, newMcpToken } from "./hosted_mcp.js";
import { OAUTH_LIMITED_PATHS, OAUTH_RESOURCE_PATHS, OAUTH_SERVER_PATHS, handleAuthorize, limitKey, limitedAnswer } from "./hosted_oauth.js";
import { handleRead } from "./hosted_read.js";
import { handleVote } from "./hosted_vote.js";
import { UNSUBSCRIBE_PATH, handleUnsubscribe } from "./hosted_unsubscribe.js";
import { WAITLIST_PATH, handleWaitlist } from "./hosted_waitlist.js";
import { clearedSessionCookie, crossSite, formToken, newToken, sessionToken, tokenHash } from "./hosted_session.js";
import { MONTH } from "./ai_budget.js";
import { READER_HOST } from "./hosted_hosts.js";
import { HOSTED_GIT_SHA, RUN_PERIODS, accessRefusal, dayIn, refuseRunDate } from "./router.js";
import { ACTIVE, DELETED, PENDING_DELETION } from "./tenant_status.js";

const ACTIONS = [
  "register",
  "schedule",
  "seed",
  "run",
  "poll",
  "report",
  "query",
  "page",
  "invite",
  "revoke",
  "members",
  "address",
  "rotate-address",
  "revoke-address",
  "newsletter-source",
  "budget",
  "restore",
  "audit",
  "deletion",
  "delete",
  "mcp-token",
  "mcp-revoke",
];
const ROUTE = new RegExp(`^/hosted/tenants/([^/]+)/(${ACTIONS.join("|")})$`);
const METHOD = {
  register: "POST",
  schedule: "POST",
  seed: "POST",
  run: "POST",
  poll: "POST",
  report: "GET",
  query: "POST",
  page: "GET",
  invite: "POST",
  revoke: "POST",
  members: "GET",
  address: "GET",
  "rotate-address": "POST",
  "revoke-address": "POST",
  "newsletter-source": "POST",
  budget: "POST",
  restore: "POST",
  audit: "GET",
  deletion: "GET",
  delete: "POST",
  "mcp-token": "POST",
  "mcp-revoke": "POST",
};
// Every POST route changes a tenant or the registry: its status (register), its tables (seed, or
// any SQL by query, or a restored export), its runs and their spend (run, poll), its schedule,
// its AI allowance (budget), its newsletter address and sources, and who may sign in to it
// (invite, revoke), which agent may read it and manage its sources (mcp-token, mcp-revoke), or all of its data at once
// (delete); and POST /hosted/backup writes every
// tenant's export. So none takes another site's request (`crossSite`); a GET route changes
// nothing and is left to Access.

// The operator's sign-up cap, the addresses denied sign-up, and the removal of one (ADR-0111).
const SIGN_UP_PATH = "/hosted/sign-up";
const DENIED_PATH = "/hosted/sign-up/denied";
const DENIED_REMOVE_PATH = "/hosted/sign-up/denied/remove";

// The operator routes that reach every tenant at once, which the audit log records under no one
// tenant: every tenant's spend, the dashboard, the backup, which reads every tenant's database, and
// the inactive readers, whose addresses and tenants it lists, the latest issue mail of each tenant, and the sign-up cap, which decides
// whether a stranger may make a tenant, and its deny list, which names revoked readers (ADR-0111).
const EVERY_TENANT = new Set(["/hosted/spend", "/hosted/dashboard", "/hosted/backup", "/hosted/inactive", "/hosted/issue-mails", SIGN_UP_PATH, DENIED_PATH, DENIED_REMOVE_PATH]);

// What a run the registry would not queue is answered with: an issue already queued or running,
// or a tenant no longer active, is a conflict; a tenant at its daily cap is told to wait.
const REFUSED_RUN = { live: 409, inactive: 409, cap: 429 };

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

// The one answer for a path no route serves, and for a page the site lacks that might name
// something of the tenant's.
const NOT_FOUND = { error: "not found" };

// Where a request with no live session goes: to the sign-in, before any tenant is looked up, which
// returns to `page`, the page asked for, once the reader is in (hosted_login.js `returnTo`). A
// cookie that opened nothing is cleared.
function signInFirst(request, stale, page = "/") {
  const headers = new Headers({ "Cache-Control": "no-store", ...PRIVATE_HEADERS });
  if (stale) headers.append("Set-Cookie", clearedSessionCookie());
  if (request.method === "GET" || request.method === "HEAD") {
    headers.set("Location", page === "/" ? "/login" : `/login?next=${encodeURIComponent(page)}`);
    return new Response(null, { status: 302, headers });
  }
  headers.set("Content-Type", "application/json");
  return new Response(JSON.stringify({ error: "sign in first" }), { status: 401, headers });
}

// The registry's live session for this request, never a cached one, or none; its tenant is the
// one the registry bound it to, never one the request names.
async function liveSession(request, deps) {
  const token = sessionToken(request);
  const sessionHash = token ? await tokenHash(token) : null;
  const session = token ? await deps.session(sessionHash) : null;
  return { token, sessionHash, session };
}

// The clock a page's time is read from: the deps' `now`, which a test injects, else the real one.
const now = (deps) => (deps.now ? deps.now() : new Date());

// A document page (hosted_legal.js): to anyone, in the language of the session's tenant when the
// request has a live one. Only a GET or HEAD reads the session; any other method is refused with
// no lookup. A lookup that fails is no session: the page is the anonymous one, never a 500, since
// the page needs no credential and the language and the signed-in site bar are a courtesy.
async function documentRequest(request, deps) {
  if (request.method !== "GET" && request.method !== "HEAD") return handleLegal(request);
  let reader = null;
  try {
    const { session } = await liveSession(request, deps);
    if (session) {
      reader = {
        tag: await deps.account.language(session.tenant_id),
        email: session.email,
        timeZone: await deps.timeZone(session.tenant_id),
      };
    }
  } catch (error) {
    console.log("document page read without its session", { error: String(error?.message ?? error) });
  }
  return handleLegal(request, reader, () => now(deps));
}

// A page of the reader site, at `path`: served only to a live session, from the tenant the
// registry bound that session to; nothing in the request names a tenant.
async function siteRequest(request, path, deps) {
  const { token, sessionHash, session } = await liveSession(request, deps);
  if (!session) return signInFirst(request, token !== null, path);
  const tenant = session.tenant_id;
  // Every page a signed-in reader gets carries the feedback link in its site bar, addressed from
  // this session's member and this page (hosted_feedback.js); a redirect or a refusal, no page,
  // goes out as it is.
  const feedback = async (response) =>
    deps.feedback(response, { tenant, email: session.email, url: request.url, at: now(deps) });
  // A tenant whose reader asked for its deletion shows that reader one page, wherever they go,
  // until the deletion is cancelled or done (ADR-0061).
  if (session.status === PENDING_DELETION) return feedback(await deps.pendingPage(request, tenant, await formToken(token)));
  // The tenant's settings page is the Worker's own (ADR-0043), not a page its run wrote; a paused
  // tenant may still change its settings. It carries this session's vote token, as a page the run
  // wrote does, so its probe shows a signed-in reader the site bar's links.
  const voteToken = () => deps.voteToken(sessionHash);
  // The onboarding wizard is the Worker's own page too (ADR-0064), served as the settings page is.
  if (path === ONBOARDING_PAGE) {
    return siteHeaders(await feedback(await deps.onboarding(request, tenant, path, { voteToken, formToken: await formToken(token), session })));
  }
  // The tour's demo issue and demo settings page are the Worker's own pages too (ADR-0093): the same
  // for every tenant, worded in its catalog, with no token of the session's, since nothing on them
  // may write.
  if (path === TOUR_PAGE || path === TOUR_SETTINGS_PAGE) return siteHeaders(await feedback(await deps.tour(request, tenant, { session })));
  // A tenant with no source waits for onboarding, so its settings page sends it there, unless the
  // wizard's own Finish sent the reader here (ADR-0020).
  if (path === SHARED_PAGE && new URL(request.url).searchParams.get("from") !== "onboarding" && (await deps.awaitingOnboarding(tenant))) {
    return toOnboarding();
  }
  if (path === SHARED_PAGE) {
    return siteHeaders(await feedback(await deps.sharedSettings(request, tenant, path, { voteToken, formToken: await formToken(token), session })));
  }
  // The interest map is a page the tenant's run wrote (ADR-0048), served as its issues are, and a
  // page only while it is on (`isPage`). Until a run has written it, the reader gets the one fixed
  // 404.
  if (path === INTEREST_PAGE) {
    const map = await deps.page(request, tenant, path, voteToken);
    return siteHeaders(map.status === 404 ? json(NOT_FOUND, 404) : await feedback(map));
  }
  // A paused tenant's pages stay readable; only its runs stop. The page carries a vote token for
  // this session, made only if the page is one that is served. A tenant with no issue yet has
  // neither a latest page nor an archive: its reader is sent to the wizard, whose last step makes
  // the first issue (ADR-0064), and straight to that step once the tenant has a source.
  // An archive missing beside an issue is a page that failed to store, and stays a 404.
  const page = await deps.page(request, tenant, path, voteToken);
  const latestMissing = async () => path === "/" || (await deps.page(request, tenant, "/", null)).status === 404;
  if ((path === "/" || path === ARCHIVE_PAGE) && page.status === 404 && (await latestMissing())) {
    return toOnboarding((await deps.awaitingOnboarding(tenant)) ? "" : FIRST_ISSUE_STEP);
  }
  return siteHeaders(await feedback(page));
}

// The wizard's first-issue step, by the hash onboarding.js opens it on.
const FIRST_ISSUE_STEP = "#first-issue";

// The reader sent to the onboarding wizard, at `step` when one is named.
function toOnboarding(step = "") {
  return new Response(null, { status: 302, headers: { Location: ONBOARDING_PAGE + step, "Cache-Control": "no-store", ...PRIVATE_HEADERS } });
}

// The wizard's JSON and its start of the first issue (hosted_onboarding.js): to a live session, for
// the session's own tenant, which nothing in the request names.
async function onboardingRequest(request, path, deps) {
  const { token, session } = await liveSession(request, deps);
  if (!session) return signInFirst(request, token !== null);
  return deps.onboarding(request, session.tenant_id, path, { formToken: await formToken(token), session });
}

// The shared settings page's JSON and /static/ files (ADR-0043): to a live session, for the
// session's own tenant, which nothing in the request names.
async function sharedRequest(request, path, deps) {
  const { token, sessionHash, session } = await liveSession(request, deps);
  if (!session) return signInFirst(request, token !== null);
  return deps.sharedSettings(request, session.tenant_id, path, { formToken: await formToken(token), session, sessionHash });
}

// The OAuth consent page (hosted_oauth.js): to a live session, for the session's own tenant, which
// nothing in the request names. Signed out, it keeps the request and sends the reader to sign in. A
// tenant whose reader asked for its deletion shows that reader the page that cancels it, as every
// page of the site does (ADR-0061).
async function authorizeRequest(request, deps) {
  const { token, sessionHash, session } = await liveSession(request, deps);
  if (session?.status === PENDING_DELETION) {
    const pending = await deps.pendingPage(request, session.tenant_id, await formToken(token));
    return deps.feedback(pending, { tenant: session.tenant_id, email: session.email, url: request.url, at: now(deps) });
  }
  const form = session ? await formToken(token) : "";
  return handleAuthorize(request, { ...deps.oauth, session, sessionHash, formToken: form, stale: token !== null && !session });
}

// A mailed account link's page and presses, which take the link and no session, and the pending
// page's cancel, which takes its session (hosted_account.js).
async function accountRequest(request, path, deps) {
  const live = () => liveSession(request, deps);
  if (path === CANCEL_PATH) {
    const { token, session } = await live();
    return handleCancel(request, { session, formToken: token ? await formToken(token) : "", cancel: deps.account.cancel });
  }
  return handleAccountLink(request, path, { ...deps.account, session: async () => (await live()).session });
}

// The address in an operator route's JSON body, `{"email": ...}`: in the body, so it is in no URL
// and no log line. Anything else is "", which the registry refuses.
async function bodyEmail(request) {
  try {
    const body = await request.json();
    return typeof body?.email === "string" ? body.email : "";
  } catch {
    return "";
  }
}

// The tenant the audit log records a request to `url` under: the path's tenant for a tenant
// route, whatever its method, null for one that reaches every tenant, and undefined for one that
// reaches no tenant's data (the waitlist, a path no route serves), which is not recorded.
function auditedTenant(url) {
  const match = ROUTE.exec(url.pathname);
  if (match) return match[1];
  return EVERY_TENANT.has(url.pathname) ? null : undefined;
}

// The other tenant whose data a request to `url` reads, or null: a restore's source, whose whole
// export it reads, so the access is in that tenant's list as well as the new id's.
function readsFrom(url) {
  return ROUTE.exec(url.pathname)?.[2] === "restore" ? url.searchParams.get("from") : null;
}

// Writes the audit log's record of an admitted operator's request (hosted_audit.js, ADR-0056) and
// answers whether it was written. A /query's record holds its statement's shape, read from a copy
// of the body, so the route still reads the body itself.
async function recordAccess(request, url, identity, tenant, deps) {
  let sql = null;
  if (tenant !== null && request.method === "POST" && ROUTE.exec(url.pathname)[2] === "query") {
    const body = await request
      .clone()
      .json()
      .catch(() => null);
    if (typeof body?.sql === "string") sql = statementShape(body.sql);
  }
  try {
    const path = url.pathname + url.search;
    const answer = await deps.recordAccess({ identity, tenant, from: readsFrom(url), method: request.method, path, sql });
    return Number.isInteger(answer?.recorded);
  } catch (error) {
    // Named by its message alone: the record, and any statement in it, stays out of the log.
    console.error("audit log: the access was not recorded:", String(error?.message ?? error));
    return false;
  }
}

// `deps`: accessKeys, as router.js takes them; `tenantCount()`, how many tenants the registry holds
// that are not deleted, which throws when the registry cannot be read; `recordAccess(access)`, which writes the audit
// log's record and answers `{recorded}` or `{refused}`, and `audit(tenant)`, its records for that
// tenant (tenant_registry.js); and per tenant, `register(tenant, status)`,
// which answers `{tenant}` or `{refused}`, `tenant(tenant)`, its registry row or null,
// `schedule(tenant, { times, timeZone, dailyRunCap, maxDigestTimes })`, which answers `{tenant, settings}` or
// `{refused}`, `setBudget(tenant, usd)`, which answers `{tenant}` or `{refused}`, `spend(month)`,
// every tenant's month (tenant_registry.js `spend`), `overview()`, what the dashboard shows
// (tenant_registry.js `overview`), `traffic()`, the hosted Worker's traffic from Cloudflare's
// analytics or `{unavailable}` (cf_analytics.js `workerTraffic`), `seed(tenant)`, `report(tenant)`, `queueRun(tenant, { period, date, origin })`,
// which answers `{queued}` or `{refused, code}`, `poll(tenant)`, which answers what the poll did
// or `{error}`, `query(tenant, request)`, which answers the request's `{sql, params}` from that
// tenant's object as its run's gateway does, `inboundAddress(tenant)`, `rotateAddress(tenant)`
// and `revokeAddress(tenant)`, the registry's answers, `addNewsletterSource(tenant, params)`,
// which answers `{source}` or `{refused, status}`, `page(request, tenant, path, voteToken)`, which
// answers a page of the reader site from that tenant's object, `invite(tenant, email)` and
// `revoke(tenant, email)`, which answer the registry's `{member}`, `{revoked}` or
// `{refused, status}`, `members(tenant)`, and `signIn(email, {invitation})` (hosted_login.js's
// createSignIn); `inviteAddress(email)`, which answers the registry's `{member}` with a null
// `tenant_id` for an address invited with no tenant, or `{refused, status}`, `pendingInvites()` and
// `revokeInvite(email)`, which answers `{revoked}` or `{refused, status}`; `issueTestSignIn(codeHash)`, the
// registry's `{email, expires_at}` for a test reader, and `testAccounts()`, its list of them; `signUp()` and
// `setSignUpCap(cap)`, the registry's sign-up state and its setter, which answers it or `{refused}`,
// `deniedSignUps()` and `allowSignUp(email)`, its deny list and the removal of one address from it,
// which answers `{allowed}` or `{refused, status}`; `restore(tenant, {date, from})`, which answers what hosted_backup.js's
// restoreExport does, and `backup()`, today's backup's summary; `deletion(tenant)`, what deleting
// it would remove, and `deleteTenant(tenant)`, which deletes it and answers what went or
// `{refused, status}`; `issueMcpToken(tenant, tokenHash)` and `revokeMcpToken(tenant)`, the
// registry's answers (ADR-0067). For readers:
// `mcp`, what hosted_mcp.js's `handleMcp` takes, `oauth`, null while the Worker has no OAuth, else
// what hosted_oauth.js's `handleAuthorize` takes, `serve(request)`, the library's answer on one of
// its own paths, and `limit(key)`, whether a request counted under `key` may go on now,
// `session(sessionHash)`, the registry's live session or null, its tenant's status with it,
// `onboarding(request, tenant, path, {voteToken, formToken, session})`, which answers the onboarding
// wizard and its routes (hosted_onboarding.js), `tour(request, tenant, {session})`, which answers
// the tour's demo issue and demo settings page (hosted_tour.js), `awaitingOnboarding(tenant)`, whether the tenant has
// no source yet, `sharedSettings(request, tenant, path, {voteToken, formToken, session, sessionHash})`, which answers the shared
// settings page, its JSON and its files (hosted_shared_settings.js), the page with the token
// `voteToken()` answers and every write held to `formToken`, the session's form token,
// `pendingPage(request, tenant, formToken)`, the page a tenant whose deletion is pending shows,
// `account.language(tenant)`, the catalog tag the tenant's interface language reaches, which also words the document
// pages' site bar for a signed-in reader,
// `timeZone(tenant)`, the IANA zone of the tenant's schedule or null, which the Feedback mail's time is
// written in, `now()`, the clock that time is read from (the real one when absent),
// `feedback(response, {tenant, email, url, at, timeZone})`, that page with the feedback link in its
// site bar (hosted_feedback.js), in the catalog the tenant's interface language reaches, `at` being the time
// the page was served, and `timeZone` being the tenant's zone for it, or none,
// `account`, what hosted_account.js's `handleAccountLink` takes and `cancel(tenant)`, the
// registry's `cancelDeletion`,
// `unsubscribe(token)`, the registry's `unsubscribe`, which turns off the issue mail the token names, if any,
// `voteToken(sessionHash)`, the token that session's pages vote with, `voteSession(token)`, the
// live session a vote token names or null, `voteTokenExpired(token)`, whether a refused token is
// one made here, past its lifetime, for a session still live, `recordRead(tenant, {view, visible_ms, clicks, layers})`, which raises the reading a page's view id names (hosted_read.js), `recordVote(tenant, {url, vote})`, which queues the
// vote in that tenant's object and answers `{queued}` or `{refused, status}`, and `login`, what
// handleLogin takes.
export async function handleHostedRequest(request, env, deps) {
  // Every answer, a refusal or an operator's JSON as much as a page, is kept out of any index.
  return privateHeaders(await route(request, env, deps));
}

// The host first, then the path: each host's routes are its own, and nothing matched on either is
// the one fixed 404.
async function route(request, env, deps) {
  const url = new URL(request.url);
  const role = hostRole(url, env);
  if (role === "reader") return (await readerRoute(request, url, env, deps)) ?? json(NOT_FOUND, 404);
  if (role === "operator" && url.pathname.startsWith(OPERATOR_PREFIX)) return operatorRoute(request, url, env, deps);
  return json(NOT_FOUND, 404);
}

// Every path the operator host serves is under it; no reader's path is.
const OPERATOR_PREFIX = "/hosted/";

// Whether `path` is a page of the reader site: the settings page, or a path of the site's own shape
// (hosted_pages.js `isSitePath`). The interest map is none while it is off, so a map an earlier
// run wrote is unreadable and its path a 404 like any other path no route serves.
const isPage = (path) =>
  path === SHARED_PAGE || path === ONBOARDING_PAGE || path === TOUR_PAGE || path === TOUR_SETTINGS_PAGE || (isSitePath(path) && (INTEREST_MAP_ENABLED || path !== INTEREST_PAGE));

// A reader's route on the reader host, or undefined when the path is none. The site is at the
// root: a page (`isPage`) is the session's tenant's, and every other path is one of the Worker's
// routes or none.
async function readerRoute(request, url, env, deps) {
  if (isPage(url.pathname)) return siteRequest(request, url.pathname, deps);
  if (isOnboardingApi(url.pathname)) return onboardingRequest(request, url.pathname, deps);
  if (isFontPath(url.pathname)) return serveFont(request, url.pathname);
  if (isSharedPath(url.pathname)) return sharedRequest(request, url.pathname, deps);
  if (LOGIN_PATHS.has(url.pathname)) return handleLogin(request, deps.login);
  if (ACCOUNT_PATHS.has(url.pathname)) return accountRequest(request, url.pathname, deps);
  // The help page, privacy policy and terms need no credential: a reader reads them before signing
  // in. A live session, if the request carries one, only words the site bar and its Feedback mail in
  // its tenant's language, with its member's address; a cookie that opens nothing is as none, and is
  // neither refused nor cleared.
  if (DOCUMENT_PATHS.has(url.pathname)) return documentRequest(request, deps);
  // The unsubscribe link of a hosted issue's mail takes its token from the query and nothing else: no
  // cookie, no Origin, no form token, since the mail provider's server posts it (ADR-0125).
  if (url.pathname === UNSUBSCRIBE_PATH) return handleUnsubscribe(request, { off: deps.unsubscribe });
  // The waitlist endpoint accepts cross-origin signups from the marketing site after Turnstile verification.
  if (url.pathname === WAITLIST_PATH) return handleWaitlist(request, env, deps.waitlist);
  // The vote route takes a vote token, which a page served to a session carries; no Access JWT, no
  // cookie, and no operator route is reached through it.
  if (url.pathname === VOTE_PATH) return handleVote(request, deps);
  // The reading route takes the same token in the body, which a beacon can send, and nothing else.
  if (url.pathname === READ_PATH) return handleRead(request, deps);
  // The MCP endpoint takes a tenant's MCP token, or an OAuth grant's token, and nothing else: no
  // cookie, no Access JWT, and no argument names a tenant (ADR-0067, ADR-0084).
  if (url.pathname === MCP_PATH) return handleMcp(request, deps.mcp);
  // OAuth for the MCP endpoint, only while the Worker has it (ADR-0084): the consent page takes a
  // session, and the library's metadata, token and registration endpoints take none and reach no
  // tenant. The token and registration endpoints and the consent page answer anyone, so each is
  // limited per client address first (ADR-0085).
  if (deps.oauth && OAUTH_LIMITED_PATHS.has(url.pathname) && !(await deps.oauth.limit(limitKey(request)))) return limitedAnswer(request);
  if (deps.oauth && url.pathname === AUTHORIZE_PATH) return authorizeRequest(request, deps);
  if (deps.oauth && (OAUTH_SERVER_PATHS.has(url.pathname) || OAUTH_RESOURCE_PATHS.has(url.pathname))) return deps.oauth.serve(request);
  return undefined;
}

const BUILD_PATH = "/hosted/build";

// `/hosted/build`'s answer, these three fields alone: the deployed commit or null, and the registry's
// count of tenants not deleted, or that it could not be read, as just after a deploy, when the
// registry's object restarts on the new code. That is answered, not thrown: it is what the check
// asks about.
async function build(env, deps) {
  const git_sha = env[HOSTED_GIT_SHA] || null;
  try {
    return { git_sha, registry_reached: true, tenants: await deps.tenantCount() };
  } catch (error) {
    console.error("build: the registry was not reached:", String(error?.message ?? error));
    return { git_sha, registry_reached: false, tenants: null };
  }
}

// An operator's route on the operator host: the Access JWT, and only it, of an identity the
// operator list names (hosted_operators.js), though Access covers the whole host. Access lets in
// whoever its application admits; a reader put there by mistake would otherwise hold the
// operator's every route.
async function operatorRoute(request, url, env, deps) {
  const admit = admitOperator(env);
  let identity = null;
  const admitted = (claims) => {
    const refused = admit(claims);
    if (!refused) identity = operatorIdentity(claims);
    return refused;
  };
  const refusal = unsetOperators(env) ?? (await accessRefusal(request, env, deps, admitted));
  if (refusal) return json({ error: "forbidden", detail: refusal }, 403);

  // The audit log's record of this access, written before any route acts: a request to tenant
  // data whose record cannot be written is refused, so the log never misses an access that was
  // made, and cannot be filled in afterwards (ADR-0056). A refusal by Access above is no access.
  const tenantAudited = auditedTenant(url);
  if (tenantAudited !== undefined && !(await recordAccess(request, url, identity, tenantAudited, deps))) {
    return json({ error: "the access could not be recorded, so it was not made" }, 503);
  }

  // What the release's check asks once a deploy is done (ADR-0119): the commit, and whether the
  // registry answers, with a count of its tenants and nothing of any one of them. The audit log does
  // not record it, since it reads no tenant's data (`auditedTenant`).
  if (url.pathname === BUILD_PATH) {
    if (request.method !== "GET") return json({ error: "build takes GET" }, 405);
    return json(await build(env, deps));
  }

  // Every tenant's AI spend in one UTC month, this one unless named (ADR-0038): the one operator
  // route that names no tenant, since the question is the whole deployment's.
  if (url.pathname === "/hosted/spend") {
    if (request.method !== "GET") return json({ error: "spend takes GET" }, 405);
    const month = url.searchParams.get("month");
    if (month !== null && !MONTH.test(month)) return json({ error: `month is YYYY-MM, not ${month}` }, 400);
    return json(await deps.spend(month ?? undefined));
  }

  // The readers whose last sign-in the privacy policy's inactivity promise reaches: it only lists,
  // sends nothing and deletes nothing.
  if (url.pathname === "/hosted/inactive") {
    if (request.method !== "GET") return json({ error: "inactive takes GET" }, 405);
    return json(await deps.inactiveMembers());
  }

  // Each tenant's latest issue mail record, from the registry's `issue_mails` alone: it lists, mails
  // nothing and shows no address.
  if (url.pathname === "/hosted/issue-mails") {
    if (request.method !== "GET") return json({ error: "issue-mails takes GET" }, 405);
    return json(await deps.issueMailReport());
  }

  // The operator's overview page, from the registry and Cloudflare's analytics of this Worker: no
  // tenant's database is read. `traffic` never throws and answers `{unavailable}` when it cannot
  // read, so the page renders either way (ADR-0082).
  if (url.pathname === "/hosted/dashboard") {
    if (request.method !== "GET") return json({ error: "dashboard takes GET" }, 405);
    const [overview, traffic] = await Promise.all([deps.overview(), deps.traffic()]);
    return dashboardPage({ ...overview, traffic });
  }

  // Today's backup run now, as the tick runs it at its hour, for the operator's restore drill.
  if (url.pathname === "/hosted/backup") {
    if (request.method !== "POST") return json({ error: "backup takes POST" }, 405);
    if (crossSite(request)) return json({ error: "backup is posted from this site or with curl, not from another site" }, 403);
    return json(await deps.backup());
  }

  // A new reader's invitation, which names no tenant: their first sign-in makes it (ADR-0064). The
  // invitation is the address's first link, as a tenant's invite mails one. None of the three
  // reaches a tenant's data, so, like the waitlist's, none is recorded in the audit log.
  if (url.pathname === "/hosted/invite") {
    if (request.method !== "POST") return json({ error: "invite takes POST" }, 405);
    if (crossSite(request)) return json({ error: "invite is posted from this site or with curl, not from another site" }, 403);
    const answer = await deps.inviteAddress(await bodyEmail(request));
    if (answer.refused) return json({ error: answer.refused }, answer.status);
    const mail = await deps.signIn(answer.member.email, { invitation: true });
    return json({ ...answer.member, mail }, mail.error ? 502 : 200);
  }

  // A test reader, for an agent or an end-to-end test, neither of which reads a mailbox (ADR-0128).
  // It takes no address, so it never hands out a link for a real reader's; the registry makes one.
  // The link is a credential, kept by no cache and in no log. Like the invite, it reaches no
  // tenant's data, so the audit log does not record it.
  if (url.pathname === "/hosted/test-account") {
    if (request.method !== "POST") return json({ error: "test-account takes POST" }, 405);
    if (crossSite(request)) return json({ error: "test-account is posted from this site or with curl, not from another site" }, 403);
    const domain = env[READER_HOST];
    if (!domain) return json({ error: `the Worker has no ${READER_HOST}, so no sign-in link can be made` }, 503);
    const token = newToken();
    const { email, expires_at } = await deps.issueTestSignIn(await tokenHash(token));
    const response = json({ email, link: confirmUrl({ domain, token }), expires_at });
    response.headers.set("Cache-Control", "no-store");
    return response;
  }

  // The sign-up cap (ADR-0111): operator state in the registry, never a reader's setting. Read with
  // GET; set with POST, from the next ask at /login on, deleting no tenant. Both are recorded above,
  // before either acts.
  if (url.pathname === SIGN_UP_PATH) {
    if (request.method === "GET") return json(await deps.signUp());
    if (request.method !== "POST") return json({ error: "sign-up takes GET or POST" }, 405);
    if (crossSite(request)) return json({ error: "sign-up is posted from this site or with curl, not from another site" }, 403);
    const answer = await deps.setSignUpCap(url.searchParams.get("cap"));
    return answer.refused ? json({ error: answer.refused }, 400) : json(answer);
  }

  // The deny list: the addresses `revoke` and `invite/revoke` took off, which may not sign
  // themselves up while sign-up is open; an invitation, or this removal, lifts a denial.
  if (url.pathname === DENIED_PATH) {
    if (request.method !== "GET") return json({ error: "sign-up/denied takes GET" }, 405);
    return json(await deps.deniedSignUps());
  }
  if (url.pathname === DENIED_REMOVE_PATH) {
    if (request.method !== "POST") return json({ error: "sign-up/denied/remove takes POST" }, 405);
    if (crossSite(request)) {
      return json({ error: "sign-up/denied/remove is posted from this site or with curl, not from another site" }, 403);
    }
    const answer = await deps.allowSignUp(await bodyEmail(request));
    return answer.refused ? json({ error: answer.refused }, answer.status) : json(answer);
  }

  // The test accounts name no reader, so, as the invitations are, they are in no audit record.
  if (url.pathname === "/hosted/test-accounts") {
    if (request.method !== "GET") return json({ error: "test-accounts takes GET" }, 405);
    return json(await deps.testAccounts());
  }

  if (url.pathname === "/hosted/invites") {
    if (request.method !== "GET") return json({ error: "invites takes GET" }, 405);
    return json(await deps.pendingInvites());
  }

  if (url.pathname === "/hosted/invite/revoke") {
    if (request.method !== "POST") return json({ error: "invite/revoke takes POST" }, 405);
    if (crossSite(request)) {
      return json({ error: "invite/revoke is posted from this site or with curl, not from another site" }, 403);
    }
    const answer = await deps.revokeInvite(await bodyEmail(request));
    return answer.refused ? json({ error: answer.refused }, answer.status) : json(answer.revoked);
  }

  if (url.pathname === "/hosted/waitlist") {
    if (request.method !== "GET") return json({ error: "waitlist takes GET" }, 405);
    return json(await deps.waitlistEntries());
  }

  if (url.pathname === "/hosted/waitlist/remove") {
    if (request.method !== "POST") return json({ error: "waitlist/remove takes POST" }, 405);
    if (crossSite(request)) {
      return json({ error: "waitlist/remove is posted from this site or with curl, not from another site" }, 403);
    }
    const answer = await deps.removeWaitlist(await bodyEmail(request));
    return answer.refused ? json({ error: answer.refused }, answer.status) : json(answer);
  }

  const match = ROUTE.exec(url.pathname);
  if (!match) {
    return json({ error: "not found", routes: `/hosted/tenants/<tenant>/{${ACTIONS.join(",")}}` }, 404);
  }
  const [, tenant, action] = match;
  if (request.method !== METHOD[action]) return json({ error: `${action} takes ${METHOD[action]}` }, 405);
  // The Access cookie is SameSite=None, so a page on any site can post to the operator's routes
  // with the operator's sign-in, a text/plain body included. So no POST route takes another
  // site's request, before any tenant is looked up or any body read; curl, hosted.sh's, sends none
  // of the headers that would mark one.
  if (METHOD[action] === "POST" && crossSite(request)) {
    return json({ error: `${action} is posted from this site or with curl, not from another site` }, 403);
  }

  // The registry is the tenant list: a tenant is registered here first, and every other
  // route is refused for one it does not hold. Only an active tenant is started.
  if (action === "register") {
    const answer = await deps.register(tenant, url.searchParams.get("status") ?? undefined);
    return answer.refused ? json({ error: answer.refused }, 400) : json(answer.tenant);
  }
  // A restore fills a tenant id the registry does not hold yet (hosted_backup.js), so it comes
  // before the registry check; registering the id is the operator's next step.
  if (action === "restore") {
    const params = { date: url.searchParams.get("date"), from: url.searchParams.get("from") };
    const answer = await deps.restore(tenant, params);
    return answer.refused ? json({ error: answer.refused }, answer.status) : json(answer);
  }
  // The audit log is read for any tenant id, registered or not: a tenant's records outlive it.
  if (action === "audit") return json(await deps.audit(tenant));
  const registered = await deps.tenant(tenant);
  if (!registered) return json({ error: `${tenant} is not a registered tenant` }, 404);

  // What deleting the tenant would remove, then its deletion (ADR-0059): first the registry's rows
  // that let a reader or a mail in, then every table of its own object. Both answer for a tenant
  // already deleted, so a deletion cut short between the two is finished by asking again, or by
  // the next tick (ADR-0061).
  if (action === "deletion") return json(await deps.deletion(tenant));
  if (action === "delete") {
    const answer = await deps.deleteTenant(tenant);
    return answer.refused ? json({ error: answer.refused }, answer.status) : json(answer);
  }
  // A deleted tenant stays deleted: no route below seeds, reads, schedules, addresses, invites or
  // runs it again, so none puts back a row or a table its deletion removed.
  if (registered.status === DELETED) return json({ error: `${tenant} was deleted` }, 410);

  if (action === "seed") return json(await deps.seed(tenant));
  if (action === "report") return json(await deps.report(tenant));
  // The operator's way into one tenant's database from outside its run (`cyris --tenant`,
  // ADR-0036): the Access check above is the operator's credential, and the registry check is
  // what keeps a mistyped tenant from creating an object. A paused tenant is still read and
  // written, as its report and seed are; only its runs stop.
  if (action === "query") return deps.query(tenant, request);
  // The registry is where a tenant's schedule lives, checked there; a paused tenant may get one.
  if (action === "schedule") {
    const times = url.searchParams.get("times");
    const answer = await deps.schedule(tenant, {
      times: times === null ? null : times.split(","),
      timeZone: url.searchParams.get("timezone") ?? undefined,
      dailyRunCap: url.searchParams.get("daily_run_cap") ?? undefined,
      maxDigestTimes: url.searchParams.get("max_digest_times") ?? undefined,
    });
    return answer.refused ? json({ error: answer.refused }, 400) : json(answer);
  }
  // A paused tenant may be given an allowance, which its next run after resuming is held to.
  if (action === "budget") {
    const answer = await deps.setBudget(tenant, url.searchParams.get("usd"));
    return answer.refused ? json({ error: answer.refused }, 400) : json(answer.tenant);
  }
  // A tenant's newsletter address, paused or not, since a paused tenant still takes mail. Only
  // the operator reads it here, behind Access; no run container can reach the registry.
  if (action === "address") {
    const held = await deps.inboundAddress(tenant);
    return held ? json({ tenant, ...held }) : json({ error: `${tenant} has no newsletter address` }, 404);
  }
  if (action === "rotate-address") return json({ tenant, ...(await deps.rotateAddress(tenant)) });
  if (action === "revoke-address") return json({ tenant, ...(await deps.revokeAddress(tenant)) });
  if (action === "newsletter-source") {
    const answer = await deps.addNewsletterSource(tenant, Object.fromEntries(url.searchParams));
    return answer.refused ? json({ error: answer.refused }, answer.status) : json({ tenant, ...answer });
  }
  // The operator reads a tenant's latest page here, with Access, sandboxed as the reader site
  // serves it; the operator holds no tenant session, so the reader site itself is never theirs.
  if (action === "page") return siteHeaders(await deps.page(request, tenant, "/"));
  // The tenant's MCP token (ADR-0067): made here, its SHA-256 alone kept in the registry, and the
  // token in this one answer, which no cache keeps, for the operator to hand its reader. It is in
  // no URL and no log line, and the audit log records only the route. A new one revokes the old.
  // A paused tenant may be given one; it opens nothing until the tenant is active.
  if (action === "mcp-token") {
    const token = newMcpToken();
    const issued = await deps.issueMcpToken(tenant, await tokenHash(token));
    if (issued.refused) return json({ error: issued.refused }, issued.status);
    const endpoint = env[READER_HOST] ? `https://${env[READER_HOST]}${MCP_PATH}` : null;
    const response = json({ ...issued, token, endpoint, command: endpoint ? connectCommand(endpoint, token) : null });
    response.headers.set("Cache-Control", "no-store");
    return response;
  }
  if (action === "mcp-revoke") return json({ tenant, ...(await deps.revokeMcpToken(tenant)) });
  if (action === "members") return json(await deps.members(tenant));
  if (action === "revoke") {
    const answer = await deps.revoke(tenant, await bodyEmail(request));
    return answer.refused ? json({ error: answer.refused }, answer.status) : json(answer.revoked);
  }
  if (action === "invite") {
    const answer = await deps.invite(tenant, await bodyEmail(request));
    if (answer.refused) return json({ error: answer.refused }, answer.status);
    // The invitation is the member's first sign-in link, as single-use and short-lived as one
    // /login mails, in a mail worded as an invitation (hosted_sign_in_mail.js). Mailed now, so the operator sees whether it went, and held by no cap on
    // readers' asking, so inviting again always rescues a reader a stranger has held.
    const mail = await deps.signIn(answer.member.email, { invitation: true });
    return json({ ...answer.member, mail }, mail.error ? 502 : 200);
  }

  if (registered.status !== ACTIVE) return json({ error: `${tenant} is ${registered.status}, not ${ACTIVE}` }, 409);
  // The tick's poll, out of the cron, so the operator can see a tenant's buffer fill and what one
  // poll costs without waiting for the hour. A paused tenant is polled by neither.
  if (action === "poll") {
    const polled = await deps.poll(tenant);
    return json(polled, polled.error ? 502 : 200);
  }
  // A manual run names its period, so it runs whatever the hour; a date is taken only as
  // today or yesterday in the tenant's time zone, the registry's, as POST /run takes one. With
  // none named it is today there, named now: the run waits in the queue, and may start after
  // midnight. A tenant with no schedule has no zone to date its issue in.
  const period = url.searchParams.get("period");
  const date = url.searchParams.get("date");
  if (!RUN_PERIODS.includes(period)) {
    return json({ error: `period must be one of ${RUN_PERIODS.join(", ")}` }, 400);
  }
  const timeZone = registered.timezone;
  if (!timeZone) {
    return json({ error: `${tenant} has no schedule in the registry; POST /hosted/tenants/${tenant}/schedule first` }, 409);
  }
  if (date !== null) {
    const refused = await refuseRunDate(date, { runTimeZone: () => timeZone, now: deps.now });
    if (refused) return json({ error: refused[1] }, refused[0]);
  }
  const issue = { period, date: date ?? dayIn(timeZone, now(deps)), origin: "operator" };
  const answer = await deps.queueRun(tenant, issue);
  if (answer.refused) return json({ error: answer.refused, run: answer.run }, REFUSED_RUN[answer.code] ?? 409);
  return json(answer, 202);
}
