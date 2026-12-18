// Which readers the privacy policy's inactivity promise reaches: a reader who has not signed in
// for `inactive_months` is deleted, with a reminder mailed `inactive_reminder_days` before
// (hosted_legal.json). This only reads the dates the registry keeps (`members.last_sign_in_on`,
// UTC YYYY-MM-DD, set by every path that opens a session) and says who is past the months or
// within the reminder's days of them; no mail goes and nothing is deleted from here.
// No workerd-only imports: vitest runs this under Node.

import LEGAL from "./hosted_legal.json";

const DAY_MS = 24 * 60 * 60 * 1000;

// The UTC date, YYYY-MM-DD, of `now`: what `members.last_sign_in_on` holds.
export const signInDate = (now) => now.toISOString().slice(0, 10);

// `date` (YYYY-MM-DD) `months` calendar months on, a day the target month lacks clamped to its last.
function addMonths(date, months) {
  const [year, month, day] = date.split("-").map(Number);
  const first = Date.UTC(year, month - 1 + months, 1);
  const last = new Date(Date.UTC(new Date(first).getUTCFullYear(), new Date(first).getUTCMonth() + 1, 0)).getUTCDate();
  return new Date(first + (Math.min(day, last) - 1) * DAY_MS).toISOString().slice(0, 10);
}

// `date` (YYYY-MM-DD) `days` days earlier.
const daysBefore = (date, days) => new Date(Date.parse(date) - days * DAY_MS).toISOString().slice(0, 10);

// The members of `rows`, `{email, tenant_id, created_at, last_sign_in_on}`, who are `overdue`, more
// than `inactive_months` after the date they were last counted from, or in the `reminder` window,
// within `inactive_reminder_days` before that and not past it. A member who has not signed in
// yet counts from the date it was created. Each answers `{email, tenant_id, last_sign_in_on,
// counted_from, due_on, stage}`, `last_sign_in_on` null for a member who has not signed in, oldest
// `counted_from` first.
export function inactiveMembers(rows, now, { months = LEGAL.inactive_months, reminderDays = LEGAL.inactive_reminder_days } = {}) {
  const today = signInDate(now);
  const found = [];
  for (const row of rows) {
    const countedFrom = row.last_sign_in_on ?? row.created_at.slice(0, 10);
    const dueOn = addMonths(countedFrom, months);
    const stage = dueOn < today ? "overdue" : daysBefore(dueOn, reminderDays) <= today ? "reminder" : null;
    if (stage) {
      found.push({
        email: row.email,
        tenant_id: row.tenant_id,
        last_sign_in_on: row.last_sign_in_on,
        counted_from: countedFrom,
        due_on: dueOn,
        stage,
      });
    }
  }
  return found.sort((a, b) => a.counted_from.localeCompare(b.counted_from) || a.email.localeCompare(b.email));
}
