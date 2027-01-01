// What the operator's dashboard charts (hosted_dashboard.js), read from the registry's own tables
// alone: the runs' health by UTC day, the reader counts and the AI cost by UTC month. No tenant's
// database is read. No workerd-only imports: tenant_registry.js and its tests run this under Node.

import { DAILY_DAYS } from "./dashboard_window.js";
import { DONE, FAILED, registrySchedule } from "./run_queue.js";
import { HOSTED_TIMES, digestHourAt } from "./schedule.js";
import { ACTIVE } from "./tenant_status.js";

// How many UTC months of AI cost the dashboard draws.
// grade A: half a year shows a trend; `spend_rollup` keeps every month, so a longer span costs
// nothing to add later.
export const COST_MONTHS = 6;

// How long after a digest hour begins its issue may finish and still be on time.
// grade A: the product owner's decision of 2026-12-10, a grace for the queue's wait plus a typical
// run (196 to 378 seconds measured, run_queue.js RUN_LEASE_MS).
export const ON_TIME_TOLERANCE_MINUTES = 30;

// How many late or missing issues `onTime` lists.
// grade A: a screenful the operator reads at a glance; the counts above it say how many there are.
export const MISSES_SHOWN = 20;

// The spans `onTime` rates, by the name it answers them under.
// grade A: the week and the month the product owner reads the rate over (2026-12-10).
const ON_TIME_DAYS = { last_7: 7, last_30: 30 };

// The operator's test readers (ADR-0128), by `test_accounts` alone, never by an address's domain: the
// tenants their sign-ins made, deleted ones included, and their addresses. No figure here counts
// either (ADR-0129). The first leaves out the rows with no tenant yet, since `NOT IN` a list that
// holds a null matches nothing.
export const TEST_TENANT_IDS = "SELECT tenant_id FROM test_accounts WHERE tenant_id IS NOT NULL";
export const TEST_ADDRESSES = "SELECT email FROM test_accounts";

const DAY_MS = 86_400_000;
const HOUR_MS = 3_600_000;
const TOLERANCE_MS = ON_TIME_TOLERANCE_MINUTES * 60_000;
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
// neither, and so is a test tenant's.
export function runHealth(sql, now) {
  const today = Math.floor(now.getTime() / DAY_MS) * DAY_MS;
  const dates = Array.from({ length: DAILY_DAYS }, (_, i) => new Date(today - (DAILY_DAYS - 1 - i) * DAY_MS).toISOString().slice(0, 10));
  const byDate = new Map(dates.map((date) => [date, []]));
  const rows = sql
    .exec(
      `SELECT state, queued_at, started_at, ended_at FROM runs WHERE started_at >= ? AND tenant_id NOT IN (${TEST_TENANT_IDS})`,
      `${dates[0]}T00:00:00+00:00`,
    )
    .toArray();
  for (const row of rows) byDate.get(row.started_at.slice(0, 10))?.push(row);
  return {
    daily: dates.map((date) => ({ date, ...summary(byDate.get(date)) })),
    window: summary([...byDate.values()].flat()),
  };
}

// The reader counts: tenants by status, `members`, the distinct addresses holding a session that has
// not expired at `now` (a session lasts 14 days and is deleted at its expiry sweep and at sign-out,
// so this is who is signed in now, not who signed in lately), `pending_members` and the waitlist. No
// test tenant or test address is in any of them.
export function userCounts(sql, now) {
  const count = (query, ...bind) => sql.exec(query, ...bind).one().n;
  const nowStamp = stamp(now.getTime());
  return {
    tenants_by_status: Object.fromEntries(
      sql
        .exec(`SELECT status, count(*) AS n FROM tenants WHERE id NOT IN (${TEST_TENANT_IDS}) GROUP BY status ORDER BY status`)
        .toArray()
        .map((row) => [row.status, row.n]),
    ),
    readers: count(`SELECT count(*) AS n FROM members WHERE tenant_id NOT IN (${TEST_TENANT_IDS}) AND email NOT IN (${TEST_ADDRESSES})`),
    live_sessions: count(
      `SELECT count(DISTINCT email) AS n FROM sessions WHERE expires_at > ? AND tenant_id NOT IN (${TEST_TENANT_IDS}) AND email NOT IN (${TEST_ADDRESSES})`,
      nowStamp,
    ),
    pending_invites: count(`SELECT count(*) AS n FROM pending_members WHERE email NOT IN (${TEST_ADDRESSES})`),
    waitlist: count("SELECT count(*) AS n FROM waitlist"),
  };
}

// The last COST_MONTHS UTC months ending with `now`'s, oldest first, each with the AI cost summed
// over every tenant but the test ones, zero for a month with no row.
export function monthlyCost(sql, now) {
  const months = Array.from({ length: COST_MONTHS }, (_, i) =>
    new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - (COST_MONTHS - 1 - i), 1)).toISOString().slice(0, 7),
  );
  const sums = new Map(
    sql
      .exec(
        "SELECT month, sum(cost_usd) AS cost_usd, sum(llm_usd) AS llm_usd, sum(embedding_usd) AS embedding_usd, sum(clef_usd) AS clef_usd " +
          `FROM spend_rollup WHERE month >= ? AND month <= ? AND tenant_id NOT IN (${TEST_TENANT_IDS}) GROUP BY month`,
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

// Each digest hour of `schedule` that began from `from` on and whose grace period is over at `now`,
// as { date, period, start }: stepping back whole hours from `now` lands once in every hour, as the
// tick's catch-up does (schedule.js), and `digestHourAt` names the ones that are digest hours. An
// hour that comes twice where the clocks go back is its first. Throws RangeError on an unknown zone.
function dueIssues({ times, timeZone }, from, now) {
  const issues = new Map();
  for (let probe = now; probe >= from; probe -= HOUR_MS) {
    const hour = digestHourAt(new Date(probe), times, timeZone, HOSTED_TIMES);
    if (!hour) continue;
    const start = Date.parse(hour.since);
    if (start < from || start + TOLERANCE_MS > now) continue;
    const key = `${hour.period} ${hour.date}`;
    if (!issues.has(key) || issues.get(key).start > start) issues.set(key, { date: hour.date, period: hour.period, start });
  }
  return [...issues.values()];
}

// How well the last 30 days' issues came out on time, from the registry alone. The issues expected
// are every digest hour of every active tenant, no test one, with a reader and a schedule the tick can honour,
// by the tenant's current schedule on every day, from its registration on; an issue is made by its
// earliest-ended `done` run of any origin, and is on time when that ended within
// ON_TIME_TOLERANCE_MINUTES of the hour's start. `last_7` and `last_30` count the issues whose hour
// began in that span; the delays, in seconds from the hour's start to the run's end, are over all
// the issues made in 30 days; `misses` lists the late and the missing, newest first.
export function onTime(sql, now) {
  const nowMs = now.getTime();
  const longest = Math.max(...Object.values(ON_TIME_DAYS)) * DAY_MS;
  const made = new Map(
    sql
      .exec(
        "SELECT tenant_id, date, period, min(ended_at) AS ended_at FROM runs " +
          "WHERE state = ? AND ended_at IS NOT NULL AND date >= ? GROUP BY tenant_id, date, period",
        DONE,
        // A local date lies within a day of the UTC one.
        new Date(nowMs - longest - 2 * DAY_MS).toISOString().slice(0, 10),
      )
      .toArray()
      .map((run) => [`${run.tenant_id} ${run.period} ${run.date}`, Date.parse(run.ended_at)]),
  );
  const tenants = sql
    .exec(
      "SELECT id, digest_times, timezone, max_digest_times, created_at FROM tenants " +
        `WHERE status = ? AND id NOT IN (${TEST_TENANT_IDS}) ` +
        "AND EXISTS (SELECT 1 FROM members WHERE members.tenant_id = tenants.id) ORDER BY id",
      ACTIVE,
    )
    .toArray();
  const issues = [];
  // Tenants alike in hours and zone share one stepping back through the span.
  const due = new Map();
  for (const row of tenants) {
    const schedule = registrySchedule(row);
    if (!schedule) continue;
    try {
      const key = JSON.stringify(schedule);
      if (!due.has(key)) due.set(key, dueIssues(schedule, nowMs - longest, nowMs));
      const registered = Date.parse(row.created_at);
      for (const issue of due.get(key).filter((one) => one.start >= registered)) {
        const ended = made.get(`${row.id} ${issue.period} ${issue.date}`);
        issues.push({ tenant: row.id, ...issue, delay: ended === undefined ? null : (ended - issue.start) / 1000 });
      }
    } catch (error) {
      if (!(error instanceof RangeError)) throw error;
    }
  }
  const late = (issue) => issue.delay === null || issue.delay > TOLERANCE_MS / 1000;
  const within = (days) => {
    const inside = issues.filter((issue) => issue.start >= nowMs - days * DAY_MS);
    const onTimeCount = inside.filter((issue) => !late(issue)).length;
    return {
      expected: inside.length,
      on_time: onTimeCount,
      rate: inside.length ? onTimeCount / inside.length : null,
      missing: inside.filter((issue) => issue.delay === null).length,
    };
  };
  const delays = issues.filter((issue) => issue.delay !== null).map((issue) => issue.delay);
  return {
    tolerance_minutes: ON_TIME_TOLERANCE_MINUTES,
    ...Object.fromEntries(Object.entries(ON_TIME_DAYS).map(([name, days]) => [name, within(days)])),
    delay_p50_s: percentile(delays, 50),
    delay_p95_s: percentile(delays, 95),
    misses: issues
      .filter(late)
      .sort((a, b) => b.start - a.start || (a.tenant < b.tenant ? -1 : 1))
      .slice(0, MISSES_SHOWN)
      .map(({ tenant, date, period, start, delay }) => ({
        tenant,
        date,
        period,
        scheduled_at: stamp(start),
        state: delay === null ? "missing" : "late",
        delay_s: delay,
      })),
  };
}
