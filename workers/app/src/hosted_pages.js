// A hosted tenant's site: the pages its runs stored in its own Durable Object, served at the root
// of the reader host to a reader signed in to that tenant, the tenant the session names; no URL
// names a tenant (hosted_router.js). The run renders them in its container and writes them into
// the tenant's `hosted_pages` table (src/cyris/adapters/output/hosted_pages.py), under their file
// names; this module only reads them back, by the reader URL each is served at.
// docs/decisions/0029-a-hosted-tenants-pages-live-in-its-durable-object.md.
// No workerd-only imports: vitest runs this under Node.
//
//   /                          the tenant's latest issue
//   /<YYYYMMDD>-<n>            one issue, stored as /<YYYY-MM-DD>-<period>.html, n its period's
//                              fixed number (ISSUE_PERIODS)
//   /<YYYYMMDD>-<n>-raw        its raw page, stored as /<YYYY-MM-DD>-<period>-raw.html
//   /issues                    the archive, stored as /index.html
//   /favicon.svg               the site's icon
//   /interest                  the interest map the tenant's last run drew (ADR-0048); off for
//                              now, which the router answers as no page (INTEREST_MAP_ENABLED)

import LEGAL from "./hosted_legal.json";
import { sized } from "./router.js";

// An issue's reader URL, and its raw page's: the date without dashes, the period's number.
// `ReaderSiteLinks` in src/cyris/adapters/output/hosted_pages.py builds the run's links in the
// same shape; tests/test_hosted_config.py holds the two together.
// grade A: the reader URL's shape, the owner's (2026-11-23, ADR-0029).
export const ISSUE_ROUTE = /^\/(\d{4})(\d{2})(\d{2})-(\d)(-raw)?$/;

// Each issue number's run period, fixed: `ISSUE_NUMBERS` in src/cyris/adapters/output/hosted_pages.py
// reversed; tests/test_hosted_config.py holds them.
// grade A: the reader URL's shape, the owner's (2026-11-23, ADR-0029).
export const ISSUE_PERIODS = { 1: "morning", 2: "evening", 3: "third", 4: "fourth" };

const DAY_MS = 24 * 60 * 60 * 1000;

// The stored pages of every issue dated before the `exported_issue_days` UTC days ending on `now`'s
// date, that date and the days before it (hosted_legal.json, ADR-0066), as the `{where, params}` a
// dump of `hosted_pages` leaves out (sqlite_dump.js `leaveOut`): each issue's page and its raw
// page, by the date its file name starts with (`storedPath`). Its `digests` row is not left out,
// and a restored tenant's first run renders both pages again from it with that run's templates
// (run_digest.py `_republish_missing`). The archive, the icon, the interest map and any page of
// another shape are kept, whatever their age, and so is an issue dated after `now`, in a time zone
// ahead of UTC.
export function oldIssuePages(now) {
  const first = new Date(now.getTime() - (LEGAL.exported_issue_days - 1) * DAY_MS).toISOString().slice(0, 10);
  const endings = Object.values(ISSUE_PERIODS).flatMap((period) => [`-${period}.html`, `-${period}-raw.html`]);
  return {
    where:
      "path GLOB '/[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]-*' " +
      `AND substr(path, 12) IN (${endings.map(() => "?").join(", ")}) AND substr(path, 2, 10) < ?`,
    params: [...endings, first],
  };
}

// The archive's reader URL; the site's root is the latest issue. `ARCHIVE_PAGE` in
// src/cyris/adapters/output/hosted_pages.py; tests/test_hosted_config.py holds them.
export const ARCHIVE_PAGE = "/issues";
const ARCHIVE_FILE = "/index.html";

// The assets the site holds beside its pages, each served at its own name: the icon every page
// links (`ReaderSiteLinks.favicon`; tests/test_hosted_config.py holds them).
export const ASSET_PAGES = ["/favicon.svg"];

const LATEST = "/";

// The type each page is served as, by the extension of the path the Worker itself chose to read,
// as `CONTENT_TYPES` in src/cyris/adapters/output/hosted_pages.py writes them. The row's own
// `content_type` is never read: the run container can write any row of its own database, so a
// type taken from there could turn a page into whatever it named. A path of any other extension
// is a page the run never writes, and is answered as missing.
export const SERVED_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".svg": "image/svg+xml",
};

// Every page of a tenant's site, and the operator's copy of one, carries these
// (ADR-0033). The sandbox gives the page an opaque origin: its scripts still run, but as no
// origin at all, so they read no cookie and no other page of this host, a tenant's or the
// operator's, and every request they make is cross-site. The rest keeps what a script could
// still do small: no fetch, no form, no base, no frame, inline styles only, and fonts only from
// this Worker. Images are any https: a digest shows the feeds' own.
// grade A: the origin model: each tenant page gets no origin of its own, so its script reaches no
// cookie and no other page (ADR-0033).
export const SITE_POLICY = sitePolicy("'none'", "'none'");

// The tenant's interest map: a page its run writes beside its issues, as the run ends, and served
// as they are (ADR-0048). `INTEREST_PAGE` in src/cyris/adapters/output/hosted_pages.py, which
// stores it at `${INTEREST_PAGE}.html`; tests/test_hosted_config.py holds them.
export const INTEREST_PAGE = "/interest";

// Whether the map is served at all. Off, its path answers the fixed 404 without reading the
// tenant's site, so a map an earlier run wrote is unreadable even for a paused tenant whose next
// run, which takes the page down, never comes. `INTEREST_MAP_ENABLED` in
// src/cyris/adapters/output/html_digest.py is the same switch; turn both on together.
// tests/test_hosted_config.py holds them equal.
// grade A: the owner took the map down unfinished, to finish later (owner, 2026-11-30).
export const INTEREST_MAP_ENABLED = false;

// The stored path the reader URL `path` names: null for the latest issue, which is looked up, and
// undefined for a path that is no page of the site. Only these shapes are read, so no path a
// request names reaches any other row.
export function storedPath(path) {
  if (path === LATEST) return null;
  if (path === ARCHIVE_PAGE) return ARCHIVE_FILE;
  if (ASSET_PAGES.includes(path)) return path;
  if (path === INTEREST_PAGE) return `${INTEREST_PAGE}.html`;
  const issue = ISSUE_ROUTE.exec(path);
  if (!issue || !Object.hasOwn(ISSUE_PERIODS, issue[4])) return undefined;
  const [, year, month, day, number, raw = ""] = issue;
  return `/${year}-${month}-${day}-${ISSUE_PERIODS[number]}${raw}.html`;
}

// The reader URL of the issue stored for `date` (YYYY-MM-DD) and `period`, the inverse of
// `storedPath`: `/<YYYYMMDD>-<n>`. Null for a date or a period the site has no URL for.
export function issueRoute(date, period) {
  const number = Object.keys(ISSUE_PERIODS).find((n) => ISSUE_PERIODS[n] === period);
  return number && /^\d{4}-\d{2}-\d{2}$/.test(String(date)) ? `/${String(date).replaceAll("-", "")}-${number}` : null;
}

// Whether `path` is a page of a tenant's site, which the router hands this module.
export const isSitePath = (path) => storedPath(path) !== undefined;

// The routes a tenant's page may send to: the vote route (hosted_vote.js), which the vote buttons
// post to, and the reading route (hosted_read.js), which the page's reading report is beaconed to.
export const VOTE_PATH = "/api/vote";
export const READ_PATH = "/api/read";

// A page served to a signed-in reader may send to two URLs and no other: the vote route's own
// (ADR-0039) and the reading route's, on this Worker's origin. It also draws in this Worker's
// fonts, named by origin because the sandboxed page has none of its own. Everything else in the
// policy is unchanged.
export const votePolicy = (origin) =>
  sitePolicy(`${origin}${VOTE_PATH} ${origin}${READ_PATH}`, `${origin}/static/fonts/`);

function sitePolicy(connect, fonts) {
  return [
    "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox",
    "default-src 'none'",
    "script-src 'unsafe-inline'",
    "style-src 'unsafe-inline'",
    `font-src ${fonts}`,
    "img-src https: data:",
    `connect-src ${connect}`,
    "form-action 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}

// Behind a sign-in: never indexed, and a link out names no page of the site. Every answer of the
// hosted Worker carries them (`privateHeaders`), so a path a misconfiguration ever leaves open is
// still kept out of a search index.
// grade A: the origin model: each tenant page is given no origin of its own, so a script on it
// reaches no cookie and no other page of the host (ADR-0033).
export const PRIVATE_HEADERS = {
  "X-Robots-Tag": "noindex, nofollow",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
};

// `response` with the private headers set, and the rest of it as it was.
export function privateHeaders(response) {
  const headers = new Headers(response.headers);
  for (const [name, value] of Object.entries(PRIVATE_HEADERS)) headers.set(name, value);
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}

// `response` with the site's policy and the private headers set. Only a page served to a session,
// with its vote token, names a policy of its own. An answer that names no caching of its own, a
// refusal or a redirect, is kept by no cache at all.
export function siteHeaders(response) {
  const headers = new Headers(response.headers);
  if (!headers.has("Cache-Control")) headers.set("Cache-Control", "no-store");
  // A page served with its vote token already carries the policy that lets it vote (serveTenantPage).
  if (!headers.has("Content-Security-Policy")) headers.set("Content-Security-Policy", SITE_POLICY);
  for (const [name, value] of Object.entries(PRIVATE_HEADERS)) headers.set(name, value);
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}

// The type `path` is served as, or undefined for a path the site never serves.
const servedType = (path) => SERVED_TYPES[/\.[^./]*$/.exec(String(path))?.[0] ?? ""];

const isHtml = (contentType) => String(contentType).split(";")[0].trim().toLowerCase() === "text/html";

// The <meta> the page's vote buttons read their token from (_promote_script.html.j2).
export const VOTE_TOKEN_META = "cyris-vote-token";

// The <meta> the page's vote buttons read the votes cast on its stories from, {url: vote} as JSON
// (_promote_script.html.j2): the page is sandboxed, so it keeps none of its own (ADR-0130).
export const VOTES_META = "cyris-votes";

// The URLs each vote group of a page names, as digest.html.j2 and raw.html.j2 write them: `tojson`
// in a single-quoted attribute, which leaves no quote, & or < in it.
const VOTE_GROUP_URLS = /data-urls='([^']*)'/g;

// The votes on `?`, a JSON list of URLs: those a run has applied, then the ones still queued, oldest
// first, so the last one on a URL is the reader's latest.
const VOTES_SQL =
  "SELECT url, CASE state WHEN 'rejected' THEN 'down' ELSE 'up' END AS vote, 0 AS n FROM stored_articles " +
  "WHERE triaged_at IS NOT NULL AND url IN (SELECT value FROM json_each(?)) " +
  "UNION ALL SELECT url, vote, id AS n FROM hosted_votes WHERE url IN (SELECT value FROM json_each(?)) ORDER BY n";

// The <meta> of the votes the reader has cast on the stories of `html`, or "" for none. A read that
// fails is a page that shows no vote, never a page that fails.
async function votesMeta(db, html) {
  try {
    const urls = JSON.stringify([...html.matchAll(VOTE_GROUP_URLS)].flatMap(([, group]) => JSON.parse(group)));
    if (urls === "[]") return "";
    const { rows } = await db.query(VOTES_SQL, [urls, urls]);
    if (!rows.length) return "";
    const votes = JSON.stringify(Object.fromEntries(rows.map(({ url, vote }) => [url, vote])));
    return `<meta name="${VOTES_META}" content="${votes.replaceAll("&", "&amp;").replaceAll('"', "&quot;").replaceAll("<", "&lt;")}">`;
  } catch (error) {
    console.warn("votes not read for a page:", String(error?.message ?? error));
    return "";
  }
}

// The <meta> an issue page's reading script reads its view's id from (_reading_script.html.j2). A
// page served without a row for its view carries none, and its script does nothing.
export const VIEW_META = "cyris-view";

// The channel a row of `reading_views` has for an issue read as a page of the site.
export const PAGE_CHANNEL = "page";

const PAGE_SQL = "SELECT path, body FROM hosted_pages WHERE path = ?";

// The issues a reader's site shows: each issue in `digests` whose digest page the site holds, the
// most recently saved first (D1DigestStore.issues). An issue whose pages failed to store is not
// one of them. The MCP endpoint reads the same issues (TenantDb.digestIssue, ADR-0067).
export const PUBLISHED_ISSUES = "FROM digests d JOIN hosted_pages p ON p.path = '/' || d.date || '-' || d.period || '.html'";
export const NEWEST_SAVED_FIRST = "ORDER BY d.saved_at DESC, d.rowid DESC";

// The latest issue is the one the archive leads with, so the reader gets the newest page there is.
const LATEST_SQL = `SELECT p.path, p.body ${PUBLISHED_ISSUES} ${NEWEST_SAVED_FIRST} LIMIT 1`;

// The page the site's root serves, as its row: path and body; undefined for none.
export const latestPage = async (db) => (await db.query(LATEST_SQL, [])).rows[0];

// A page's SHA-256 as hex, over its UTF-8 bytes: what the runbook's check compares the page it
// fetched with (scripts/hosted_check.py).
export async function sha256Hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

// The most rows of channel `page` a tenant's `reading_views` takes in one UTC day. A reader's cookie
// reloading an issue page again and again would otherwise grow the table without end, and the
// tenant's backup and export (MAX_DUMP_BYTES) would one day exceed their bound; past the cap a page
// is served as before, with no `cyris-view`, and so reports nothing.
// grade A: rows live and die with the account and are never pruned, and the dump is bounded
// (MAX_DUMP_BYTES, 32 MiB less 64 KiB, compressed; about 40 to 60 bytes a row measured on random-id
// rows, 64 taken). The two channels summed, a tenant takes at most this many of `page` and, reading
// its latest issue, 2 of `mcp` (tenant_reads.js) a day, 52: ten years of that are about 190
// thousand rows, about 12 MB compressed, over a third of the bound. 50 openings is well above a
// reader's day, which is one or two issues, a few times each.
export const MAX_PAGE_VIEWS_PER_DAY = 50;

// The row a view of the issue `path` names is written from: its `digests` row, so the date, the
// period and the save the reader saw are the issue's own (a rerun overwrites `saved_at`). One
// statement, so a path no `digests` row names writes nothing; `changes` says whether it did. The
// day's cap is judged in this same statement, over the rows of the channel opened from the day's
// first instant to the next day's, so two openings at once cannot both take the last place.
const OPEN_SQL =
  "INSERT INTO reading_views (id, channel, issue_date, issue_period, issue_saved_at, opened_at, updated_at) " +
  "SELECT ?, ?, d.date, d.period, d.saved_at, ?, ? FROM digests d WHERE d.date = ? AND d.period = ? " +
  "AND (SELECT count(*) FROM reading_views v WHERE v.channel = ? AND v.opened_at >= ? AND v.opened_at < ?) < ?";

// The UTC day `at`, an ISO instant, falls in, and the day after it, as the dates the day's rows
// are bounded by: "2026-12-08T10:00:00.000Z" sorts between "2026-12-08" and "2026-12-09".
export function dayBounds(at) {
  const day = at.slice(0, 10);
  return [day, new Date(Date.parse(`${day}T00:00:00Z`) + 24 * 60 * 60 * 1000).toISOString().slice(0, 10)];
}

// The date and the period of an issue's stored path, "/2026-11-18-morning.html"; the raw page's,
// which ends `-raw.html`, is none.
const ISSUE_FILE = /^\/(\d{4}-\d{2}-\d{2})-([a-z]+)\.html$/;

// Whether the reader URL `rest` is an issue's own page: the latest issue, or one by its URL, and
// not its raw page.
const isIssuePage = (rest) => rest === LATEST || (ISSUE_ROUTE.test(rest) && !ISSUE_ROUTE.exec(rest)[5]);

// A random value no reader can guess: 128 bits, hex.
function newViewId() {
  return [...crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

// Records that a reader opened the issue stored at `path`, and answers the new row's id, or null.
// A record that fails, for want of the table in a tenant not migrated yet or for any other reason,
// is a page with no record, never a page that fails: the reader's page is what they came for.
async function recordOpen(db, path, now) {
  const issue = ISSUE_FILE.exec(path);
  if (!issue) return null;
  try {
    const id = newViewId();
    const at = now().toISOString();
    const [from, until] = dayBounds(at);
    const { changes } = await db.query(OPEN_SQL, [
      id, PAGE_CHANNEL, at, at, issue[1], issue[2], PAGE_CHANNEL, from, until, MAX_PAGE_VIEWS_PER_DAY,
    ]);
    return changes === 1 ? id : null;
  } catch (error) {
    console.warn("reading view not recorded:", String(error?.message ?? error));
    return null;
  }
}

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

// Answers a request for one page of a tenant's site. `rest` is the reader URL's path (`storedPath`),
// the caller has checked the sign-in and taken the tenant from it, and `db` is that tenant's
// object alone, so no path here can reach another tenant's pages. `deps`: typeScale
// (type_scale.js, this tenant's own) and injectStyle, as router.js takes them, and theme (theme.js,
// this tenant's own) and markTheme, which names it on the page a reader is served (ADR-0114): the
// page is sandboxed, so it keeps no theme of its own. `voteToken`, from a reader's session, is a
// function answering the token this page's votes carry (hosted_vote.js), or null; with it, an HTML page
// is served with the token in a <meta>, the votes already cast on its stories in another, and a policy
// that lets it post its votes and its reading report. The operator's
// copy of a page is read with none. A signed-in reader's GET of an issue page, the latest or one by
// its URL, also writes the row of that reading (`recordOpen`) and carries its id in a <meta>, unless
// the tenant's day already holds MAX_PAGE_VIEWS_PER_DAY of them, when the page has none; the
// archive, the raw page, the interest map, a HEAD and the operator's copy write none. `deps.now`,
// the clock, is the Worker's own by default.
export async function serveTenantPage(request, { tenant, rest, db, deps, voteToken }) {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return json({ error: "a page takes GET or HEAD" }, 405);
  }
  const path = storedPath(rest);
  let row;
  try {
    if (path === null) row = await latestPage(db);
    else if (path !== undefined) row = (await db.query(PAGE_SQL, [path])).rows[0];
  } catch (error) {
    const message = String(error?.message ?? error);
    // A tenant not seeded yet has neither table; that is a site with no page, not a failure.
    if (/no such table/.test(message)) row = undefined;
    else {
      console.warn(`page read failed for tenant ${tenant}:`, message);
      return json({ error: `could not read ${tenant}'s pages; try again` }, 503);
    }
  }
  const contentType = row && servedType(row.path);
  if (!contentType) {
    return json({ error: path === null ? "no issue yet" : "no such page" }, 404);
  }

  const headers = {
    "Content-Type": contentType,
    // Kept by no cache, the browser's included: every URL serves whichever tenant the session
    // names (ADR-0029), so a copy kept for one session is never another's page, and a page
    // carries that session's vote token. No validators either, so the type size (ADR-0013) never
    // meets a revalidated older size.
    "Cache-Control": "no-store",
  };
  const token = voteToken && request.method === "GET" && isHtml(contentType) ? await voteToken() : null;
  if (token) headers["Content-Security-Policy"] = votePolicy(new URL(request.url).origin);
  // Only a page served with a vote token is a reader's, and only the latest issue and one by its
  // URL are issue pages (the archive, the raw page and the icon have none to name).
  const view = token && isIssuePage(rest) ? await recordOpen(db, row.path, deps.now ?? (() => new Date())) : null;
  const page = new Response(request.method === "HEAD" ? null : row.body, { status: 200, headers });
  const sizedPage = await sized(page, await deps.typeScale.current(), deps);
  if (!token) return sizedPage;
  const themed = deps.markTheme(sizedPage, await deps.theme.current());
  const viewMeta = view ? `<meta name="${VIEW_META}" content="${view}">` : "";
  return deps.injectStyle(themed, `<meta name="${VOTE_TOKEN_META}" content="${token}">${await votesMeta(db, row.body)}${viewMeta}`);
}
