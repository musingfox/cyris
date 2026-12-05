---
status: proposed
date: 2026-12-06
decision-makers: ""
---

# An MCP answer opens with the issues to read and the digest's schedule

## Context and Problem Statement

[ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md) gave a
hosted tenant's reader one tool, `get_digest(date?, period?)`. On 2026-12-06 a tenant that was
scheduled one issue a day was asked for its digest, and its AI tool answered that the evening issue
was not out yet. No evening issue would ever come. The tool's only word on periods was that a
`period` is `morning` or `evening`, so the agent could not tell a tenant with two issues a day from
one with a single issue, and could not say when the next one was due.

The same day the owner decided: the tool stays one, its parameters stay as they are, and each answer
opens with the list of issues and the schedule.

A tenant's schedule is a pair of columns of its registry row, `digest_times` and `timezone`
([ADR-0032](0032-hosted-runs-wait-in-a-queue-the-registry-holds.md)). It is the registry's, never
the tenant's own settings, which the tenant's run container can rewrite, and the hourly tick reads
it (`registrySchedule`, `workers/app/src/run_queue.js`). A hosted tenant holds one hour, or two when
the operator allows them ([ADR-0042](0042-a-hosted-tenant-makes-one-digest-a-day-unless-allowed-two.md)),
and its single hour's issue is always stored as `morning`.

ADR-0067's decision drivers say the tool's answer "holds only what the reader sees on their own
digest page". A digest page shows the issue and the archive of issues. The schedule is on the
reader's settings page, not on a digest page, so the answer this record wants is outside that
driver.

## Decision Drivers

* An agent that reads one answer knows which issues can be read, how many a day the tenant has and
  when the next one is due.
* The schedule it is told is the one the tick runs, whatever the tenant's own settings say.
* A tenant with no schedule is told so, and the answer guesses nothing.
* ADR-0067's other drivers hold: the token alone names the tenant, the tool reads only and wakes no
  container, and the answer carries nothing of the registry row beyond what this record names.
* The tool and its arguments stay as they were, so a client configured for them needs no change.

## Considered Options

* Keep the driver, and put the schedule in the tool's description
* Add a second tool for the schedule
* Relax the driver to the reader's own digest and schedule, and put them at the head of the answer

## Decision Outcome

Chosen: "relax the driver to the reader's own digest and schedule, and put them at the head of the
answer".

A description is one text for every call and every tenant of a language, so it cannot say that this
tenant has one issue a day, and a client may keep a tool list for minutes
(`MCP_LIST_TTL_MS`). A second tool is what the owner decided against, and an agent has to think to
call it, which is what failed on 2026-12-06.

ADR-0067's driver becomes: **the answer holds only what the reader sees on their own digest page
and on their own settings page's schedule.** It stays true that an answer holds nothing of another
tenant and nothing of the registry row but the schedule: no run cap, no AI allowance, no spend, no
reader's address, no status.

### What the answer says

Every successful `get_digest` answer puts these lines after the line that says the issue is outside
sources' content and before its counts, and an answer that finds no issue appends the same lines
after its own text (`workers/app/src/hosted_mcp_schedule.js`, worded by the `mcp.schedule_*` keys of
the UI catalogs, in the tenant's language):

* the newest issues, by date and period, newest first, as many as `MCP_RECENT_ISSUES` (an answer
  that lists the newest issues already, as one that finds none does, does not list them twice);
* how many issues a day the tenant has, the hour of each and the time zone. A tenant with one hour
  is told it has one issue a day, a `morning` issue, and no evening issue;
* the next issue, with its date in the tenant's zone, its hour and its period.

A tenant with no schedule the tick could keep is told it has none, and the answer says no next
issue is expected. When the registry cannot be read, the answer says the schedule could not be read,
which is not the same as having none, and still answers the issue.

### The next issue

The tick runs at the top of every UTC hour and asks `duePeriod` of that instant, so the next issue
is found by asking the same of each coming UTC hour in turn (`nextIssue`), up to `LOOKAHEAD_HOURS`.
Daylight saving time, a zone whose offset is not a whole hour and a day that skips an hour are then
the tick's own: a 02:00 issue on the day the clocks skip it is next due the day after.

### The period parameter

`period` is needed only when the tenant has two issues a day. The tool's description and its
`period` parameter say so, and that every answer begins with the issues, the schedule and the next
issue. The parameter's name, type and values, and the way an issue is chosen, do not change.

### Consequences

* An agent no longer waits for an issue the tenant does not have, and can say when the next comes.
* The schedule is read from the registry on each call, one more read of an object the endpoint
  already reads for the token. Nothing is written.
* The answer holds the tenant's schedule beside its issue. The reader sees both on their own pages,
  so nothing is disclosed to a party that could not already read it, but the digest-page-only driver
  of ADR-0067 no longer holds as written. Its text is left as it was, and this record, once
  accepted, is what a reader of ADR-0067 is pointed to.
* An issue that comes later than its hour, as a run waits in the registry's queue, is due by its
  hour, and an answer made in between does not yet list it. The tick, not this answer, is what starts it.
* The tool description is longer by one sentence.

### Confirmation

`workers/app/test/hosted_mcp.test.js`, *the schedule an MCP answer opens with*: one issue and two
issues a day, no schedule, a next issue on the same day and across midnight, daylight saving time
and a skipped hour, the answer to an issue not found, two tenants each seeing only their own, no
other field of the registry row, no write, and the tool's name and arguments unchanged.
