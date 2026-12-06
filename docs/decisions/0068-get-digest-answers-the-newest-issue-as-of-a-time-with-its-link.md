---
status: proposed
date: 2026-12-06
decision-makers: "musingfox"
---

# `get_digest` takes one optional time and answers the newest issue as of then, under a block with its link

## Context and Problem Statement

[ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md) gave a
hosted tenant's reader one tool, `get_digest(date?, period?)`. On 2026-12-06 a tenant that was
scheduled one issue a day was asked for its digest, and its AI tool answered that the evening issue
was not out yet. No evening issue would ever come. The tool's only word on periods was that a
`period` is `morning` or `evening`, so the agent could not tell a tenant with two issues a day from
one with a single issue, and could not say when the next one was due.

A first answer to that put the issues and the schedule in prose at the head of each answer and kept
`period`. A second made an issue named by a date and a time, with `date` and `time` arguments and a
list of recent issues to copy them from. The same day the owner decided that was still the wrong
shape, for two reasons.

* **The use case is one call.** An agent, say every day at 09:00, calls one tool, gives it the
  current time, and gets the newest issue's content and the link to its digest page. That is the
  whole job of `get_digest`. Cyris filters information; it does not keep records. Reading past
  issues is not this tool's job: a later tool, or an API, is, and neither is in this record.
* **Issue times vary.** A reader changes their schedule, and the system may produce an issue several
  times a day: a self-hosted edition has no limit, and only the hosted beta locks a tenant to one
  issue a day, or two when the operator allows it
  ([ADR-0042](0042-a-hosted-tenant-makes-one-digest-a-day-unless-allowed-two.md)). An issue is
  therefore found by the time it was really saved, never by a schedule, a period or a clock hour.

A tenant's schedule is a pair of columns of its registry row, `digest_times` and `timezone`
([ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md)). It is the registry's, never
the tenant's own settings, which the tenant's run container can rewrite, and the hourly tick reads
it (`registrySchedule`, `workers/app/src/run_queue.js`).

ADR-0067's decision drivers say the tool's answer "holds only what the reader sees on their own
digest page". A digest page shows the issue and the archive of issues. The schedule is on the
reader's settings page, not on a digest page, so the answer this record wants is outside that
driver.

## Decision Drivers

* An agent that calls once at a known time gets the newest issue as of then and the way to open its
  digest page, without choosing a date, a period or an hour.
* An issue is named the way a person names it, by a date and a time, and the name does not depend
  on how many issues a day the tenant has.
* An agent that reads one answer knows how a run is scheduled and when the next issue is due,
  without reading prose.
* The schedule it is told is the one the tick runs, whatever the tenant's own settings say, and the
  next issue is the minute the tick actually fires.
* A tenant with no schedule, or one that cannot be read, is told so, and the answer guesses nothing.
* ADR-0067's other drivers hold: the token alone names the tenant, the tool reads only and wakes no
  container, and the answer carries nothing of the registry row beyond what this record names: no
  run cap, no AI allowance, no reader's address, no status.

## Considered Options

* Keep `date` and `period`, and put the schedule in the tool's description
* Add a second tool for the schedule
* Keep `date` and `time`, with a list of recent issues to choose from
* One optional `at`, the newest issue saved at or before it, under a `key: value` block
* Return the block as `structuredContent` with an `outputSchema`

## Decision Outcome

Chosen: "one optional `at`, the newest issue saved at or before it, under a `key: value` block".

**ADR-0067's `get_digest(date?, period?)` and its driver that the answer "holds only what the
reader sees on their own digest page" are superseded by this record.** The answer holds what the
reader sees on their own digest page, the link to that page, and the tenant's schedule and its next
issue. Nothing else of the registry row reaches it.

A description is one text for every call and every tenant of a language, so it cannot say that this
tenant has one issue a day, and a client may keep a tool list for minutes (`MCP_LIST_TTL_MS`). A
second tool is what the owner decided against, and an agent has to think to call it, which is what
failed on 2026-12-06. Prose lines in the tenant's language are read by a person well and by an agent
only by understanding them; a block of English identifiers is read at a glance.
`structuredContent` with an `outputSchema` is a considered option and is deferred: whether the
clients the readers use take it is not verified, and the block is plain text any client shows. It
may be revisited once the beta's feedback is in.

### The tool

`get_digest(at?)`. The tool stays one, with its name unchanged. `at` is an ISO 8601 date-time:

* with an offset or `Z`, it is that instant;
* without one, it is the tenant's wall clock, in the time zone below;
* omitted, it is the Worker's clock now, so an agent may call the tool with no arguments.

An argument the tool does not take, `date`, `time` and `period` included, is the tool error that
says the tool takes only `at`. An `at` that is not an ISO 8601 date-time, or not a date the calendar
has, is a tool error that names the value (cut at 64 characters, so a long value is not echoed
whole). A wall-clock `at` in the hour the clocks repeat is its first time; in the hour they skip it
is the same distance after the skip as it was into it.

### What names an issue

An issue's **date** is the `date` column of its `digests` row, as stored; it is not recomputed from
when the row was saved. Its **time** is the `saved_at` of that row, an instant, written on the wall
clock of the tenant's time zone as `HH:MM`. The storage keys of an issue, its date and its period,
are unchanged and the period is never shown in the answer.

The **time zone** is the registry schedule's `timeZone`. When the tenant has no schedule the tick
can keep, or its zone is not one the runtime knows, or the registry cannot be read, the zone is UTC
and the block says `time_zone: UTC`.

### Which issue

Of the issues the reader's site shows, as ADR-0067 decides (`PUBLISHED_ISSUES`), the **newest issue
whose `saved_at` is at or before `at`**, newest saved first. The read is one plain comparison of the
row's `saved_at` as epoch seconds (`TenantDb.digestIssue`), so the issue is found by its real save
time, whatever the schedule was when it was made. The reader's `/` is the same read with `at` of
now.

When there is none, because `at` is before the first issue or the tenant has no issue, the answer is
a tool error with the block, without its `issue` and `issue_url` lines, and a line that says no issue
is saved at or before that time. When issues exist, a second line gives the time of the first one.

### The block

Every answer from `get_digest` that finds its way to the issues, a success or an issue not found,
starts with this block, then a line `---`, then the issue's text. The keys are English protocol
identifiers whatever the tenant's language; the values are plain. An answer for an object that
cannot be read stays the short error it was, and so does one for an argument the tool refuses.

```
as_of: 2026-12-06 16:00
issue: 2026-12-06 07:09
issue_url: https://<reader host>/20261206-1
time_zone: Asia/Taipei
schedule: 07:00 daily
next_issue: 2026-12-07 07:00
---
```

* `as_of` is the instant asked, or now, on the tenant's wall clock, `YYYY-MM-DD HH:MM`.
* `issue` is the issue the answer is about, as above, and is omitted when none was found.
* `issue_url` is the reader's page of that issue, an absolute URL: the origin the MCP request
  arrived on, which is the reader host, and the route of ADR-0029, `/<YYYYMMDD>-<n>`, with `n` the
  number of the stored period (`issueRoute` in `workers/app/src/hosted_pages.js`, the inverse of the
  route the site serves). The period stays a storage detail: it is in the link only as the route's
  own number. A signed-in reader opens it. It is omitted with `issue`, and is `none` for a row whose
  period the site has no route for, which a run never writes.
* `schedule` lists the configured hours, `07:00 daily` or `07:00, 19:00 daily`, written as whole
  hours, which they are ([ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md)). It is
  `none` when the registry holds no schedule the tick can keep, and `unreadable` when the registry
  could not be read, which is not the same as having none.
* `next_issue` is the first stored issue saved **after** `as_of` when there is one, which a past
  `at` has, written as `issue` is. Otherwise it is the schedule's next tick, as below, computed from
  `as_of`. It is `none` when neither exists: no later issue and no schedule, or an unreadable one.

The heading of the digest text names the issue by date and time too: `Cyris digest, 2026-12-06
07:09`, in each catalog language. No catalog key words the block.

### The next issue

The tick runs at the top of every UTC hour and asks `duePeriod` of that instant, so the next tick is
found by asking the same of each UTC hour after `as_of` in turn (`nextIssue`), up to
`LOOKAHEAD_HOURS`. Daylight saving time and a day that skips an hour are then the tick's own: a
02:00 issue on the day the clocks skip it is next due the day after.

That time is **the tick's own minute**: the tick's instant written on the tenant's wall clock, not
the schedule's whole hour. In a zone whose offset is not a whole hour the two differ. For
Asia/Kolkata with 08:00 scheduled, the first tick that finds hour 08 falls at 03:00 UTC, which is
08:30 there, so the block says `2026-12-07 08:30`.

The schedule gives when a run starts. The issue is saved some minutes after the run starts, which is
why an issue's time is later than its scheduled hour. The tool's description says so.

### Why no history, no recent list, and no `date`, `time` or `period`

* **Cyris filters, it does not keep records.** The tool answers what is newest, as of a time, so an
  agent that runs every day reads the day's issue and its link. A way to walk back through past
  issues is a different job, for a later tool or an API, and this record does not start it. An
  earlier `at` exists so an agent can read what was newest then, not to browse.
* **No recent list.** A list of recent issues was there for the agent to copy a date and a time
  from. With one `at` there is nothing to copy, so `recent_issues` and its constant are gone.
* **No `period`.** Whether an issue is a morning or an evening one is a storage key, not a property
  an agent can rely on: a tenant may have one issue a day or, on a self-hosted edition, any number.
* **No `date` and `time`.** They named an issue by a clock hour of a date, which fails when a reader
  changes their schedule and needs the recent list to be usable. `at` finds an issue by when it was
  really saved.

### Rejected

* **The schedule in the tool's description.** It is one text for every tenant, and a client keeps it
  for minutes.
* **A second tool for the schedule.** The owner decided the tool stays one, and an agent has to think
  to call a second one.
* **`date` and `time`, with a list of recent issues.** The shape of the second answer, above.
* **`structuredContent` with an `outputSchema`.** Deferred, as above.

### Consequences

* An agent that calls once a day, with no argument or with the current time, gets the newest issue
  and its link, and knows what else the schedule will bring, and does not wait for an issue the
  tenant does not have.
* No answer says morning or evening, so a tenant that comes to have more issues a day needs no
  change to the tool. Storage is another matter: it still keys an issue by date and period, so more
  than two issues a day is a storage limit this record does not lift, and the reader's route for an
  issue is built from the period's number.
* The schedule is read from the registry on each call, one more read of an object the endpoint
  already reads for the token. Nothing is written.
* A run in progress or queued is not yet an issue. An answer made between the tick and the save
  gives the issue before as the newest, and `next_issue`, when no later issue is stored, has already
  moved past the hour being made: with one issue a day that is the day after, with two it is the
  next hour of the schedule. This is the true state of what a reader can read, and the answer does
  not say a run is under way.
* An issue's `date` is the stored date, and its time is the save time on the tenant's clock, so a run
  that begins before midnight and saves after it is labelled with the earlier date and a time after
  midnight, `2026-12-04 04:05`. The label is the stored date and the saved time, as the issue is
  named everywhere, not a single instant read off the clock.
* A past `at` with no issue stored after it falls back to the schedule's next tick computed from that
  `at`, which may already be past by the clock. It is what the schedule gave at that time; an agent
  that wants what is next now calls with no argument.
* The answer holds the tenant's schedule and a link beside its issue. The reader sees both on their
  own pages, so nothing is disclosed to a party that could not already read it. ADR-0067's text is
  left as it was, with a note at its head that this record supersedes it in part.
* The tool's description, its argument description, its instructions and its errors change in every
  catalog language.

### Confirmation

`workers/app/test/hosted_mcp.test.js`: a call with no argument; `at` with `Z`, with an offset and
with none, on the tenant's wall clock, across a day boundary and in a half-hour zone; the instant of a
save found, a second before not; `at` before the first issue and for a tenant with no issue, with the
block and the first issue's time; `at` after the last; the block of the daily call at 09:00 in
Asia/Taipei, of a later `at`, of a time before the first issue and of a past one; `issue_url` for an
issue, from the request's own origin, and opened by a signed-in reader; `next_issue` from a stored
later issue for a past `at` and from the schedule for a current one; Asia/Kolkata's `next_issue`
08:30; daylight saving time and a skipped hour, in `at` and in `next_issue`; `date`, `time` and
`period` refused, and a bad `at`, naming the value; no schedule and an unreadable registry; two
tenants kept apart; no write and no other field of the registry row; and the tool's name with exactly
`at`. `workers/app/test/tenant_db.test.js` holds the read of the newest issue saved at or before an
instant, the first issue saved after it, and the first there is; `hosted_pages.test.js` holds the
route `issueRoute` makes against the one the site serves.
