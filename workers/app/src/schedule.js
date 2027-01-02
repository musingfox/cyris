// Is this hour a digest hour? Asked by the Cron Trigger before it wakes the `run`
// container, which asks again (`cyris run --if-due`). It is the same question as
// `due_period` in src/cyris/service_layer/schedule.py, and test/schedule_cases.json
// holds both to one set of answers.
//
// The schedule is read from D1 `settings` over REST on every tick, never
// remembered, so a change on /settings applies at the next tick. Off a digest
// hour the tick also reads `digest_runs`, to catch up an hour whose run never
// finished (`planTick`). The hosted Worker hands every read here a `read` of its
// own, which asks the tenant's Durable Object directly (tenant_db.js `tenantRows`).
// No workerd-only imports: vitest runs this under Node.

const ACCOUNTS_API = "https://api.cloudflare.com/client/v4/accounts";
const SCHEDULE_KEY = "general.digest_schedule";
const TIMEZONE_KEY = "general.timezone";

// The issues a date may hold, in the order they are made: `Period` in schedule.py. The schedule's
// own hours make the first two; a publish hour moved to later the same day makes one more, which
// takes the next (`issuePeriod`, ADR-0131).
// grade A: the two hours a schedule may hold, each moved once the same day (ADR-0131).
export const PERIODS = ["morning", "evening", "third", "fourth"];

// How many digest times a schedule may hold, by edition, as `SELF_HOSTED_TIMES` and
// `HOSTED_TIMES` in schedule.py. A self-hosted deployment publishes both periods every day; a
// hosted tenant publishes one, or two when its registry row allows them (`max_digest_times`,
// run_queue.js), and its single hour is the morning's.
// grade A: the product owner's closed-beta rule: one digest a day for a hosted tenant unless
// allowed two (ADR-0042).
export const SELF_HOSTED_TIMES = Object.freeze([2]);
export const HOSTED_TIMES = Object.freeze([1, 2]);

// `validate_schedule`: as many distinct whole hours as `counts` allows, earliest first; null
// otherwise.
export function digestHours(times, counts = SELF_HOSTED_TIMES) {
  if (!Array.isArray(times) || !counts.includes(times.length)) return null;
  const hours = [];
  for (const time of times) {
    const parts = String(time).split(":");
    const [hour, minute] = [parts[0], parts.slice(1).join(":")].map((part) =>
      /^\s*[+-]?\d+\s*$/.test(part) ? Number(part) : NaN
    );
    if (!(hour >= 0 && hour <= 23) || minute !== 0) return null;
    hours.push(hour);
  }
  if (new Set(hours).size !== hours.length) return null;
  return hours.sort((a, b) => a - b);
}

// "morning" for the earliest hour, "evening" for the later, null for any other hour or a
// schedule no tick can honour; a schedule of one hour has only a morning. Throws RangeError on
// an unknown time zone.
export function duePeriod(now, times, timeZone, counts = SELF_HOSTED_TIMES) {
  const hours = digestHours(times, counts);
  if (!hours) return null;
  const hour = Number(
    new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", hourCycle: "h23" }).format(now)
  );
  const index = hours.indexOf(hour);
  return index === -1 ? null : PERIODS[index];
}

// The rows one D1 query answers over REST, or null when there is no D1 to ask or it
// cannot answer; a failure warns as "<what> read failed".
async function queryD1({ env, fetchImpl, timeoutMs, sql, params, what }) {
  const account = env.CLOUDFLARE_ACCOUNT_ID;
  const database = env.CYRIS_STORE_DATABASE_ID;
  const token = env.CLOUDFLARE_API_TOKEN;
  if (!account || !database || !token) return null;
  try {
    const response = await fetchImpl(`${ACCOUNTS_API}/${account}/d1/database/${database}/query`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ sql, params }),
      signal: AbortSignal.timeout(timeoutMs),
    });
    // The status only: an error body may echo the request.
    if (!response.ok) {
      console.warn(`${what} read failed:`, response.status);
      return null;
    }
    const data = await response.json();
    const rows = data.success ? data.result?.[0]?.results : null;
    if (!Array.isArray(rows)) {
      console.warn(`${what} read failed: unsuccessful query`);
      return null;
    }
    return rows;
  } catch {
    console.warn(`${what} read failed`);
    return null;
  }
}

// Every read below goes through a `read(sql, params, what)` that answers rows, or null
// when it cannot, having warned. Without one it is D1 over REST.
const restRead = ({ env, fetchImpl, timeoutMs }) => (sql, params, what) =>
  queryD1({ env, fetchImpl, timeoutMs, sql, params, what });

// The schedule and time zone as stored, or null when either cannot be read.
async function readSchedule({ read }) {
  const rows = await read(
    "SELECT key, value FROM settings WHERE key IN (?, ?)",
    [SCHEDULE_KEY, TIMEZONE_KEY],
    "schedule",
  );
  if (!rows) return null;
  let values;
  try {
    values = Object.fromEntries(rows.map((row) => [row.key, JSON.parse(row.value)]));
  } catch {
    console.warn("schedule read failed: a setting is not JSON");
    return null;
  }
  if (!(SCHEDULE_KEY in values) || !(TIMEZONE_KEY in values)) {
    console.warn("schedule read failed: no schedule or time zone in D1 settings");
    return null;
  }
  return { times: values[SCHEDULE_KEY], timeZone: values[TIMEZONE_KEY] };
}

// The deployment's time zone as stored, or null when it cannot be read: what a
// manual run's named date is checked against (router.js).
export async function readTimeZone({
  env,
  fetchImpl,
  timeoutMs = 5000,
  read = restRead({ env, fetchImpl, timeoutMs }),
}) {
  const schedule = await readSchedule({ read });
  return schedule ? schedule.timeZone : null;
}

// Each issue of a date, by when its run started, as `since` is written; by when it was saved for one
// stored before an issue kept its start. `D1DigestStore.starts_on` asks the same.
const ISSUES_SQL =
  "SELECT period, strftime('%Y-%m-%dT%H:%M:%S+00:00', coalesce(json_extract(content, '$.started_at'), saved_at)) AS started_at " +
  "FROM digests WHERE date = ?";

// How long after a digest hour begins the tick still runs that hour's issue when
// D1 holds no ok run of it. Cloudflare can replace the `run` container's Durable
// Object mid-run, which kills the run and loses the issue; the ticks after it
// retry, and a persistent failure is retried twice before it is left to a
// manual POST /run.
// grade A: two retries outlast a Durable Object replacement, while a persistent failure costs two
// container passes and two alerts, not one an hour.
export const CATCH_UP_HOURS = 3;

const HOUR_MS = 60 * 60 * 1000;

// `instant` on the wall clock of `timeZone`: its date as YYYY-MM-DD, and how far
// into its hour it is.
function wallClock(instant, timeZone) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    })
      .formatToParts(instant)
      .map(({ type, value }) => [type, value])
  );
  const intoHourMs =
    (Number(parts.minute) * 60 + Number(parts.second)) * 1000 + instant.getUTCMilliseconds();
  return { date: `${parts.year}-${parts.month}-${parts.day}`, intoHourMs };
}

// The digest hour `probe` falls in, or null. `since` is the hour's start as digest_runs stores
// `finished_at`; `date` is the hour's own, which past midnight is not `now`'s.
export function digestHourAt(probe, times, timeZone, counts) {
  const period = duePeriod(probe, times, timeZone, counts);
  if (!period) return null;
  const { date, intoHourMs } = wallClock(probe, timeZone);
  const start = new Date(probe.getTime() - intoHourMs);
  return { period, date, since: `${start.toISOString().slice(0, 19)}+00:00` };
}

// The period the issue of `hour` (`digestHourAt`'s) takes among `issues`, the ones stored for its
// date: its own when its run started since the hour began, else the schedule's, or the next after the
// last one stored, so an hour never replaces an earlier hour's issue (ADR-0131). Null once the date
// holds the last of PERIODS. `issue_period` in schedule.py answers the same cases.
export function issuePeriod(hour, issues) {
  const scheduled = PERIODS.indexOf(hour.period);
  const since = issues.filter((issue) => issue.started_at >= hour.since).map((issue) => issue.period);
  const own = PERIODS.slice(scheduled).find((period) => since.includes(period));
  if (own) return own;
  const last = Math.max(-1, ...issues.map((issue) => PERIODS.indexOf(issue.period)));
  return PERIODS[Math.max(scheduled, last + 1)] ?? null;
}

// The latest digest hour begun before `now`'s own hour and less than
// CATCH_UP_HOURS before `now`, or null. Stepping back whole hours from `now` lands
// once in every hour of that window, so the first step that lands in a digest
// hour finds the latest one.
function missedDigestHour(now, times, timeZone, counts) {
  for (let back = 1; back < CATCH_UP_HOURS; back++) {
    const hour = digestHourAt(new Date(now.getTime() - back * HOUR_MS), times, timeZone, counts);
    if (hour) return hour;
  }
  return null;
}

// Where the digest hour after `hour` begins, as `next`, and where `hour`'s period next falls on a later
// local date, as `until`, each as `since` is written: 23 or 25 hours on where the zone's clocks change
// in between, so a fixed day would reach into the next issue.
function hoursAfter(hour, times, timeZone, counts) {
  let next;
  for (let forward = 1; ; forward++) {
    const later = digestHourAt(new Date(Date.parse(hour.since) + forward * HOUR_MS), times, timeZone, counts);
    // An hour the clocks repeat is the same one.
    if (!later || (later.period === hour.period && later.date === hour.date)) continue;
    next ??= later.since;
    if (later.period === hour.period) return { next, until: later.since };
  }
}

// Every digest hour begun from CATCH_UP_HOURS to CATCH_UP_HOURS + 24 hours before `now`: the ones no
// tick retries any more, a whole day's worth, so a check made at the same hour every day sees each
// hour once. Latest first, each with its `hoursAfter`. Throws RangeError
// on an unknown time zone, as `duePeriod` does.
export function settledDigestHours(now, times, timeZone, counts = SELF_HOSTED_TIMES) {
  const hours = [];
  for (let back = CATCH_UP_HOURS; back < CATCH_UP_HOURS + 24; back++) {
    const hour = digestHourAt(new Date(now.getTime() - back * HOUR_MS), times, timeZone, counts);
    if (hour) hours.push({ ...hour, ...hoursAfter(hour, times, timeZone, counts) });
  }
  return hours;
}

// What the Cron Trigger should start now, as `startRun`'s arguments:
// - `{}` on a digest hour: wake the `run` container and let `--if-due` pick the
//   period. Also when the schedule cannot be read, since the tick then cannot tell
//   a digest hour: a woken container costs one idle tick, a skipped digest hour
//   costs an issue.
// - `{ period, date }` to catch up the last digest hour, while it is less than
//   CATCH_UP_HOURS old and `digest_runs` holds no ok, non-dry run of its issue
//   since it began. An error row is not done, so this retries it too. Its run is
//   started as a catch-up, which finishes an issue a cut run saved (ADR-0089).
// - `{ early: true, period, date }` an hour before a digest hour, only when `early` asks for
//   it: that hour's issue, for `cyris prefilter` to judge what has arrived. A digest hour and a
//   catch-up come first.
// - null to leave the container asleep, which is also the answer when `digests` or
//   `digest_runs` cannot be read: a missed catch-up loses nothing the lost run
//   had not already lost. And when the date holds every issue it may.
// Each `period` named is the one `issuePeriod` answers. A digest hour to be named whose `digests`
// cannot be read is null too: its run might replace an issue, and the next tick catches it up.
// `unreadable` is the answer when the schedule cannot be read, `{}` unless given:
// the hosted Worker passes null, since its container would read the same object.
// The hosted Worker also hands in `schedule`, `{ times, timeZone }` from its registry,
// which is then not read from `settings`, and `nameDue`, which answers a digest hour
// as `{ period, date, origin: "tick" }`: its run waits in a queue and may start after
// the hour, when `--if-due` would find nothing due (ADR-0032), and `counts`, HOSTED_TIMES,
// since a tenant's schedule may hold one hour (ADR-0042).
export async function planTick({
  env,
  fetchImpl,
  now = () => new Date(),
  timeoutMs = 5000,
  read = restRead({ env, fetchImpl, timeoutMs }),
  unreadable = {},
  schedule: given = null,
  nameDue = false,
  counts = SELF_HOSTED_TIMES,
  early = false,
}) {
  const at = now();
  const schedule = given ?? (await readSchedule({ read }));
  if (!schedule) return unreadable;
  let due;
  let missed;
  let next;
  try {
    const hourAt = (probe) => digestHourAt(probe, schedule.times, schedule.timeZone, counts);
    due = hourAt(at);
    missed = missedDigestHour(at, schedule.times, schedule.timeZone, counts);
    next = early ? hourAt(new Date(at.getTime() + HOUR_MS)) : null;
  } catch {
    console.warn("schedule read failed: unknown time zone");
    return unreadable;
  }
  const storedOn = (date) => read(ISSUES_SQL, [date], "digests");
  // The issue of a digest hour as a plan names it, or null.
  const named = async (hour) => {
    const issues = await storedOn(hour.date);
    if (!issues) return null;
    const period = issuePeriod(hour, issues);
    if (!period) console.warn("no issue made: the date holds every issue it may", hour.date);
    return period && { period, date: hour.date };
  };
  if (due) {
    if (!nameDue) return {};
    const issue = await named(due);
    return issue && { ...issue, origin: "tick" };
  }
  if (missed) {
    const issues = await storedOn(missed.date);
    const period = issues && issuePeriod(missed, issues);
    const runs =
      period &&
      (await read(
        "SELECT status, dry_run FROM digest_runs WHERE period = ? AND finished_at >= ?",
        [period, missed.since],
        "digest_runs",
      ));
    const done = !runs || runs.some((row) => row.status === "ok" && Number(row.dry_run) === 0);
    if (!done) return { period, date: missed.date };
  }
  const coming = next && (await named(next));
  return coming ? { early: true, ...coming } : null;
}
