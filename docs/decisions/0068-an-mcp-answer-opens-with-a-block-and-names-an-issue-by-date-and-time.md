---
status: proposed
date: 2026-12-06
decision-makers: "musingfox"
---

# An MCP answer opens with a block of the issue, schedule and next issue, and names an issue by date and time, not period

## Context and Problem Statement

[ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md) gave a
hosted tenant's reader one tool, `get_digest(date?, period?)`. On 2026-12-06 a tenant that was
scheduled one issue a day was asked for its digest, and its AI tool answered that the evening issue
was not out yet. No evening issue would ever come. The tool's only word on periods was that a
`period` is `morning` or `evening`, so the agent could not tell a tenant with two issues a day from
one with a single issue, and could not say when the next one was due.

A first answer to that put the issues and the schedule in prose at the head of each answer and kept
`period`. The same day the owner decided that was the wrong shape. The system may produce an issue
several times a day: a self-hosted edition has no limit, and only the hosted beta locks a tenant to
one issue a day, or two when the operator allows it
([ADR-0042](0042-a-hosted-tenant-makes-one-digest-a-day-unless-allowed-two.md)). The format of an
answer stays flexible while the beta collects feedback, so it must not classify an issue as a
morning or an evening one.

A tenant's schedule is a pair of columns of its registry row, `digest_times` and `timezone`
([ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md)). It is the registry's, never
the tenant's own settings, which the tenant's run container can rewrite, and the hourly tick reads
it (`registrySchedule`, `workers/app/src/run_queue.js`).

ADR-0067's decision drivers say the tool's answer "holds only what the reader sees on their own
digest page". A digest page shows the issue and the archive of issues. The schedule is on the
reader's settings page, not on a digest page, so the answer this record wants is outside that
driver.

## Decision Drivers

* An agent that reads one answer knows which issue it has, which others it can read, how a run is
  scheduled and when the next issue is due, without reading prose.
* An issue is named the way a person names it, by a date and a time, and the name does not depend
  on how many issues a day the tenant has.
* The schedule it is told is the one the tick runs, whatever the tenant's own settings say, and the
  next issue is the minute the tick actually fires.
* A tenant with no schedule, or one that cannot be read, is told so, and the answer guesses nothing.
* ADR-0067's other drivers hold: the token alone names the tenant, the tool reads only and wakes no
  container, and the answer carries nothing of the registry row beyond what this record names: no
  run cap, no AI allowance, no reader's address, no status.

## Considered Options

* Keep the tool as ADR-0067 left it, and put the schedule in the tool's description
* Add a second tool for the schedule
* Keep `period` and open each answer with prose lines
* Name an issue by date and time, and open each answer with a `key: value` block
* Return the block as `structuredContent` with an `outputSchema`

## Decision Outcome

Chosen: "name an issue by date and time, and open each answer with a `key: value` block".

**ADR-0067's `period` parameter and its driver that the answer "holds only what the reader sees on
their own digest page" are superseded by this record.** The answer holds what the reader sees on
their own digest page and the tenant's schedule and its next issue. Nothing else of the registry row
reaches it.

A description is one text for every call and every tenant of a language, so it cannot say that this
tenant has one issue a day, and a client may keep a tool list for minutes (`MCP_LIST_TTL_MS`). A
second tool is what the owner decided against, and an agent has to think to call it, which is what
failed on 2026-12-06. Prose lines in the tenant's language are read by a person well and by an agent
only by understanding them; a block of English identifiers is read at a glance.
`structuredContent` with an `outputSchema` is a considered option and is deferred: whether the
clients the readers use take it is not verified, and the block is plain text any client shows. It
may be revisited once the beta's feedback is in.

### The tool

`get_digest(date?, time?)`. The tool stays one. `date` is `YYYY-MM-DD` and `time` is `HH:MM`, 00:00 to
23:59. `period` is not an argument any more: an unknown argument is the tool error that says the tool
takes only `date` and `time`.

### What names an issue

An issue's **date** is the `date` column of its `digests` row, as stored; it is not recomputed from
when the row was saved. Its **time** is the `saved_at` of that row, an instant, written on the wall
clock of the tenant's time zone as `HH:MM`. The storage keys of an issue, its date and its period,
and the URLs of its pages are unchanged and never shown in the answer.

The **time zone** is the registry schedule's `timeZone`. When the tenant has no schedule the tick
can keep, or its zone is not one the runtime knows, or the registry cannot be read, the zone is UTC
and the block says `time_zone: UTC`.

### Which issue

Of the issues the reader's site shows, as ADR-0067 decides, newest saved first:

* with no argument, the newest issue;
* with `date`, the newest issue of that date;
* with `date` and `time`, the newest issue of that date whose saved time falls in the same clock
  hour as `time`, so `07:00` finds an issue saved at 07:09. An agent normally copies the time from
  `recent_issues`. The hour is turned into instants in the tenant's zone, which is the Worker's
  work (`hourWindows`), not SQL's, and the object's `digestIssue` reads the rows whose `saved_at`
  falls in them;
* `time` without `date` is a tool error that says a time needs a date;
* a date that is not a calendar date, or a time that is not `HH:MM`, is a tool error that names the
  value;
* when nothing matches, a tool error with the block, without its `issue` line, and a line that says
  no issue matches `date=… time=…`.

### The block

Every answer from `get_digest` that names issues, a success, an issue not found and a digest with no
issue yet, starts with this block, then a line `---`, then the issue's text. The keys are English
protocol identifiers whatever the tenant's language; the values are plain. An answer for an object
that cannot be read stays the short error it was.

```
issue: 2026-12-06 07:09
time_zone: Asia/Taipei
schedule: 07:00 daily
next_issue: 2026-12-07 07:00
recent_issues: 2026-12-06 07:09, 2026-12-05 07:08
---
```

* `issue` is the issue the answer is about, and is omitted when none was found.
* `schedule` lists the configured hours, `07:00 daily` or `07:00, 19:00 daily`, written as whole
  hours, which they are ([ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md)). It is
  `none` when the registry holds no schedule the tick can keep, and `unreadable` when the registry
  could not be read, which is not the same as having none.
* `next_issue` is `none` when there is no schedule or it is unreadable.
* `recent_issues` is the newest `MCP_RECENT_ISSUES` issues, newest first, always listed, and the
  issue shown is among them. It is `none` when the tenant has no issue yet.

The heading of the digest text names the issue by date and time too: `Cyris digest, 2026-12-06
07:09`, in each catalog language. No catalog key words the block.

### The next issue

The tick runs at the top of every UTC hour and asks `duePeriod` of that instant, so the next issue is
found by asking the same of each coming UTC hour in turn (`nextIssue`), up to `LOOKAHEAD_HOURS`.
Daylight saving time and a day that skips an hour are then the tick's own: a 02:00 issue on the day
the clocks skip it is next due the day after.

`next_issue` is **the tick's own minute**: the tick's instant written on the tenant's wall clock, not
the schedule's whole hour. In a zone whose offset is not a whole hour the two differ. For
Asia/Kolkata with 08:00 scheduled, the first tick that finds hour 08 falls at 03:00 UTC, which is
08:30 there, so the block says `2026-12-07 08:30`.

The schedule gives when a run starts. The issue is saved some minutes after the run starts, which is
why an issue's time is later than its scheduled hour. The tool's description says so.

### Rejected

* **The schedule in the tool's description.** It is one text for every tenant, and a client keeps it
  for minutes.
* **A second tool for the schedule.** The owner decided the tool stays one, and an agent has to think
  to call a second one.
* **`structuredContent` with an `outputSchema`.** Deferred, as above.

### Consequences

* An agent knows what it is reading, what else it can read and when the next issue comes, from the
  first lines of any answer, and does not wait for an issue the tenant does not have.
* No answer says morning or evening, so a tenant that comes to have more issues a day needs no
  change to the tool. Storage is another matter: it still keys an issue by date and period, so
  more than two issues a day is a storage limit this record does not lift.
* The schedule is read from the registry on each call, one more read of an object the endpoint
  already reads for the token. Nothing is written.
* A run in progress or queued is not yet an issue. An answer made between the tick and the save
  lists the issue before as the newest, and `next_issue` has already moved past the hour being made:
  with one issue a day that is the day after, with two it is the next hour of the schedule. This
  is the true state of what a reader can read, and the answer does not say a run is under way.
* The answer holds the tenant's schedule beside its issue. The reader sees both on their own pages,
  so nothing is disclosed to a party that could not already read it. ADR-0067's text is left as it
  was, with a note at its head that this record supersedes it in part.
* Two issues of one date saved within the same clock hour cannot be told apart by `time`: the newest
  is read.
* The tool's description, its argument descriptions and its instructions change in every catalog
  language.

### Confirmation

`workers/app/test/hosted_mcp.test.js`, *the block an MCP answer opens with*: the block on a success,
an issue not found and a digest with no issue yet; the zone conversion, a zone with a half-hour
offset, and a day boundary; one and two hours; no schedule and an unreadable registry; selection by
date, by date and time in the same hour, a time without a date and a bad time; the shown issue among
the recent ones; Asia/Kolkata's `next_issue` 08:30; daylight saving time and a skipped hour; `period`
refused; no write and no other field of the registry row; and the tool's name with exactly `date`
and `time`. `workers/app/test/tenant_db.test.js` holds the read by date and saved-at window.
