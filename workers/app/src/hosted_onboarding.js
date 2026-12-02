// The onboarding wizard on the hosted Worker (ADR-0064): the page TriageServer renders from
// onboarding.html.j2, built per catalog without the steps whose keys the operator holds
// (scripts/build_shared_settings.py), and the routes it calls that the settings page's do not
// answer, over the session's tenant's own object. Its settings, schedule and sources steps write
// through the settings page's routes (hosted_shared_settings.js). No workerd-only imports: vitest
// runs this under Node.
//
//   GET  /onboarding                    the wizard, in the catalog the tenant's output language reaches
//   GET  /api/onboarding/headlines      the opening's sample headlines
//   GET  /api/onboarding/feeds          the catalog and its topics, while the tenant has no source
//   POST /api/onboarding/feed-check     {url, taken}: a feed the catalog lacks, checked and named,
//                                       while the tenant has no issue yet
//   GET  /api/onboarding/first-issue    the first issue's key, and the newest run to wait on
//   POST /run?period=P&date=D           the first issue, queued in the registry, while the tenant has none
//
// The router has checked the session (hosted_router.js); the tenant is the session's, and no
// path, body or header names one (ADR-0029). Every write carries the form token the page was
// served with (ADR-0060). While the tenant's deletion is pending, every route is refused
// (ADR-0061). Every string a reader sees is a catalog key (ADR-0027).

import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json";
import HEADLINES from "../../../src/cyris/onboarding_headlines.json";
import BUILT from "./shared_settings.build.json";
import { VOTE_TOKEN_META } from "./hosted_pages.js";
import { CATALOGS, STATUS, bodyOf, refusalText, translator } from "./hosted_settings.js";
import { catalogTag, urlRefusal } from "./hosted_settings_rules.js";
import { sharedPagePolicy } from "./hosted_shared_settings.js";
import { FORM_TOKEN_HEADER, FORM_TOKEN_META, sameOrigin, sameText } from "./hosted_session.js";
import { RUN_PERIODS, dayBefore, dayIn } from "./router.js";
import { registrySchedule } from "./run_queue.js";
import { HOSTED_TIMES, PERIODS, digestHours } from "./schedule.js";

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

// The tenant's local date and hour at `now`, in `timeZone`. Throws RangeError on an unknown zone.
function localNow(timeZone, now) {
  const hour = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", hourCycle: "h23" }).format(now);
  return { date: dayIn(timeZone, now), hour: Number(hour) };
}

// The first issue's key: the issue a run started at `local` ({date, hour}) can take without a tick
// later that day storing over it, as ADR-0020 dates the wizard's first issue (`first_issue_key` in
// src/cyris/service_layer/schedule.py), for the one or two hours a hosted tenant holds: the period
// of the latest of today's hours that has begun, or, before the first of them, yesterday's last
// period. With one hour that is today's morning once the hour has begun, else yesterday's, so each
// date keeps one issue (ADR-0042, ADR-0064). Null for hours no tick could keep.
export function firstIssueKey(local, times) {
  const hours = digestHours(times, HOSTED_TIMES);
  if (!hours) return null;
  const begun = hours.filter((hour) => hour <= local.hour).length;
  if (begun) return { date: local.date, period: PERIODS[begun - 1] };
  return { date: dayBefore(local.date), period: PERIODS[hours.length - 1] };
}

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
// and its topics, labelled in the tenant's words, only while the tenant waits for onboarding. Once
// it has a source, more are added one at a time on the settings page.
function feedsAnswer(t, listed) {
  const awaiting = awaitingOnboarding(listed);
  return json({
    awaiting,
    topics: awaiting ? FEED_CATALOG.topics.map(({ id }) => ({ id, label: t(`onboarding_topic.${id}`) })) : [],
    feeds: awaiting ? FEED_CATALOG.feeds : [],
  });
}

// One address as a key two spellings of it share: the URL's own form, its host in lower case and
// a trailing slash dropped; null for what is not one.
function addressKey(raw) {
  try {
    const url = new URL(String(raw).trim());
    return `${url.protocol}//${url.host.toLowerCase()}${url.pathname.replace(/\/$/, "")}${url.search}`;
  } catch {
    return null;
  }
}

// `host`, made distinct from every name in `taken`, as `unique_name` in feed_check.py makes a
// feed's: a name is a source's key, so a second source under one name would replace the first.
function distinctName(host, taken) {
  const used = new Set(taken.map((name) => String(name).toLowerCase()));
  if (!used.has(host)) return host;
  let n = 2;
  while (used.has(`${host} ${n}`)) n += 1;
  return `${host} ${n}`;
}

// `POST /api/onboarding/feed-check` in TriageServer's shape (`_handle_post_feed_check`): a feed the
// catalog lacks, held to the rules the settings page's Sources tab saves one by
// (hosted_settings_rules.js `urlRefusal`), and named by its host apart from every name the page
// lists in `taken` and the tenant holds. Nothing is fetched: a hosted save fetches no feed
// (ADR-0040), and the votes step's poll is what reads it first (ADR-0064). Writes nothing.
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
// or any issue, is stored, how many sources it reads from, and its newest run that was not a
// preview, as `D1RunLog.newest` answers it (src/cyris/adapters/store/runs.py).
async function tenantState(db, key) {
  const rows = async (sql, params = []) => (await db.query(sql, params)).rows;
  const [issue] = key ? await rows("SELECT 1 AS held FROM digests WHERE date = ? AND period = ?", [key.date, key.period]) : [];
  const [{ n: issues }] = await rows("SELECT count(*) AS n FROM digests");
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
    run = { ...row, digest_url: said.digest_url ?? null, error: said.error ?? null, failed_sources: said.failed_sources ?? [] };
  }
  return { published: Boolean(issue), issues, sources: reading((await db.sourceList()) ?? []), run };
}

// The tenant's schedule from the registry, its hours and its local time now, or null when it holds
// none the tick could keep.
function scheduleNow(row, now) {
  const schedule = registrySchedule(row);
  const hours = schedule && digestHours(schedule.times, HOSTED_TIMES);
  if (!hours) return null;
  try {
    return { ...schedule, hours, local: localNow(schedule.timeZone, now) };
  } catch {
    return null;
  }
}

// `GET /api/onboarding/first-issue` in TriageServer's shape (`_handle_get_first_issue`): the key the
// first issue takes now, today's date in the tenant's zone, whether that issue is stored, how many
// sources the tenant reads, its zone and hours, the registry's, and its newest run, which the page
// tells the run it starts from by id.
async function firstIssue(t, db, row, now) {
  const held = scheduleNow(row, now);
  if (!held) return refused(t("onboarding_api.no_schedule"), 409);
  const key = firstIssueKey(held.local, held.times);
  let state;
  try {
    state = await tenantState(db, key);
  } catch (error) {
    console.warn("first issue read failed:", String(error?.message ?? error));
    return refused(t("onboarding_api.unreadable"), 503);
  }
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
  });
}

// Each refusal of the registry's run queue (run_queue.js `queueRun`), in the reader's words, and the
// status it is answered with; one literal key each, so tests/test_catalog_coverage.py reads them.
const RUN_REFUSALS = {
  live: [(t) => t("onboarding_api.run_live"), 409],
  cap: [(t) => t("onboarding_api.run_cap"), 429],
  inactive: [(t) => t("onboarding_api.run_inactive"), 409],
};

// `POST /run?period=&date=`, the wizard's start of the first issue: a run the registry queues
// (ADR-0032) with ONBOARDING_ORIGIN, held to the tenant's daily cap and its AI allowance as any is.
// Only the key the first-issue step names now is taken, so a page left open past an hour is told
// to reload rather than start another issue; and only while the tenant has no issue and reads from
// a source: once its first issue is stored, its runs are its tick's (ADR-0064).
async function startFirstIssue(t, request, db, row, queueRun, now) {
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
    state = await tenantState(db, null);
  } catch (error) {
    console.warn("first issue read failed:", String(error?.message ?? error));
    return refused(t("onboarding_api.unreadable"), 503);
  }
  if (state.issues > 0) return refused(t("onboarding_api.first_issue_made"), 409);
  if (state.sources === 0) return refused(t("onboarding_api.run_no_sources"), 409);
  const answer = await queueRun({ ...key, origin: ONBOARDING_ORIGIN });
  if (answer.refused) {
    const [words, status] = RUN_REFUSALS[answer.code] ?? RUN_REFUSALS.live;
    return refused(words(t), status);
  }
  return json({ ok: true, started: true, queued: answer.queued }, 202);
}

// `deps`: `path`, the wizard's page or one of its routes; `db`, the session's tenant's object
// (TenantDb: settings, sourceList, query); `registryRow()`, its registry row, whose schedule the
// first issue is dated by; `queueRun({period, date, origin})`, the registry's `queueRun` for the
// tenant; `formToken`, the session's form token, which every write must send back; `voteToken()`,
// the session's vote token for the page, or none; `pending`, whether the tenant's deletion is
// pending; `ownHosts`, this Worker's host names, which no feed may name; and `now()`.
export async function handleOnboarding(
  request,
  { path, db, registryRow, queueRun, formToken = null, voteToken = null, pending = false, ownHosts = [], now = () => new Date() },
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
  if (path === FEEDS_API) return feedsAnswer(t, await db.sourceList());
  if (path === FIRST_ISSUE_API) return firstIssue(t, db, await registryRow(), now());
  // A same-origin fetch only, with the page's form token, as every settings write (ADR-0060).
  if (!sameOrigin(request)) return refused(refusalText(t, { reason: "cross_origin" }), STATUS.cross_origin, { reason: "cross_origin" });
  if (!formToken || !sameText(request.headers.get(FORM_TOKEN_HEADER) ?? "", formToken)) {
    return refused(refusalText(t, { reason: "form_token" }), STATUS.form_token, { reason: "form_token" });
  }
  if (path === FEED_CHECK_API) {
    const hosts = [...new Set([new URL(request.url).hostname, ...ownHosts].map((host) => host.toLowerCase()))];
    return checkFeed(t, request, db, hosts);
  }
  return startFirstIssue(t, request, db, await registryRow(), queueRun, now());
}
