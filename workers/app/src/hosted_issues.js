// The hosted Worker's daily check that each tenant's issues came out: once a day, from the hourly
// tick, every active tenant that is run for (a reader, a schedule, a source) whose digest hour of
// the day before has passed its catch-up and holds no ok run of its period is told to the operator
// through alertOperator, one alert per tenant naming each issue missing. Reads each tenant's own
// `digest_runs`, as the tick's catch-up does (schedule.js `planTick`), so a run the queue failed
// and one it never queued look the same. A test reader's tenant is not checked: the tick runs none
// (ADR-0129). docs/decisions/0070-the-hosted-tick-alerts-the-operator-on-failure-and-checks-each-day-that-issues-came-out.md.

import { alertOperator, workerAlert } from "./hosted_alerts.js";
import WORDING from "./hosted_alerts.json";
import { COUNTED_SOURCES } from "./hosted_settings_rules.js";
import { registrySchedule } from "./run_queue.js";
import { HOSTED_TIMES, PERIODS, settledDigestHours } from "./schedule.js";
import { tenantRows } from "./tenant_db.js";
import { tenantRegistry } from "./tenant_registry.js";
import { ACTIVE } from "./tenant_status.js";

// The UTC hour of the tick that checks: one a day, so a tenant is told of its missing issues once
// a day. Inside the hours the backup keeps clear of every default digest hour (hosted_backup.js
// `backupHours`), where an alert lands in East Asia's afternoon.
// grade A: one check a day from the hourly cron, at an hour no default digest hour falls in
// (ADR-0070).
export const ISSUE_CHECK_HOUR_UTC = 6;

export const issueCheckDue = (now) => now.getUTCHours() === ISSUE_CHECK_HOUR_UTC;

// The issues of `row`'s tenant that were due and have no ok, non-dry run, as "<date> <period>"
// lines, with a line saying so when its runs could not be read. Empty for a tenant nothing was
// due for or that no run is made for.
async function missingIssues(env, row, now) {
  const schedule = registrySchedule(row);
  if (!row.readers || !schedule) return [];
  // An hour from before the tenant existed was no one's to run.
  const due = settledDigestHours(now, schedule.times, schedule.timeZone, HOSTED_TIMES).filter((hour) => hour.since > row.created_at);
  if (!due.length) return [];
  const read = tenantRows(env, row.id);
  const counted = await read(COUNTED_SOURCES, [], "sources");
  if (counted?.[0]?.n === 0) return [];
  const runs = await read(
    "SELECT period, status, dry_run, finished_at FROM digest_runs WHERE finished_at >= ?",
    [due[due.length - 1].since],
    "digest_runs",
  );
  // The hour's issue has its own period, or a later one when the hour was moved (schedule.js
  // `issuePeriod`), which is told from the next hour's by when its run ended.
  const missing = due.filter(
    ({ period, since, next, until }) =>
      !runs?.some(
        (run) =>
          run.status === "ok" &&
          Number(run.dry_run) === 0 &&
          run.finished_at >= since &&
          (run.period === period
            ? run.finished_at < until
            : PERIODS.indexOf(run.period) > PERIODS.indexOf(period) && run.finished_at < next),
      ),
  );
  const lines = missing.map(({ date, period }) => `${date} ${period}`);
  if (lines.length && !runs) lines.push(WORDING.runs_unread);
  return lines;
}

// What the tick of `now` does for the check: at ISSUE_CHECK_HOUR_UTC every tenant's, one after
// another, and nothing in any other hour. A tenant whose check fails is logged and the rest go on.
// Answers the tenants told, or null off the hour. Throws only when the registry cannot be read.
export async function checkIssues(env, { now = new Date() } = {}) {
  if (!issueCheckDue(now)) return null;
  const told = [];
  for (const row of await tenantRegistry(env).tenants({ status: ACTIVE, readers: true, testTenants: false })) {
    try {
      const missing = await missingIssues(env, row, now);
      if (!missing.length) continue;
      await alertOperator(env, row.id, workerAlert("issue_missing", missing.join("\n")));
      told.push(row.id);
    } catch (error) {
      console.log("issue check failed", { tenant: row.id, error: String(error?.message ?? error) });
    }
  }
  console.log("hosted issue check", { told });
  return told;
}
