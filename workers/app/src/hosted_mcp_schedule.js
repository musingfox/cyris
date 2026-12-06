// The block every get_digest answer opens with (hosted_mcp.js, ADR-0068): plain `key: value` lines
// an AI agent reads at a glance, then a `---` line, then the issue's text. It names the issue, the
// tenant's time zone, how often a run starts and at what hours, when the next issue is due and the
// newest issues to read. An agent that reads only the answer then knows what it can ask for next.
//
// An issue is named by a date and a time: its `date` column, as stored, and the `saved_at` of its
// row written on the wall clock of the tenant's time zone, `HH:MM`. The storage keys of an issue,
// its period among them, are never shown. The keys of the block are protocol identifiers, English
// whatever the reader's language, like a tool's argument names; its values are plain: a date, a
// time, a zone's name, `none` or `unreadable`.
//
// The schedule is `registrySchedule(row)` (run_queue.js), `{ times, timeZone }`: the very one the
// hourly tick reads to decide a digest hour, never the tenant's own settings, which its run
// container can rewrite (ADR-0032). Nothing else of the registry row reaches a line: no run cap,
// no AI allowance, no reader's address. The zone is the schedule's; with none to keep, or one the
// runtime does not know, it is UTC, and the block says `time_zone: UTC`.
// No workerd-only imports: vitest runs this under Node.

import { HOSTED_TIMES, digestHours, duePeriod } from "./schedule.js";

const HOUR_MS = 60 * 60 * 1000;
const QUARTER_MS = 15 * 60 * 1000;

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

// How far either side of an issue's date a clock hour is looked for, in days: a run that begins
// before midnight saves after it, and a zone is at most a day from UTC. The date column then
// bounds which rows are read, so a wider span only adds hours no row of the date was saved in.
// grade A: two days each side, one more than the farthest a save lies from its date (ADR-0068).
const WINDOW_DAYS = 2;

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
function wallClock(instant, timeZone) {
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

// The instants a clock hour of `timeZone` is, near `date`, as `[from, to)` windows in whole seconds:
// the hour `time` (HH:MM) falls in. A repeated hour, the day clocks go back, is two windows; an
// hour the clocks skip is none. The zone's offsets are whole quarter hours, so the clock is read
// every quarter hour and the steps that fall in the hour are joined.
export function hourWindows(date, time, timeZone) {
  const hour = time.slice(0, 2);
  const start = Date.parse(`${date}T00:00:00Z`) - WINDOW_DAYS * 24 * HOUR_MS;
  const windows = [];
  for (let at = start; at < start + (2 * WINDOW_DAYS + 1) * 24 * HOUR_MS; at += QUARTER_MS) {
    if (wallClock(new Date(at), timeZone).time.slice(0, 2) !== hour) continue;
    const last = windows.at(-1);
    if (last && last[1] === at / 1000) last[1] = (at + QUARTER_MS) / 1000;
    else windows.push([at / 1000, (at + QUARTER_MS) / 1000]);
  }
  return windows;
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

// The block: `issue` (`{date, saved_at}`, or null when none was found, which omits its line),
// `recent` (the newest issues, newest first) and the registry's `schedule`, null for none, or
// `unreadable` when the registry could not be read. The shown issue is always among the recent
// ones: appended, as older than all of them, when it is not. The last line is `---`.
export function answerBlock({ issue, recent = [], schedule, unreadable = false, now }) {
  const zone = unreadable ? FALLBACK_ZONE : answerZone(schedule);
  const hours = unreadable ? null : keepable(schedule);
  const next = hours ? nextIssue(now, schedule) : null;
  const listed = [...recent];
  if (issue && !listed.some((row) => row.date === issue.date && row.saved_at === issue.saved_at)) listed.push(issue);
  const lines = [];
  if (issue) lines.push(`issue: ${issueLabel(issue, zone)}`);
  lines.push(
    `time_zone: ${zone}`,
    `schedule: ${unreadable ? UNREADABLE : hours ? `${hours.map(clock).join(", ")} daily` : NONE}`,
    `next_issue: ${next ? `${next.date} ${next.time}` : NONE}`,
    `recent_issues: ${listed.length ? listed.map((row) => issueLabel(row, zone)).join(", ") : NONE}`,
    "---",
  );
  return lines.join("\n");
}
