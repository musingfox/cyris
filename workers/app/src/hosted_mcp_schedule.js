// The schedule lines every get_digest answer opens with, after the line that says the issue is
// outside sources' content (hosted_mcp.js, ADR-0068): the newest issues a reader can read, how many
// issues a day the tenant has and at what hours, and when the next one is due. An agent that reads
// only the answer then knows a tenant with one issue a day has no evening issue to wait for.
//
// The schedule is `registrySchedule(row)` (run_queue.js), `{ times, timeZone }`: the very one the
// hourly tick reads to decide a digest hour, never the tenant's own settings, which its run
// container can rewrite (ADR-0032). Nothing else of the registry row reaches a line: no run cap,
// no AI allowance, no reader's address. No workerd-only imports: vitest runs this under Node.
//
// `t` is the tenant's catalog (hosted_settings.js `translator`). A period is written by its
// identifier, `morning` or `evening`, which is what get_digest's `period` takes.

import { HOSTED_TIMES, PERIODS, digestHours, duePeriod } from "./schedule.js";

const HOUR_MS = 60 * 60 * 1000;

// How many whole hours ahead of now the next digest hour is looked for. An hour no tick lands in,
// as the one a spring-forward skips, is passed over to the day after, so the next issue may be
// almost two days off.
// grade A: three days, so a skipped hour never leaves the answer without a next issue, while the
// loop stays a few dozen cheap checks (ADR-0068).
export const LOOKAHEAD_HOURS = 72;

const clock = (hour) => `${String(hour).padStart(2, "0")}:00`;

// `instant`'s date on the wall clock of `timeZone`, YYYY-MM-DD.
function localDate(instant, timeZone) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" })
      .formatToParts(instant)
      .map(({ type, value }) => [type, value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}`;
}

// The next digest hour after `now` as the hourly tick finds it, `{ date, time, period }` in the
// schedule's zone, or null for a schedule the tick cannot keep. The tick runs at the top of every
// UTC hour and asks `duePeriod` of that instant, so this asks the same of each such instant in
// turn: the zone's offset, its daylight saving time and a day that skips or repeats an hour are
// then the tick's own. `time` is the hour the schedule names, as the tenant's settings page shows
// it.
export function nextIssue(now, schedule) {
  const hours = digestHours(schedule?.times, HOSTED_TIMES);
  if (!hours) return null;
  const first = Math.floor(now.getTime() / HOUR_MS) * HOUR_MS + HOUR_MS;
  try {
    for (let step = 0; step < LOOKAHEAD_HOURS; step++) {
      const tick = new Date(first + step * HOUR_MS);
      const period = duePeriod(tick, schedule.times, schedule.timeZone, HOSTED_TIMES);
      if (period) return { date: localDate(tick, schedule.timeZone), time: clock(hours[PERIODS.indexOf(period)]), period };
    }
  } catch {
    return null;
  }
  return null;
}

// The lines, an array of text: `recent` (`{date, period}` newest first) when it has any, then the
// schedule's, or the one line that says there is none. `schedule` is null for a tenant whose
// registry row holds none the tick could keep, and `unreadable` is set when the registry could not
// be read at all, which is not the same as holding none.
export function scheduleLines(t, { recent = [], schedule, now, unreadable = false }) {
  const lines = [];
  if (recent.length) lines.push(t("mcp.schedule_recent", { recent: recent.map((key) => `${key.date} ${key.period}`).join(", ") }));
  if (unreadable) return [...lines, t("mcp.schedule_unreadable")];
  const hours = schedule ? digestHours(schedule.times, HOSTED_TIMES) : null;
  const next = hours ? nextIssue(now, schedule) : null;
  if (!hours || !next) return [...lines, t("mcp.schedule_none")];
  const zone = schedule.timeZone;
  lines.push(
    hours.length === 1
      ? t("mcp.schedule_one", { time: clock(hours[0]), zone })
      : t("mcp.schedule_two", { morning: clock(hours[0]), evening: clock(hours[1]), zone }),
  );
  lines.push(t("mcp.schedule_next", { date: next.date, time: next.time, which: next.period, zone }));
  return lines;
}
