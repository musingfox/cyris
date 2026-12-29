// The onboarding wizard on the hosted Worker (ADR-0064): the page TriageServer renders from
// onboarding.html.j2, built per catalog without the steps whose keys the operator holds and without
// the votes step (scripts/build_shared_settings.py, ADR-0097), and the routes it calls that the
// settings page's do not answer, over the session's tenant's own object. The self-hosted votes
// step's two routes, `/api/onboarding/cards` and `/votes`, are not among them (ADR-0097). Its
// settings, schedule and sources steps write through the settings page's routes
// (hosted_shared_settings.js). No workerd-only imports: vitest runs this under Node.
//
//   GET  /onboarding                    the wizard, in the catalog the tenant's output language reaches
//   GET  /api/onboarding/headlines      the opening's sample headlines
//   GET  /api/onboarding/feeds          the catalog and its topics, while the tenant has no issue
//                                       yet, or no source
//   POST /api/onboarding/feed-check     {url, taken}: a feed the catalog lacks, checked and named,
//                                       while the tenant has no issue yet
//   GET  /api/onboarding/first-issue    the first issue's key, the newest run, and the one still queued
//   POST /run?period=P&date=D           the first issue, started: the tenant's object polls its feeds and
//                                       then queues it in the registry, while the site shows none
//
// The router has checked the session (hosted_router.js); the tenant is the session's, and no
// path, body or header names one (ADR-0029). Every write carries the form token the page was
// served with (ADR-0060). While the tenant's deletion is pending, every route is refused
// (ADR-0061). Every string a reader sees is a catalog key (ADR-0027).

import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json";
import HEADLINES from "../../../src/cyris/onboarding_headlines.json";
import BUILT from "./shared_settings.build.json";
import { PUBLISHED_ISSUES, VOTE_TOKEN_META } from "./hosted_pages.js";
import { CATALOGS, STATUS, bodyOf, refusalText, translator } from "./hosted_settings.js";
import { feedRefusal } from "./hosted_feed_check.js";
import { POLICY, addressKey, catalogFeed, catalogTag, distinctName, urlRefusal } from "./hosted_settings_rules.js";
import { sharedPagePolicy } from "./hosted_shared_settings.js";
import { FORM_TOKEN_HEADER, FORM_TOKEN_META, sameOrigin, sameText } from "./hosted_session.js";
import { RUN_PERIODS } from "./router.js";
import { firstIssueKey, scheduleNow } from "./first_issue_key.js";
import { LIVE_STATES } from "./run_queue.js";

// The wizard's path at the reader site's root: the self-hosted wizard's (`ONBOARDING_PATH` in
// src/cyris/entrypoints/triage_server.py), which its pages and its Finish link name.
export const ONBOARDING_PAGE = "/onboarding";
const HEADLINES_API = "/api/onboarding/headlines";
const FEEDS_API = "/api/onboarding/feeds";
const FEED_CHECK_API = "/api/onboarding/feed-check";
const FIRST_ISSUE_API = "/api/onboarding/first-issue";
// The wizard's start of the first issue, the path the app Worker's manual run takes (router.js).
const RUN_PATH = "/run";
const ROUTES = {
  [HEADLINES_API]: "GET",
  [FEEDS_API]: "GET",
  [FEED_CHECK_API]: "POST",
  [FIRST_ISSUE_API]: "GET",
  [RUN_PATH]: "POST",
};

// The wizard's own JSON routes, which this module answers to a live session.
export const isOnboardingApi = (path) => Object.hasOwn(ROUTES, path);

// The origin a reader's first issue is queued with in the registry (run_queue.js).
export const ONBOARDING_ORIGIN = "onboarding";

const OUTPUT_LANGUAGE = "digest.output_language";

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
const refused = (error, status, extra = {}) => json({ ok: false, error, ...extra }, status);

// How many of `listed` (TenantDb.sourceList) the tenant reads from: every source but a stopped one
// (ADR-0050).
const reading = (listed) => listed.filter((source) => source.config?.review !== "declined").length;

// Whether a tenant whose sources are `listed` waits for onboarding: it is set up and reads from no
// source (ADR-0020). A tenant not set up, `listed` null, has no table the wizard could write.
export const awaitingOnboarding = (listed) => listed !== null && reading(listed) === 0;

// The built wizard, with the session's form token in a <meta>, which the wizard sends with every
// write, and its vote token, which its capability probe sends, as the settings page is served
// (hosted_shared_settings.js). No inline block changes, so the policy's hashes still hold.
function servePage(request, tag, form, token) {
  const page = BUILT.onboarding[tag] ?? BUILT.onboarding.en;
  const metas = [
    form && `<meta name="${FORM_TOKEN_META}" content="${form}">\n`,
    token && `<meta name="${VOTE_TOKEN_META}" content="${token}">\n`,
  ].filter(Boolean);
  const html = metas.length ? page.html.replace("</head>", `${metas.join("")}</head>`) : page.html;
  return new Response(html, {
    status: 200,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": sharedPagePolicy(new URL(request.url).origin, page),
    },
  });
}

// `GET /api/onboarding/feeds` in TriageServer's shape (`_handle_get_onboarding_feeds`): the catalog
// and its topics, labelled in the tenant's words, until the tenant's first issue, so a reader
// can pick by hand after their AI tool has added some (ADR-0076), and whenever it waits for
// onboarding. After it, more are added one at a time on the settings page.
async function feedsAnswer(t, db) {
  const listed = await db.sourceList();
  const awaiting = awaitingOnboarding(listed);
  const closed = awaiting || listed === null ? null : await onboardingClosed(t, db);
  if (closed?.status === 503) return closed;
  const offered = listed !== null && !closed;
  return json({
    awaiting,
    topics: offered ? FEED_CATALOG.topics.map(({ id }) => ({ id, label: t(`onboarding_topic.${id}`) })) : [],
    feeds: offered ? FEED_CATALOG.feeds : [],
    // The wizard stops picking at the cap a save is refused past (hosted_shared_settings.js).
    ...(offered && { max_sources: POLICY.max_sources }),
  });
}

// `POST /api/onboarding/feed-check` in TriageServer's shape (`_handle_post_feed_check`): a feed the
// catalog lacks, held to the rules the settings page's Sources tab saves one by
// (hosted_settings_rules.js `urlRefusal`), and named by its host apart from every name the page
// lists in `taken` and the tenant holds. A feed the catalog lacks is fetched once and refused unless
// it answers a feed, as the settings page's save is (hosted_feed_check.js, ADR-0113). Writes nothing.
async function checkFeed(t, request, db, ownHosts) {
  const closed = await onboardingClosed(t, db);
  if (closed) return closed;
  const read = await bodyOf(request);
  if (read.refused) return refused(refusalText(t, read.refused), STATUS[read.refused.reason] ?? 400);
  const { url, taken } = read.body ?? {};
  const named = (one) => one && typeof one === "object" && typeof one.name === "string";
  if (typeof url !== "string" || !Array.isArray(taken) || !taken.every(named)) {
    return refused(refusalText(t, { reason: "body" }), 400);
  }
  const wrong = urlRefusal(url, ownHosts);
  if (wrong) {
    const reason = ["url_invalid", "url_scheme"].includes(wrong.reason) ? t("feed_check.not_a_url") : refusalText(t, wrong);
    return refused(reason, 422);
  }
  const address = new URL(url.trim());
  const held = ((await db.sourceList()) ?? []).map(({ name, url: at }) => ({ name, url: at ?? "" }));
  const listed = [...taken.map(({ name, url: at }) => ({ name, url: typeof at === "string" ? at : "" })), ...held];
  const key = addressKey(address.href);
  const same = listed.find((one) => one.url && addressKey(one.url) === key);
  if (same) return refused(t("feed_check.already_listed", { name: same.name }), 409, { name: same.name });
  const unread = catalogFeed(address.href) ? null : await feedRefusal(address.href, ownHosts);
  if (unread) return refused(refusalText(t, unread), 422);
  return json({ ok: true, name: distinctName(address.hostname.toLowerCase(), listed.map((one) => one.name)), url: address.href });
}

// Why a route of the wizard's own steps answers no more, or null while the tenant is onboarding:
// until it has its first issue, as the start of that issue asks. After it, the settings page adds a
// feed and the issues take the votes, so the wizard's own routes, which ADR-0064 makes the
// onboarding's, are refused, with their reason in the tenant's words.
async function onboardingClosed(t, db) {
  let issues;
  try {
    issues = (await db.query("SELECT count(*) AS n FROM digests", [])).rows[0].n;
  } catch (error) {
    console.warn("onboarding phase read failed:", String(error?.message ?? error));
    return refused(t("onboarding_api.unreadable"), 503);
  }
  return issues > 0 ? refused(t("onboarding_api.onboarding_done"), 409) : null;
}

// What the first-issue step and the start read of the tenant's own object: whether `key`'s issue,
// or any issue, is stored, whether the site shows one (a run stores its issue before its page, so a
// failed publish leaves the one without the other), how many sources it reads from, and its newest run that was not a
// preview, as `D1RunLog.newest` answers it (src/cyris/adapters/store/runs.py).
async function tenantState(t, db, key) {
  const rows = async (sql, params = []) => (await db.query(sql, params)).rows;
  const [issue] = key ? await rows("SELECT 1 AS held FROM digests WHERE date = ? AND period = ?", [key.date, key.period]) : [];
  const [{ n: issues }] = await rows("SELECT count(*) AS n FROM digests");
  const made = (await rows(`SELECT 1 AS held ${PUBLISHED_ISSUES} LIMIT 1`)).length > 0;
  const [newest] = await rows("SELECT id, finished_at, status, period, summary FROM digest_runs WHERE dry_run = 0 ORDER BY id DESC LIMIT 1");
  let run = null;
  if (newest) {
    const { summary, ...row } = newest;
    let said = {};
    try {
      said = JSON.parse(summary || "{}") ?? {};
    } catch {
      said = {};
    }
    // The run's own error can name the operator's key or account (ADR-0035): the reader gets a catalog
    // line. Nothing logs the text here, since the wizard reads this on every poll: the failed run
    // logged it once, tagged with its tenant, and alerted the operator with it.
    run = { ...row, digest_url: said.digest_url ?? null, error: said.error ? t("onboarding_api.run_failed") : null, failed_sources: said.failed_sources ?? [] };
  }
  return { published: Boolean(issue), made, unpublished: issues > 0 && !made, sources: reading((await db.sourceList()) ?? []), run };
}

// `GET /api/onboarding/first-issue` in TriageServer's shape (`_handle_get_first_issue`): the key the
// first issue takes now, today's date in the tenant's zone, whether that issue is stored, how many
// sources the tenant reads, its zone and hours, the registry's, and its newest run, which the page
// tells the run it starts from by id. Beside that shape: `made`, whether the site shows an issue;
// `unpublished`, whether one is stored that it does not show; `queue`, the tenant's run the registry
// is still to end, else its newest, whether it is still to end and when it was queued; and `start`,
// the reader's start whose run is not queued yet (TenantDb.startFirstIssue), or why it never was. A
// page opened anew knows a run by the last two, since `digest_runs` gets a row only at a run's end,
// and none from a run whose container never came up. `mail`, whether the tenant's issues are mailed
// (receivesIssueMail, the flag `issue-mail`, ADR-0126), is all the quiet page goes by before it says an
// email will tell of the issue. It is asked here alone, so no other onboarding request asks Flagship.
async function firstIssue(t, db, row, runs, now, mail) {
  const held = scheduleNow(row, now);
  if (!held) return refused(t("onboarding_api.no_schedule"), 409);
  const key = firstIssueKey(held.local, held.times);
  // The start, then the queue, then the tenant's own rows: what moves on to the next between two reads
  // then reads as under way, not as gone.
  const started = await db.firstIssueStart();
  const queue = (await runs()).map(({ state, queued_at }) => ({ live: LIVE_STATES.includes(state), queued_at }));
  let state;
  try {
    state = await tenantState(t, db, key);
  } catch (error) {
    console.warn("first issue read failed:", String(error?.message ?? error));
    return refused(t("onboarding_api.unreadable"), 503);
  }
  const last = queue.find((run) => run.live) ?? queue[0] ?? null;
  // A run queued since is what there is to tell of, not a start before it.
  const start = started && !(last && Date.parse(last.queued_at) > started.at) ? started : null;
  return json({
    ok: true,
    date: key.date,
    period: key.period,
    today: held.local.date,
    published: state.published,
    sources: state.sources,
    timezone: held.timeZone,
    hours: held.hours.map((hour) => `${String(hour).padStart(2, "0")}:00`),
    run: state.run,
    made: state.made,
    unpublished: state.unpublished,
    queue: last,
    start: start && { live: start.live, at: new Date(start.at).toISOString(), error: start.live ? null : (START_REFUSALS[start.code] ?? START_REFUSALS.late)(t) },
    mail: (await mail()) === true,
  });
}

// Why a start queued no run, in the reader's words: the registry's refusals (its
// `queueRun`), and START_LIMIT_MS passing; one literal key each, so tests/test_catalog_coverage.py
// reads them.
const START_REFUSALS = {
  cap: (t) => t("onboarding_api.run_cap"),
  inactive: (t) => t("onboarding_api.run_inactive"),
  late: (t) => t("onboarding_api.start_late"),
  stale: (t) => t("onboarding_api.run_stale"),
};

// `POST /run?period=&date=`, the wizard's start of the first issue: the tenant's object takes it
// (TenantDb.startFirstIssue), polls the feeds, since the run reads the buffer as it stands, and then
// queues the run in the registry (ADR-0032) with ONBOARDING_ORIGIN, held to the tenant's daily cap and
// its AI allowance as any is. This answers at once. Only the key the first-issue step names now is
// taken, so a page left open past an hour is told to reload rather than start another issue; and only
// while the tenant's site shows no issue, the tenant has no run under way and it reads from a source:
// once its first issue is out, its runs are its tick's (ADR-0064).
async function startFirstIssue(t, request, { db, tenant, row, runs, ownHosts, now }) {
  const url = new URL(request.url);
  const held = scheduleNow(row, now);
  if (!held) return refused(t("onboarding_api.no_schedule"), 409);
  const key = firstIssueKey(held.local, held.times);
  const period = url.searchParams.get("period");
  if (!RUN_PERIODS.includes(period) || period !== key.period || url.searchParams.get("date") !== key.date) {
    return refused(t("onboarding_api.run_stale"), 400);
  }
  let state;
  try {
    state = await tenantState(t, db, null);
  } catch (error) {
    console.warn("first issue read failed:", String(error?.message ?? error));
    return refused(t("onboarding_api.unreadable"), 503);
  }
  if (state.made) return refused(t("onboarding_api.first_issue_made"), 409);
  if (state.sources === 0) return refused(t("onboarding_api.run_no_sources"), 409);
  const had = await runs();
  if (had.some((run) => LIVE_STATES.includes(run.state))) return refused(t("onboarding_api.run_live"), 409);
  await db.startFirstIssue({ tenant, ...key, origin: ONBOARDING_ORIGIN, after: had[0]?.id ?? 0, ownHosts });
  return json({ ok: true, started: true }, 202);
}

// `deps`: `path`, the wizard's page or one of its routes; `db`, the session's tenant's object
// (TenantDb), and `tenant`, its id; `registryRow()`, its registry row, whose schedule the
// first issue is dated by; `runs()`, the registry's runs of the tenant, newest first; `mail()`,
// whether its issues are mailed (hosted_issue_mail.js receivesIssueMail), asked by the first-issue route
// alone, and false when none is given; `formToken`, the
// session's form token, which every write must send back; `voteToken()`, the session's vote
// token for the page, or none; `pending`, whether the tenant's deletion is
// pending; `ownHosts`, this Worker's host names, which no feed may name; and `now()`.
export async function handleOnboarding(
  request,
  { path, db, tenant, registryRow, runs, mail = async () => false, formToken = null, voteToken = null, pending = false, ownHosts = [], now = () => new Date() },
) {
  const method = request.method === "HEAD" ? "GET" : request.method;
  const allowed = path === ONBOARDING_PAGE ? "GET" : ROUTES[path];
  if (method !== allowed) return json({ ok: false, error: `${path} takes ${allowed}` }, 405);
  const stored = await db.settings([OUTPUT_LANGUAGE]);
  const tag = catalogTag(stored?.[OUTPUT_LANGUAGE], Object.keys(CATALOGS));
  const t = translator(tag);
  if (pending) return refused(t("account.refused_pending"), 409, { reason: "deletion_pending" });
  if (path === ONBOARDING_PAGE) return servePage(request, tag, formToken, voteToken && request.method === "GET" ? await voteToken() : null);
  if (path === HEADLINES_API) return json({ headlines: HEADLINES.headlines });
  if (path === FEEDS_API) return feedsAnswer(t, db);
  if (path === FIRST_ISSUE_API) return firstIssue(t, db, await registryRow(), runs, now(), mail);
  // A same-origin fetch only, with the page's form token, as every settings write (ADR-0060).
  if (!sameOrigin(request)) return refused(refusalText(t, { reason: "cross_origin" }), STATUS.cross_origin, { reason: "cross_origin" });
  if (!formToken || !sameText(request.headers.get(FORM_TOKEN_HEADER) ?? "", formToken)) {
    return refused(refusalText(t, { reason: "form_token" }), STATUS.form_token, { reason: "form_token" });
  }
  const hosts = [...new Set([new URL(request.url).hostname, ...ownHosts].map((host) => host.toLowerCase()))];
  if (path === FEED_CHECK_API) return checkFeed(t, request, db, hosts);
  return startFirstIssue(t, request, { db, tenant, row: await registryRow(), runs, ownHosts: hosts, now: now() });
}
