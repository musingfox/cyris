// The MCP endpoint's search_articles (hosted_mcp.js, ADR-0086), which any token of the tenant may
// call: the articles of the reader's own published issues whose title, source or summary, or the
// topic heading or line above it, holds every word of a query, newest issue date first. The search
// runs in the tenant's object (tenant_search.js); this module holds the tool, its arguments and its
// answer.
// It reads the tenant's published issues, `stored_articles` for the published dates of the articles
// it answers, and, for the time zone, the registry's schedule, and nothing else: it wakes no
// container, calls no model and writes nothing, not even a `reading_views` row, since it answers no
// issue whole (ADR-0077). An argument it cannot take is a tool error, before any issue is read. No
// workerd-only imports: vitest runs this under Node.
//
// Every title, topic, source and summary is an outsider's, so the answer says so above them, and
// each is flattened as hosted_mcp_sources.js flattens a source's name, so none can start a line of
// its own.
// The keys are protocol identifiers, English whatever the reader's language, as get_digest's block's
// are (hosted_mcp_schedule.js).

import { flat } from "./hosted_mcp_sources.js";
import { answerZone, issueLabel, wallClock } from "./hosted_mcp_schedule.js";
import { issueRoute } from "./hosted_pages.js";
import { MAX_ISSUES_SEARCHED } from "./tenant_search.js";

export const SEARCH_TOOL = "search_articles";

// The longest query, in characters.
// grade A: far over a subject an agent searches for, far under the body cap (ADR-0086).
export const MAX_QUERY = 200;

// How many articles an answer holds when `limit` is left out, and the most it may ask for.
// grade A: ten fills one screen of an agent's context; fifty, each a title, sources, a summary and
// links, keeps an answer near 50 KB at its longest (ADR-0086).
export const DEFAULT_RESULTS = 10;
export const MAX_RESULTS = 50;

// The most characters of a bad argument an error repeats back.
// grade A: far over any key or date the tool takes, far under the body cap (ADR-0086).
const MAX_ECHO = 64;

const ARGUMENTS = ["query", "since", "until", "limit"];
const DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const NONE = "none";

const reply = (text, isError = false) => ({ content: [{ type: "text", text }], isError });

// Whether `value` is a YYYY-MM-DD date the calendar has.
function isDate(value) {
  const match = typeof value === "string" ? DATE.exec(value) : null;
  if (!match) return false;
  const day = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return day.toISOString().slice(0, 10) === value;
}

// search_articles, worded in `t`'s language.
export function searchTool(t) {
  return {
    name: SEARCH_TOOL,
    title: t("mcp.search_title"),
    description: t("mcp.search_description", { max: String(MAX_RESULTS) }),
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", minLength: 1, maxLength: MAX_QUERY, description: t("mcp.param_query", { max: String(MAX_QUERY) }) },
        since: { type: "string", format: "date", description: t("mcp.param_since") },
        until: { type: "string", format: "date", description: t("mcp.param_until") },
        limit: { type: "integer", minimum: 1, maximum: MAX_RESULTS, default: DEFAULT_RESULTS, description: t("mcp.param_limit", { max: String(MAX_RESULTS), default: String(DEFAULT_RESULTS) }) },
      },
      required: ["query"],
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  };
}

// The search `args` asks for, `{query, since, until, limit}`, or `{error}` naming the first argument
// that is wrong.
function asked(t, args) {
  const extra = Object.keys(args).find((name) => !ARGUMENTS.includes(name));
  if (extra !== undefined) return { error: t("mcp.search_refused_argument", { name: flat(extra.slice(0, MAX_ECHO)) }) };
  const query = typeof args.query === "string" ? args.query.trim() : "";
  if (query === "" || query.length > MAX_QUERY || !query.isWellFormed()) return { error: t("mcp.search_refused_query", { max: String(MAX_QUERY) }) };
  for (const name of ["since", "until"]) {
    if (args[name] !== undefined && !isDate(args[name])) {
      return { error: t("mcp.search_refused_date", { name, value: flat(String(args[name]).slice(0, MAX_ECHO)) }) };
    }
  }
  const since = args.since ?? null;
  const until = args.until ?? null;
  if (since !== null && until !== null && since > until) return { error: t("mcp.search_refused_range", { since, until }) };
  const limit = args.limit ?? DEFAULT_RESULTS;
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_RESULTS) return { error: t("mcp.search_refused_limit", { max: String(MAX_RESULTS) }) };
  return { query, since, until, limit };
}

// One article as the answer's lines: its title, then its topic and, for an article only its topic's
// line found, that line, then its sources, summary, links, published date, issue and the issue's
// page, each a key the line opens with.
function articleLines(article, { origin, zone }) {
  const route = issueRoute(article.issue.date, article.issue.period);
  const published = article.published_at === null ? null : new Date(article.published_at);
  const lines = [`- title: ${flat(article.title)}`];
  if (article.topic !== null) lines.push(`  topic: ${flat(article.topic)}`);
  if (article.topic_line !== null) lines.push(`  topic_line: ${flat(article.topic_line)}`);
  lines.push(`  source: ${article.sources.length ? flat(article.sources.join(", ")) : NONE}`);
  if (article.summary.trim()) lines.push(`  summary: ${flat(article.summary)}`);
  lines.push(`  link: ${article.links.length ? flat(article.links.join(" ")) : NONE}`);
  if (published && !Number.isNaN(published.getTime())) lines.push(`  published: ${wallClock(published, zone).date}`);
  lines.push(`  issue: ${issueLabel(article.issue, zone)}`, `  issue_url: ${route ? `${origin}${route}` : NONE}`);
  return lines;
}

// search_articles' answer, `{content, isError}`: a block of what was searched and found, with the
// `until` a next call goes on from, a line that says what follows is outside content, then each
// article, then what a next call should pass when the search stopped short. `deps`:
// `search(tenant, asked)`, the tenant's object's `searchArticles`; `schedule(tenant)`, the
// registry's schedule, for the zone its times are written in; `log`. A schedule that cannot be read
// leaves the times in UTC, as get_digest does; an object that cannot be read throws, for
// hosted_mcp.js to answer.
export async function callSearchTool(args, { tenant, t, origin, deps }) {
  const search = asked(t, args);
  if (search.error) return reply(search.error, true);
  let schedule = null;
  try {
    schedule = await deps.schedule(tenant);
  } catch (error) {
    deps.log("mcp search_articles schedule unreadable", { tenant, error: String(error?.message ?? error) });
  }
  const zone = answerZone(schedule);
  const found = await deps.search(tenant, search);
  deps.log("mcp search_articles", { tenant, results: found.articles.length, more: found.more, issues: found.searched, unreadable: found.unreadable });
  const lines = [
    `query: ${flat(search.query)}`,
    `since: ${search.since ?? NONE}`,
    `until: ${search.until ?? NONE}`,
    `time_zone: ${zone}`,
    `issues_searched: ${found.searched}`,
    `results: ${found.articles.length}`,
    `more_results: ${found.more ? "yes" : "no"}`,
    `older_unsearched: ${found.older ? "yes" : "no"}`,
    `next_until: ${found.until ?? NONE}`,
    "---",
  ];
  if (!found.articles.length) lines.push(t("mcp.search_none"));
  else lines.push(t("mcp.search_untrusted"), "", ...found.articles.flatMap((article) => articleLines(article, { origin, zone })));
  if (found.crowded) {
    const words = { date: found.crowded, limit: String(search.limit), max: String(MAX_RESULTS) };
    lines.push("", search.limit < MAX_RESULTS ? t("mcp.search_crowded", words) : t("mcp.search_crowded_max", words));
  }
  if (found.until !== null && found.crowded) {
    lines.push("", `${t("mcp.search_more_older")} ${t("mcp.search_next_older", { until: found.until, date: found.crowded })}`);
  } else if (found.until !== null) {
    const why = found.older ? t("mcp.search_older", { max: String(MAX_ISSUES_SEARCHED) }) : t("mcp.search_more");
    lines.push("", `${why} ${t("mcp.search_next", { until: found.until })}`);
  }
  return reply(lines.join("\n"));
}
