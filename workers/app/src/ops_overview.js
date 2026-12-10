// What the operator's dashboard charts (hosted_dashboard.js), read from the registry's own tables
// alone: the runs' health by UTC day, the reader counts and the AI cost by UTC month. No tenant's
// database is read. No workerd-only imports: tenant_registry.js and its tests run this under Node.

import { DAILY_DAYS } from "./dashboard_window.js";
import { FAILED } from "./run_queue.js";

// How many UTC months of AI cost the dashboard draws.
// grade A: half a year shows a trend; `spend_rollup` keeps every month, so a longer span costs
// nothing to add later.
export const COST_MONTHS = 6;

const DAY_MS = 86_400_000;
const stamp = (ms) => `${new Date(ms).toISOString().slice(0, 19)}+00:00`;
const seconds = (from, to) => (Date.parse(to) - Date.parse(from)) / 1000;

// The nearest-rank `percent` percentile of `values`, null for none.
function percentile(values, percent) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.ceil((percent / 100) * sorted.length) - 1];
}

// How many runs, how many failed, and the percentiles of the length of the ended ones and of the
// wait of every one, for `runs`, started ones.
function summary(runs) {
  const lengths = runs.filter((run) => run.ended_at).map((run) => seconds(run.started_at, run.ended_at));
  return {
    runs: runs.length,
    failed: runs.filter((run) => run.state === FAILED).length,
    seconds_p50: percentile(lengths, 50),
    seconds_p95: percentile(lengths, 95),
    wait_p50: percentile(
      runs.map((run) => seconds(run.queued_at, run.started_at)),
      50,
    ),
  };
}

// The last DAILY_DAYS UTC days ending with `now`'s, oldest first, one entry each with the runs that
// started that day, and `window`, the same figures over all of them. A run never started is in
// neither.
export function runHealth(sql, now) {
  const today = Math.floor(now.getTime() / DAY_MS) * DAY_MS;
  const dates = Array.from({ length: DAILY_DAYS }, (_, i) => new Date(today - (DAILY_DAYS - 1 - i) * DAY_MS).toISOString().slice(0, 10));
  const byDate = new Map(dates.map((date) => [date, []]));
  const rows = sql.exec("SELECT state, queued_at, started_at, ended_at FROM runs WHERE started_at >= ?", `${dates[0]}T00:00:00+00:00`).toArray();
  for (const row of rows) byDate.get(row.started_at.slice(0, 10))?.push(row);
  return {
    daily: dates.map((date) => ({ date, ...summary(byDate.get(date)) })),
    window: summary([...byDate.values()].flat()),
  };
}

// The reader counts: tenants by status, `members`, the distinct addresses holding a session that has
// not expired at `now` (a session lasts 14 days and is deleted at its expiry sweep and at sign-out,
// so this is who is signed in now, not who signed in lately), `pending_members` and the waitlist.
export function userCounts(sql, now) {
  const count = (query, ...bind) => sql.exec(query, ...bind).one().n;
  const nowStamp = stamp(now.getTime());
  return {
    tenants_by_status: Object.fromEntries(
      sql
        .exec("SELECT status, count(*) AS n FROM tenants GROUP BY status ORDER BY status")
        .toArray()
        .map((row) => [row.status, row.n]),
    ),
    readers: count("SELECT count(*) AS n FROM members"),
    live_sessions: count("SELECT count(DISTINCT email) AS n FROM sessions WHERE expires_at > ?", nowStamp),
    pending_invites: count("SELECT count(*) AS n FROM pending_members"),
    waitlist: count("SELECT count(*) AS n FROM waitlist"),
  };
}

// The last COST_MONTHS UTC months ending with `now`'s, oldest first, each with the AI cost summed
// over every tenant, zero for a month with no row.
export function monthlyCost(sql, now) {
  const months = Array.from({ length: COST_MONTHS }, (_, i) =>
    new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - (COST_MONTHS - 1 - i), 1)).toISOString().slice(0, 7),
  );
  const sums = new Map(
    sql
      .exec(
        "SELECT month, sum(cost_usd) AS cost_usd, sum(llm_usd) AS llm_usd, sum(embedding_usd) AS embedding_usd, sum(clef_usd) AS clef_usd " +
          "FROM spend_rollup WHERE month >= ? AND month <= ? GROUP BY month",
        months[0],
        months[months.length - 1],
      )
      .toArray()
      .map((row) => [row.month, row]),
  );
  return months.map((month) => {
    const { cost_usd = 0, llm_usd = 0, embedding_usd = 0, clef_usd = 0 } = sums.get(month) ?? {};
    return { month, cost_usd, llm_usd, embedding_usd, clef_usd };
  });
}
