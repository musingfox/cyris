// The hosted Worker's traffic over the last DAILY_DAYS UTC days, from Cloudflare's GraphQL
// Analytics, for the operator's dashboard (ADR-0082). Read-only, with a token of its own. No
// workerd-only imports: vitest runs this under Node.

import { DAILY_DAYS } from "./dashboard_window.js";

export const ANALYTICS_TOKEN = "CLOUDFLARE_ANALYTICS_TOKEN";

const GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql";

// How long the query may take before it is given up as unavailable, which leaves the dashboard
// its other panels.
// grade A: the dashboard waits on it with the registry's read; Cloudflare answers an analytics
// query in about a second, and an operator would sooner see "unavailable" than a page that hangs.
export const ANALYTICS_TIMEOUT_MS = 5_000;

// The most characters of a refusal's body that reach the page.
// grade A: enough for Cloudflare's one-line error message, and too few to carry a page of HTML.
const REASON_MAX = 160;

const DAY_MS = 86_400_000;

// One query, four aliases of the same dataset: the days' requests, exceptions and wall time; the
// days' requests that ended in a 5xx; the cron runs by outcome; and the whole window's requests and
// wall time, which has no dimension so its quantiles are the window's own. `datetime_leq` is now, so
// today is a partial day.
const QUERY = `query ($a: string!, $s: string!, $from: string!, $to: string!) {
  viewer {
    accounts(filter: {accountTag: $a}) {
      traffic: workersInvocationsAdaptive(limit: 100, filter: {scriptName: $s, eventType: "fetch", datetime_geq: $from, datetime_leq: $to}, orderBy: [date_ASC]) {
        dimensions { date }
        sum { requests errors }
        quantiles { wallTimeP50 wallTimeP95 wallTimeP99 }
      }
      errors5xx: workersInvocationsAdaptive(limit: 100, filter: {scriptName: $s, eventType: "fetch", httpResponseStatus_geq: 500, datetime_geq: $from, datetime_leq: $to}, orderBy: [date_ASC]) {
        dimensions { date }
        sum { requests }
      }
      cron: workersInvocationsAdaptive(limit: 100, filter: {scriptName: $s, eventType: "cron", datetime_geq: $from, datetime_leq: $to}) {
        dimensions { status }
        sum { requests }
      }
      window: workersInvocationsAdaptive(limit: 1, filter: {scriptName: $s, eventType: "fetch", datetime_geq: $from, datetime_leq: $to}) {
        sum { requests }
        quantiles { wallTimeP50 wallTimeP95 wallTimeP99 }
      }
    }
  }
}`;

// The cron status of a run that went well.
const CRON_OK = "success";

const unavailable = (reason) => ({ unavailable: reason });

async function within(ms, work) {
  const controller = new AbortController();
  let timer;
  const expired = new Promise((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new Error(`no answer within ${ms} ms`));
    }, ms);
  });
  try {
    return await Promise.race([work(controller.signal), expired]);
  } finally {
    clearTimeout(timer);
  }
}

// What a refusal says, from its body: a GraphQL or REST error's message, else the body's start.
function said(text, token) {
  let message = text;
  try {
    const found = JSON.parse(text)?.errors?.map((error) => error?.message).filter(Boolean);
    if (found?.length) message = found.join("; ");
  } catch {
    // Not JSON: its own text stands.
  }
  return message.replaceAll(token, "<token>").slice(0, REASON_MAX);
}

// A count or a quantile as Cloudflare gives it: a finite number, never negative. Anything else is
// a body this client does not understand, not a day with no traffic.
function number(value, what) {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) throw new Error(`the answer's ${what} is not a count`);
  return value;
}

const milliseconds = (microseconds, what) => number(microseconds, what) / 1000;

// A list the query asked for. Absent is not empty: it means the answer is not the one asked for.
function listed(account, alias) {
  if (!Array.isArray(account[alias])) throw new Error(`the answer has no ${alias} list`);
  return account[alias];
}

const dateOf = (row, alias) => {
  const date = row?.dimensions?.date;
  if (typeof date !== "string") throw new Error(`a ${alias} row has no date`);
  return date;
};

function shape(account, now) {
  const today = Math.floor(now.getTime() / DAY_MS) * DAY_MS;
  const dates = Array.from({ length: DAILY_DAYS }, (_, i) => new Date(today - (DAILY_DAYS - 1 - i) * DAY_MS).toISOString().slice(0, 10));
  const traffic = new Map();
  for (const row of listed(account, "traffic")) {
    traffic.set(dateOf(row, "traffic"), {
      requests: number(row.sum?.requests, "request count"),
      exceptions: number(row.sum?.errors, "exception count"),
      p50_ms: milliseconds(row.quantiles?.wallTimeP50, "wall time p50"),
      p95_ms: milliseconds(row.quantiles?.wallTimeP95, "wall time p95"),
      p99_ms: milliseconds(row.quantiles?.wallTimeP99, "wall time p99"),
    });
  }
  const errors5xx = new Map();
  for (const row of listed(account, "errors5xx")) errors5xx.set(dateOf(row, "errors5xx"), number(row.sum?.requests, "5xx count"));
  const empty = { requests: 0, exceptions: 0, p50_ms: null, p95_ms: null, p99_ms: null };
  const daily = dates.map((date) => {
    const { requests, exceptions, ...wall } = traffic.get(date) ?? empty;
    return { date, requests, errors_5xx: errors5xx.get(date) ?? 0, exceptions, ...wall };
  });
  let runs = 0;
  let failed = 0;
  for (const row of listed(account, "cron")) {
    const n = number(row.sum?.requests, "cron count");
    runs += n;
    if (row.dimensions?.status !== CRON_OK) failed += n;
  }
  const [row] = listed(account, "window");
  const window = row
    ? {
        requests: number(row.sum?.requests, "window request count"),
        p50_ms: milliseconds(row.quantiles?.wallTimeP50, "window wall time p50"),
        p95_ms: milliseconds(row.quantiles?.wallTimeP95, "window wall time p95"),
        p99_ms: milliseconds(row.quantiles?.wallTimeP99, "window wall time p99"),
      }
    : { requests: 0, p50_ms: null, p95_ms: null, p99_ms: null };
  return { daily, cron: { runs, failed }, window };
}

// `{ daily, cron, window }` or `{ unavailable }` with the reason. Never throws.
export async function workerTraffic({ accountId, token, scriptName, now, fetch }) {
  if (!token) return unavailable(`${ANALYTICS_TOKEN} is not set`);
  if (!accountId) return unavailable("the account id is not set");
  if (!scriptName) return unavailable("the Worker's script name is not set");
  const from = `${new Date(Math.floor(now.getTime() / DAY_MS) * DAY_MS - (DAILY_DAYS - 1) * DAY_MS).toISOString().slice(0, 10)}T00:00:00Z`;
  try {
    const { status, ok, text } = await within(ANALYTICS_TIMEOUT_MS, async (signal) => {
      const response = await fetch(GRAPHQL_URL, {
        method: "POST",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
        body: JSON.stringify({ query: QUERY, variables: { a: accountId, s: scriptName, from, to: now.toISOString() } }),
        signal,
      });
      // The body is read before the status decides, as a refusal's words say what is wrong.
      return { status: response.status, ok: response.ok, text: await response.text() };
    });
    if (!ok) return unavailable(`HTTP ${status}: ${said(text, token)}`);
    let body;
    try {
      body = JSON.parse(text);
    } catch {
      return unavailable("the answer was not JSON");
    }
    if (Array.isArray(body?.errors) && body.errors.length) return unavailable(`GraphQL: ${said(text, token)}`);
    const account = body?.data?.viewer?.accounts?.[0];
    if (!account) return unavailable("the answer named no account");
    return shape(account, now);
  } catch (error) {
    return unavailable(String(error?.message ?? error).replaceAll(token, "<token>").slice(0, REASON_MAX));
  }
}
