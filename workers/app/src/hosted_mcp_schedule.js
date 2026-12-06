// The block every get_digest answer opens with (hosted_mcp.js, ADR-0068): plain `key: value` lines
// an AI agent reads at a glance, then a `---` line, then the issue's text. It names the instant the
// answer is as of, the issue that was newest then and its link, the tenant's time zone, how often a
// run starts and at what hours, and when the next issue is due. An agent that reads only the answer
// then knows what it has read and when to come back.
//
// An issue is named by a date and a time: its `date` column, as stored, and the `saved_at` of its
// row written on the wall clock of the tenant's time zone, `HH:MM`. The storage keys of an issue,
// its period among them, are never shown; its link is the reader's own page of it (`issueRoute`,
// hosted_pages.js). The keys of the block are protocol identifiers, English whatever the reader's
// language, like a tool's argument names; its values are plain: a date, a time, a link, a zone's
// name, `none` or `unreadable`.
//
// The schedule is `registrySchedule(row)` (run_queue.js), `{ times, timeZone }`: the very one the
// hourly tick reads to decide a digest hour, never the tenant's own settings, which its run
// container can rewrite (ADR-0032). Nothing else of the registry row reaches a line: no run cap,
// no AI allowance, no reader's address. The zone is the schedule's; with none to keep, or one the
// runtime does not know, it is UTC, and the block says `time_zone: UTC`.
// No workerd-only imports: vitest runs this under Node.

import { issueRoute } from "./hosted_pages.js";
import { HOSTED_TIMES, digestHours, duePeriod } from "./schedule.js";

const HOUR_MS = 60 * 60 * 1000;
const MINUTE_MS = 60 * 1000;

// The zone an answer writes its times in when the registry gives none.
export const FALLBACK_ZONE = "UTC";

// What the schedule line and the next-issue line say when there is nothing to name, and when the
// registry could not be read.
export const NONE = "none";
export const UNREADABLE = "unreadable";

// How many whole hours ahead of now the next digest hour is looked for. An hour no tick lands in,
// as the one a spring-forward skips, is passed over to the day after, so the next issue may be
// almost two days off.
// grade A: three days, so a skipped hour never leaves the answer without a next issue, while the
// loop stays a few dozen cheap checks (ADR-0068).
export const LOOKAHEAD_HOURS = 72;

// `timeZone` when the runtime knows it, else null.
function knownZone(timeZone) {
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone }).resolvedOptions().timeZone && timeZone;
  } catch {
    return null;
  }
}

// The schedule the tick can keep: its hours, or null for one with none to keep or a zone the
// runtime does not know.
function keepable(schedule) {
  const hours = schedule ? digestHours(schedule.times, HOSTED_TIMES) : null;
  return hours && knownZone(schedule.timeZone) ? hours : null;
}

// The zone an answer writes its times in: the schedule's when the tick can keep it, else UTC.
export const answerZone = (schedule) => (keepable(schedule) ? schedule.timeZone : FALLBACK_ZONE);

// `instant` on the wall clock of `timeZone`: `{ date, time }`, YYYY-MM-DD and HH:MM.
export function wallClock(instant, timeZone) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
      .formatToParts(instant)
      .map(({ type, value }) => [type, value]),
  );
  return { date: `${parts.year}-${parts.month}-${parts.day}`, time: `${parts.hour}:${parts.minute}` };
}

// The time an issue was saved, HH:MM on `timeZone`'s wall clock, from the row's `saved_at`.
export function savedTime(savedAt, timeZone) {
  const instant = new Date(savedAt);
  return Number.isNaN(instant.getTime()) ? "--:--" : wallClock(instant, timeZone).time;
}

// An issue as the block and the heading name it: its `date` column and the time it was saved.
export const issueLabel = (row, timeZone) => `${row.date} ${savedTime(row.saved_at, timeZone)}`;

// An instant as the block's `as_of` writes it: YYYY-MM-DD HH:MM on `timeZone`'s wall clock.
export function instantLabel(instant, timeZone) {
  const { date, time } = wallClock(instant, timeZone);
  return `${date} ${time}`;
}

// The offset of `timeZone` at `instant`, in milliseconds east of UTC, whole minutes.
const zoneOffset = (instant, timeZone) => {
  const { date, time } = wallClock(instant, timeZone);
  return Date.parse(`${date}T${time}:00Z`) - Math.floor(instant.getTime() / MINUTE_MS) * MINUTE_MS;
};

// The instant a wall-clock reading `local` (milliseconds, as if the reading were UTC) is on
// `timeZone`'s clock. A reading the clock shows twice, the hour the clocks go back, is its first
// time; one it never shows, the hour they skip, is read with the offset from before the skip, so it
// lands the same distance after the skip as it was into it.
function zonedInstant(local, timeZone) {
  const before = zoneOffset(new Date(local - 24 * HOUR_MS), timeZone);
  const after = zoneOffset(new Date(local + 24 * HOUR_MS), timeZone);
  const shown = [before, after].map((offset) => local - offset).filter((at) => zoneOffset(new Date(at), timeZone) === local - at);
  return new Date(shown.length ? Math.min(...shown) : local - before);
}

const AT = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}(?::?\d{2})?)?$/i;

// The instant an `at` argument names, or null for one that is no ISO 8601 date-time: with `Z` or an
// offset it is that instant, without one it is the reading on `timeZone`'s wall clock.
export function parseAt(value, timeZone) {
  const match = typeof value === "string" ? AT.exec(value) : null;
  if (!match) return null;
  const [year, month, day, hour, minute, second] = match.slice(1, 7).map((part) => Number(part ?? 0));
  const millis = Math.floor(Number(`0.${match[7] ?? 0}`) * 1000);
  const local = Date.UTC(year, month - 1, day, hour, minute, second, millis);
  const calendar = new Date(local);
  if (calendar.getUTCFullYear() !== year || calendar.getUTCMonth() !== month - 1 || calendar.getUTCDate() !== day) return null;
  if (hour > 23 || minute > 59 || second > 59) return null;
  const zone = match[8];
  if (!zone) return zonedInstant(local, timeZone);
  if (zone.toUpperCase() === "Z") return calendar;
  const [, sign, hours, minutes = "0"] = /^([+-])(\d{2}):?(\d{2})?$/.exec(zone);
  if (Number(hours) > 23 || Number(minutes) > 59) return null;
  return new Date(local - (sign === "-" ? -1 : 1) * (Number(hours) * 60 + Number(minutes)) * MINUTE_MS);
}

// The next issue after `now` as the hourly tick finds it, `{ date, time }` on the schedule's wall
// clock, or null for a schedule the tick cannot keep. The tick runs at the top of every UTC hour
// and asks `duePeriod` of that instant, so this asks the same of each such instant in turn: the
// zone's offset, its daylight saving time and a day that skips or repeats an hour are then the
// tick's own. The time is the tick's instant on the tenant's clock, not the schedule's whole hour:
// in a zone whose offset is not a whole hour the tick that finds 08:00 falls at 08:30.
export function nextIssue(now, schedule) {
  if (!keepable(schedule)) return null;
  const first = Math.floor(now.getTime() / HOUR_MS) * HOUR_MS + HOUR_MS;
  try {
    for (let step = 0; step < LOOKAHEAD_HOURS; step++) {
      const tick = new Date(first + step * HOUR_MS);
      if (duePeriod(tick, schedule.times, schedule.timeZone, HOSTED_TIMES)) return wallClock(tick, schedule.timeZone);
    }
  } catch {
    return null;
  }
  return null;
}

const clock = (hour) => `${String(hour).padStart(2, "0")}:00`;

// The block: `asOf`, the instant the answer is as of, a Date; `issue` (`{date, period, saved_at}`,
// or null when none was found, which omits its two lines) and `origin`, the reader host's origin its
// link is made on; `next`, the first stored issue saved after `asOf` (`{date, saved_at}`) or null;
// and the registry's `schedule`, null for none, or `unreadable` when the registry could not be
// read. With no stored issue after `asOf`, the next issue is the schedule's next tick. The last
// line is `---`.
export function answerBlock({ asOf, issue, origin, next = null, schedule, unreadable = false }) {
  const zone = unreadable ? FALLBACK_ZONE : answerZone(schedule);
  const hours = unreadable ? null : keepable(schedule);
  const tick = !next && hours ? nextIssue(asOf, schedule) : null;
  const route = issue ? issueRoute(issue.date, issue.period) : null;
  const lines = [`as_of: ${instantLabel(asOf, zone)}`];
  if (issue) lines.push(`issue: ${issueLabel(issue, zone)}`, `issue_url: ${route ? `${origin}${route}` : NONE}`);
  lines.push(
    `time_zone: ${zone}`,
    `schedule: ${unreadable ? UNREADABLE : hours ? `${hours.map(clock).join(", ")} daily` : NONE}`,
    `next_issue: ${next ? issueLabel(next, zone) : tick ? `${tick.date} ${tick.time}` : NONE}`,
    "---",
  );
  return lines.join("\n");
}
