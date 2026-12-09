// The key a hosted tenant's first issue takes now: the wizard's, and the registry's as it queues that
// issue's run. No workerd-only imports: vitest runs this under Node.

import { dayBefore, dayIn } from "./router.js";
import { registrySchedule } from "./run_queue.js";
import { HOSTED_TIMES, PERIODS, digestHours } from "./schedule.js";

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

// The tenant's schedule from the registry, its hours and its local time now, or null when it holds
// none the tick could keep.
export function scheduleNow(row, now) {
  const schedule = registrySchedule(row);
  const hours = schedule && digestHours(schedule.times, HOSTED_TIMES);
  if (!hours) return null;
  try {
    return { ...schedule, hours, local: localNow(schedule.timeZone, now) };
  } catch {
    return null;
  }
}
