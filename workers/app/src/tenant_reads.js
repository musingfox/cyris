// A hosted tenant's reading record: its Durable Object updates the row of one reading
// (`reading_views`, hosted_schema.sql) when the page reports back (hosted_read.js). The row was
// written as the page was served (hosted_pages.js `recordOpen`); this only grows it.
// The daily copy of the rows to R2 takes them from here too (`takeReadings`, hosted_reading_export.js).
// A read over MCP writes its row here too (`recordMcpReading`).
// No workerd-only imports: vitest runs this under Node.

import { dayBounds } from "./hosted_pages.js";

// The `channel` of a reading made over the MCP endpoint, the reader's AI tool and not the reader
// (ADR-0077); the page's is `page` (hosted_pages.js PAGE_CHANNEL).
export const MCP_CHANNEL = "mcp";

// A row of channel `mcp` is taken for an issue, once in a UTC day: a second get_digest of the same
// issue, the same tenant and the same day answers as before and records nothing. There is no count
// to reach, so an agent polling cannot use up the reader's places (the page's MAX_PAGE_VIEWS_PER_DAY
// counts channel `page` only), nor the reader's openings the agent's.
// grade A: the rows a tenant keeps are bounded by the dump (MAX_DUMP_BYTES, 32 MiB less 64 KiB,
// compressed), about 40 to 60 bytes a row measured on random-id rows, 64 taken. The two channels
// summed, a tenant takes at most 50 of `page` a day and, reading its latest issue, at most 2 of
// `mcp` (an issue is a hosted tenant's one or two digest times, HOSTED_TIMES), so 52 a day: ten
// years of that are about 190 thousand rows, about 12 MB compressed, over a third of the bound.
// An agent that asks for older issues takes one row for each distinct issue a day, 2 a day of the
// tenant's age at the most; one that walks the whole history every day is not held by this rule.

// The row of one MCP reading, written from the `digests` row of the issue that was answered, so the
// date, the period and the save are the issue's own. One statement: a (date, period) no `digests`
// row names writes nothing, and the day's one row is judged in it, over the rows of the channel for
// this issue opened from the day's first instant to the next day's, so two calls at once cannot
// both take it. `visible_ms`, `clicks` and `layers` keep their defaults: nothing reports back.
const MCP_READING_SQL =
  "INSERT INTO reading_views (id, channel, issue_date, issue_period, issue_saved_at, opened_at, updated_at) " +
  "SELECT ?, ?, d.date, d.period, d.saved_at, ?, ? FROM digests d WHERE d.date = ? AND d.period = ? " +
  "AND NOT EXISTS (SELECT 1 FROM reading_views v WHERE v.channel = ? AND v.issue_date = d.date AND v.issue_period = d.period " +
  "AND v.opened_at >= ? AND v.opened_at < ?)";

// Writes the reading of the issue `{date, period}` of the tenant whose object `storage` is, opened
// at `now`, the Worker's clock. Answers `{recorded}`, whether a row was written: not when the issue has a row
// of this day already, the issue has no `digests` row, or the table does not exist yet. Any other error is the
// caller's to swallow: a reading that cannot be recorded is not a reason to fail a read.
export function recordMcpReading(storage, { date, period }, { now = new Date() } = {}) {
  const at = now.toISOString();
  const [from, until] = dayBounds(at);
  const id = [...crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  try {
    // `total_changes()` as TenantDb.query counts: `rowsWritten` would count index writes too.
    const total = () => storage.sql.exec("SELECT total_changes() AS n").one().n;
    const before = total();
    storage.sql.exec(MCP_READING_SQL, id, MCP_CHANNEL, at, at, date, period, MCP_CHANNEL, from, until).toArray();
    return { recorded: total() - before === 1 };
  } catch (error) {
    if (!/no such table/.test(String(error?.message ?? error))) throw error;
    return { recorded: false };
  }
}

// What a layer's entry holds: `reached`, the layer was shown, and `finished`, the window's bottom
// reached the layer's bottom (_layers_script.html.j2).
export const LAYER_FLAGS = ["reached", "finished"];

// The union of two `layers` objects, each `{key: {reached, finished}}`: a flag true in either is
// true in the result, so a later report never takes back what an earlier one held.
function unionLayers(held, reported) {
  const merged = {};
  for (const source of [held, reported]) {
    for (const [key, flags] of Object.entries(source)) {
      merged[key] ??= {};
      for (const flag of LAYER_FLAGS) merged[key][flag] = merged[key][flag] === true || flags?.[flag] === true;
    }
  }
  return merged;
}

// The `layers` a row holds, or `{}` for a text that is not an object.
function heldLayers(text) {
  try {
    const held = JSON.parse(text);
    return held !== null && typeof held === "object" && !Array.isArray(held) ? held : {};
  } catch {
    return {};
  }
}

// Raises the reading `view` of the tenant whose object `storage` is to `visible_ms` and `clicks`,
// each only if larger than what the row holds, and its `layers` to the union of what it holds and
// `layers`, so a report sent twice, or out of order, counts once. A `view` the tenant's own table
// does not hold is written to nothing: the table is the tenant's alone, so another tenant's view
// id is never found. Answers `{recorded}`, whether a row was named; a tenant whose table does not
// exist yet has no row to name. The read and the write of the row have no `await` between them, so
// no other request of the object runs between them.
export function recordRead(storage, { view, visible_ms, clicks, layers = {} }, { now = new Date() } = {}) {
  const sql = storage.sql;
  try {
    const row = sql.exec("SELECT layers FROM reading_views WHERE id = ?", view).toArray()[0];
    if (!row) return { recorded: false };
    sql.exec(
      "UPDATE reading_views SET visible_ms = max(visible_ms, ?), clicks = max(clicks, ?), layers = ?, updated_at = ? WHERE id = ?",
      visible_ms,
      clicks,
      JSON.stringify(unionLayers(heldLayers(row.layers), layers)),
      now.toISOString(),
      view,
    ).toArray();
    return { recorded: true };
  } catch (error) {
    if (!/no such table/.test(String(error?.message ?? error))) throw error;
    return { recorded: false };
  }
}

// A reading is copied once it has been open this long: a page reports as it is hidden or closed, and
// its token lives 12 hours (hosted_session.js), so by a day its counters have stopped growing.
// grade A: twice the page token's life, past which a row's counters no longer change.
export const COPY_AFTER_MS = 24 * 60 * 60 * 1000;

const HOUR_MS = 60 * 60 * 1000;
const MINUTE_MS = 60 * 1000;

// The zone `timeZone` names, or UTC for none or one the runtime does not know.
function zoneOf(timeZone) {
  if (!timeZone) return "UTC";
  try {
    new Intl.DateTimeFormat("en-CA", { timeZone });
    return timeZone;
  } catch {
    return "UTC";
  }
}

// `layers` as stored: a JSON object. Text that does not parse is kept as the text it is.
function layersOf(text) {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

// One row of `reading_views` as the copy holds it, and nothing else of it: the day the page was
// opened and the hour of that day, both on `timeZone`'s clock; whole hours from the issue's save to
// the open; whole minutes visible, rounded; the channel; the layers as stored; the clicks. No id,
// no instant, no issue date or period.
export function readingCopy(row, timeZone) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", { timeZone: zoneOf(timeZone), year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", hourCycle: "h23" })
      .formatToParts(new Date(row.opened_at))
      .map((part) => [part.type, part.value]),
  );
  const sinceIssue = Math.floor((Date.parse(row.opened_at) - Date.parse(row.issue_saved_at)) / HOUR_MS);
  return {
    opened_date: `${parts.year}-${parts.month}-${parts.day}`,
    opened_hour: Number(parts.hour),
    hours_after_issue: Number.isFinite(sinceIssue) ? Math.max(0, sinceIssue) : 0,
    visible_minutes: Math.round(row.visible_ms / MINUTE_MS),
    channel: row.channel,
    layers: layersOf(row.layers),
    clicks: row.clicks,
  };
}

// Takes the rows of this tenant's `reading_views` opened at least COPY_AFTER_MS before `now` and not
// taken before, and answers each as `readingCopy` does on `timeZone`'s clock. A row is marked taken
// (`copied_at`) in the same transaction that reads it, before anything is written anywhere: a copy
// that then fails loses those rows, and a rerun never repeats them. (A restore of a backup taken
// before the mark brings the row back unmarked, and it is taken again.) A tenant whose table does not exist yet
// has none.
export function takeReadings(storage, { timeZone = null, now = new Date() } = {}) {
  const sql = storage.sql;
  const cutoff = new Date(now.getTime() - COPY_AFTER_MS).toISOString();
  try {
    return storage.transactionSync(() => {
      const rows = sql
        .exec(
          "SELECT id, channel, issue_saved_at, opened_at, visible_ms, clicks, layers FROM reading_views " +
            "WHERE copied_at IS NULL AND opened_at <= ? ORDER BY opened_at, id",
          cutoff,
        )
        .toArray();
      for (const row of rows) sql.exec("UPDATE reading_views SET copied_at = ? WHERE id = ?", now.toISOString(), row.id);
      return rows.map((row) => readingCopy(row, timeZone));
    });
  } catch (error) {
    if (!/no such table/.test(String(error?.message ?? error))) throw error;
    return [];
  }
}
