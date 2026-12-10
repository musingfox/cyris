// The search of a hosted tenant's past issues that the MCP endpoint's search_articles answers
// (hosted_mcp_search.js, ADR-0086), run in the tenant's own Durable Object so that no issue leaves
// it whole. It only reads.
//
// What is searched is what the reader's archive shows: the issues of PUBLISHED_ISSUES
// (hosted_pages.js), each split into its articles as the issue's page splits it (`layers`,
// hosted_digest_text.js). `stored_articles` decides nothing here: its `digest_date` is also set on an
// article the run rejected, and on a vote. It is read only for the published date of an article
// found. No workerd-only imports: vitest runs this under Node.
//
// Issues are read by date, newest first, and a date is read whole or not at all, so a search that
// stops, at its limit or at MAX_ISSUES_SEARCHED, goes on exactly from an `until` it names: the date
// none of whose issues were answered. A date holds one issue of each period (ISSUE_PERIODS).

import { itemLink, layers } from "./hosted_digest_text.js";
import { ISSUE_PERIODS, PUBLISHED_ISSUES } from "./hosted_pages.js";

// The most issues one search reads. Each is parsed and dropped before the next is read, so memory
// holds one issue; the bound is on what a call reads and the time it takes.
// grade A: a month of issues at two a day is at most 62, so "this month" is one call. Measured at
// the hosted maximum of 400 articles an issue, 200 issues were about 75 MB read and 0.5 s of CPU a
// call on a laptop, under the object's 30 s limit; 100 halves that, and a search past it goes on
// exactly by `until` (ADR-0086).
export const MAX_ISSUES_SEARCHED = 100;

const PERIODS = Object.keys(ISSUE_PERIODS).length;
const BY_DATE = "ORDER BY d.date DESC, d.saved_at DESC, d.rowid DESC";

// The bounds of a date range a search leaves open: every `digests.date` sorts between them.
const EARLIEST = "";
const LATEST = "9999-12-31";

// `text` as the search compares it: NFKC, so a full-width letter or a composed accent is its plain
// form, then lower-, upper- and lower-cased, so Ä finds ä, and ß, SS and ẞ find one another.
export const fold = (text) => String(text ?? "").normalize("NFKC").toLowerCase().toUpperCase().toLowerCase();

const isWeb = (url) => /^https?:\/\//.test(url);
const strings = (list) => (Array.isArray(list) ? list.filter((value) => typeof value === "string") : []);

// The issue's articles in the page's order, Tracking, Stories, Topics and Glance, each `{item,
// topic}`: one item, a story, a topic's member or a row, and the lines the page shows above it, a
// tracked topic's heading or a news topic's heading and line, or null. A merged item is one article
// with all its links.
export function issueArticles(content) {
  const { pebbles, sand, water, tracking } = layers(content);
  const under = (topic, items) => (Array.isArray(items) ? items : []).map((item) => ({ item, topic }));
  return [
    ...tracking.flatMap((topic) => under({ heading: topic?.heading, line: "" }, topic?.items)),
    ...under(null, pebbles),
    ...sand.flatMap((topic) => under({ heading: topic.heading, line: topic.line }, topic.members)),
    ...under(null, water),
  ].filter(({ item }) => item !== null && typeof item === "object");
}

// The articles of `content` whose title, source or summary, or the topic heading or line above it,
// holds every one of `terms`, folded. One that shares a link with an article already found in the
// issue is the same article and is left out. A topic with no heading is none; an article its own
// fields do not find carries its topic's line, so its answer holds what the query found.
function found(content, terms) {
  const seen = new Set();
  const out = [];
  for (const { item, topic } of issueArticles(content)) {
    const urls = [...strings(item.ref_urls), ...strings(item.urls)];
    if (urls.some((url) => seen.has(url))) continue;
    const sources = [...new Set(strings(item.sources))];
    const own = fold([item.title, ...sources, item.summary].join("\n"));
    const text = fold([own, topic?.heading, topic?.line].join("\n"));
    if (!terms.every((term) => text.includes(term))) continue;
    const heading = String(topic?.heading ?? "").trim() ? String(topic.heading) : null;
    const line = String(topic?.line ?? "").trim() && !terms.every((term) => own.includes(term)) ? String(topic.line) : null;
    for (const url of urls) seen.add(url);
    const first = itemLink(item);
    out.push({
      title: String(item.title ?? ""),
      sources,
      summary: String(item.summary ?? ""),
      topic: heading,
      topic_line: line,
      links: [...new Set([first, ...urls.filter(isWeb)].filter(Boolean))],
      store_urls: strings(item.urls),
    });
  }
  return out;
}

// `issues`, newest date first, as one `{date, issues}` a date.
function byDate(issues) {
  const dates = [];
  for (const issue of issues) {
    if (dates.at(-1)?.date === issue.date) dates.at(-1).issues.push(issue);
    else dates.push({ date: issue.date, issues: [issue] });
  }
  return dates;
}

// The articles of one issue that match `terms`, each with the issue's keys, or null when its
// content is not JSON.
function issueMatches(sql, issue, terms) {
  const [row] = sql.exec("SELECT content FROM digests WHERE date = ? AND period = ?", issue.date, issue.period).toArray();
  let content;
  try {
    content = JSON.parse(row.content);
  } catch {
    content = null;
  }
  if (content === null || typeof content !== "object") return null;
  const keys = { date: issue.date, period: issue.period, saved_at: issue.saved_at };
  return found(content, terms).map((article) => ({ ...article, issue: keys }));
}

// The articles of the tenant's published issues dated `since` to `until` (YYYY-MM-DD, either null
// for open) that match every term of `query`, at most `limit`: newest date first, a date's issues
// newest saved first, and the page's order within an issue. `{articles, searched, unreadable, more,
// older, crowded, until}`:
// * each article `{title, sources, summary, topic, topic_line, links, published_at, issue: {date,
//   period, saved_at}}`, `published_at` the `stored_articles` one of its first store URL that table
//   holds, else null;
// * `searched`, the issues read, and `unreadable`, those of them whose content is not JSON;
// * `more`, that more articles match than were answered, and `older`, that MAX_ISSUES_SEARCHED left
//   older issues of the range unread;
// * `crowded`, the date whose own matches outnumber `limit`, of which the first `limit` are
//   answered, else null;
// * `until`, the date a next call passes, with the same query and `since`, to go on with no article
//   repeated and none skipped but the rest of `crowded`, which only a narrower query or a higher
//   `limit` reaches; null when no older issue is left.
export function searchIssues(sql, { query, since = null, until = null, limit }) {
  const terms = fold(query).split(/\s+/).filter(Boolean);
  // Enough rows that the date MAX_ISSUES_SEARCHED reaches into is seen whole, and the date after it.
  const issues = sql
    .exec(`SELECT d.date, d.period, d.saved_at ${PUBLISHED_ISSUES} WHERE d.date >= ? AND d.date <= ? ${BY_DATE} LIMIT ?`, since ?? EARLIEST, until ?? LATEST, MAX_ISSUES_SEARCHED + PERIODS)
    .toArray();
  const dates = byDate(issues);
  const answered = [];
  let searched = 0;
  let unreadable = 0;
  let stop = { more: false, older: false, crowded: null, until: null };
  for (const [index, { date, issues: day }] of dates.entries()) {
    if (searched + day.length > MAX_ISSUES_SEARCHED) {
      stop = { ...stop, older: true, until: date };
      break;
    }
    const matches = [];
    for (const issue of day) {
      searched++;
      const read = issueMatches(sql, issue, terms);
      if (read === null) unreadable++;
      else matches.push(...read);
    }
    if (answered.length + matches.length <= limit) {
      answered.push(...matches);
      continue;
    }
    if (answered.length) stop = { ...stop, more: true, until: date };
    else {
      answered.push(...matches.slice(0, limit));
      stop = { ...stop, more: true, crowded: date, until: dates[index + 1]?.date ?? null };
    }
    break;
  }
  const stored = sql.exec("SELECT 1 AS found FROM sqlite_master WHERE type = 'table' AND name = 'stored_articles'").toArray().length > 0;
  const published = (urls) => {
    for (const url of stored ? urls : []) {
      const [row] = sql.exec("SELECT published_at FROM stored_articles WHERE url = ?", url).toArray();
      if (row) return row.published_at;
    }
    return null;
  };
  return {
    articles: answered.map(({ store_urls, ...article }) => ({ ...article, published_at: published(store_urls) })),
    searched,
    unreadable,
    ...stop,
  };
}
