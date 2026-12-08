---
status: accepted
date: 2026-12-08
decision-makers: "the owner"
---

# A hosted tenant keeps a record of how its reader reads, and a de-identified copy of it leaves daily

## Context and Problem Statement

The hosted service knows what a tenant's reader votes on and what their issues hold. It does not
know whether an issue was opened, how long it was read, how far down it was read, or whether a
reader's AI tool read it instead of the reader. The owner wants to see how each issue is read, to
improve the service, and wants to hand the same record to a business-intelligence (BI) platform
later.

That is a new kind of personal data about a reader, and it touches six standing decisions:
where a tenant's data lives ([ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md)),
what a page may do ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md),
[ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md)), what the
operator may read ([ADR-0056](0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)),
what a deletion removes
([ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)), the privacy policy's
text, and the read-only MCP endpoint
([ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)). What is
recorded, where does it live, what leaves the tenant, and what does the policy say?

## Decision Drivers

* A reader's data goes with their account. What stays must not be traceable to them.
* Nothing may record where a reader goes after the page, or who they are to a third party.
* A page is sandboxed with no origin and almost no network
  ([ADR-0033](0033-hosted-readers-sign-in-with-a-mailed-link.md)), and that is to stay true.
* The operator must be able to ask the same questions every week and get comparable answers.
* The policy must say what the service does on the day it does it.

## Considered Options

* A record in each tenant's own object, read by the operator through `/query`, with a de-identified
  daily copy in a separate bucket for a later BI platform
* A third-party analytics script on the page
* Cloudflare Analytics Engine, written by the Worker
* A single table in the registry, with a tenant id on each row

## Decision Outcome

Chosen option: "a record in each tenant's own object, with a de-identified daily copy in a separate
bucket".

**What is recorded.** For each time an issue is read: when it was opened, how long the page was in
the foreground, which layers of the page were reached and which were finished (stories, topics and
glance), how many links were opened, and the time an AI tool read it. The row is made by the
Worker as it serves the page and raised when the page reports back, so a page that never reports
leaves its opening and nothing else. A read over MCP leaves one row too, when `get_digest` answers an issue and not before: the Worker
writes it from the answered issue's `digests` row at its own clock, with no time read, layers or
clicks, because nothing reports back. A call that answers no issue (an error, no issue as of the
time asked, a token that opens nothing, a tenant that is paused or pending deletion) and every other
MCP method and tool write none, and a record that fails leaves the MCP answer as it would have been.
A page already rendered is not rendered again, so an issue
published before this decision has the opening row and nothing more.

**How many rows a day.** A tenant's table takes at most 50 rows a UTC day of channel `page`, the cap
judged in the statement that writes the row, and for channel `mcp` at most one row for the same
issue in the same UTC day, judged in its statement too. Past the cap, or for an issue already read
over MCP that day, the page or the answer is served as ever and writes nothing; the channels are
separate so that an agent polling cannot close the day to the reader's own openings.

The numbers come from the size the record may reach, since it lives and dies with the account and is
never pruned, and the backup and the export are bounded (`MAX_DUMP_BYTES`, 32 MiB less 64 KiB,
compressed). A row is about 320 bytes as a dump line and about 40 to 60 compressed, measured on rows
with random ids; 64 is taken. The two channels summed, a tenant takes at most 50 of `page` and, for an
agent that reads its latest issue, 2 of `mcp` (a hosted tenant has one or two digest times), 52 a
day. Ten years of that is about 190 thousand rows, about 12 MB compressed, a little over a third of
the bound. 50 openings a day is well above a reader's day. An agent that asks for older issues takes
one row for each distinct issue each day, which grows with the tenant's age (at most 2 a day of age);
one that walks the whole history every day is not held by this rule, and the bound would have to be
looked at again for a tenant whose agent does.

**What is not recorded.** The address of an article or of any link that was opened, the reader's IP
address, and anything about their device. A click is counted, never named. The policy says so
(`privacy.kept_digest`), and the page's script has no reason to send any of it.

**Where it lives, and for how long.** In the tenant's own object, in `reading_views`
(`hosted_schema.sql`), under the tenant's database like its votes. It lives and dies with the
account: a deletion empties it with the rest of the database
([ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md)), and the daily
backup holds it for as long as it holds the rest. The registry holds none of it, so no row of
reading carries a tenant id outside its tenant.

**Channels are kept apart.** Every row names a `channel`: `page` for an issue page opened in a
browser, and `mcp` for a read over the MCP endpoint
([ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md)), which is
the reader's AI tool and not the reader. The two are never summed. A reading by an agent says that
the issue was fetched, not that anyone saw it.

**A de-identified copy leaves each day.** Once a day the service copies the reading rows of every
tenant into a separate R2 bucket, with nothing that names the tenant, the reader, their address or
the digest's id, and only the date and the time of day of an opening (`privacy.use_followed`). The
copy is what the policy calls the de-identified record. The policy does not say it cannot be traced
back to a reader, which no one can promise of a date and an hour; it says what the record leaves
out, the reader's email address, the digest's newsletter address and the digest's id, and that it is
not deleted with the account (`privacy.deletion_left_deidentified`). A row is marked copied in its tenant's object before the copy is written, so in
normal running, and when the tick is run again, it is copied once. The backup is taken before the
copy in the same tick, so a backup restored into a tenant brings back the rows it held unmarked, and
the next copy takes those again; the order is not changed for this. The bucket is not the backup bucket and
has no retention rule of the backup's. A BI platform that is added later takes this copy alone and
never reads a tenant's object. That platform is a new category of recipient: before it is given
anything, the policy's list of recipients names it and the readers are mailed first, as `privacy.changes` says.

**Self-hosted and local installs record nothing.** The record is the hosted Worker's. A self-hosted
Worker, a `docker compose` install and `uv run` serve pages that do not report and no route that
would take a report.

**No third-party analytics, and no Analytics Engine.** A third-party script on the page would need
a network edge the sandbox does not give, would hand a reader's reading to a company the policy
cannot name by category without naming its product, and would sit outside the tenant's object, so a
deletion could not reach it. Analytics Engine is written by the Worker and is not a script, but it
keeps its data for a fixed three months
(<https://developers.cloudflare.com/analytics/analytics-engine/limits/>), which does not match a
record that lives and dies with the account. The tenant's object keeps the record as long as the
account lives and deletes it with the account. The policy's cookie section says the pages carry no third-party analytics tool, and that the
service records its own.

**How the operator reads it.** Through the existing `/query` route, with a fixed set of read-only
statements in `docs/hosted-tenants.md`, each separated by `channel`. The operator's access is
recorded by [ADR-0056](0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md)'s rule, as any query is, and the policy tells the reader that the operator
queries it routinely (`privacy.operator`).

**What changes in [ADR-0039](0039-a-hosted-vote-is-queued-by-the-worker-and-applied-by-the-run.md).**
Two points. A page served with a token could reach one URL, `/api/vote`, and may now reach two,
`/api/vote` and `/api/read`; every other response and the operator's copy of a page keep
`connect-src 'none'`. And the token is no longer only a vote's credential: the page also reports
its reading with it, in the body of the request, because a beacon sent as the page closes can carry
no header. A stolen token can therefore write a reading row for the tenant it was made for, as it
could already cast a vote. The row's size is bounded and a value only grows, so a token can raise a
reading's counters up to those bounds and cannot lower them or name another tenant's row. The rest
of that ADR stands.

**No 7-day notice.** The policy's change clause (`privacy.changes`) mails readers at least 7 days
before a change that affects how their data is collected or used. When this ships there is no
regular reader, only the owner and the operator's own trial tenants, so no one is owed the notice and it
is not sent, and the policy's date moves to the day it ships (`hosted_legal.json`, `updated`). The
owner decided this on 2026-12-08. From the first real reader on, the clause applies to any further
change as before.

### Consequences

* Good, because the record leaves with the account by construction, and what stays outside the
  tenant's object holds no email address, newsletter address, digest id or tenant name.
* Good, because no third party sees a reader read, and the page's reach grows by one URL.
* Good, because the operator and a later BI platform read the same shape.
* Bad, because a page's token now authenticates a second write, and its holder can raise a reading
  row's counters within the stated bounds for the token's 12 hours.
* Bad, because the de-identified copy is the one thing that outlives an account, and its
  de-identification is a property of what the copy leaves out. A field added to the copy later
  must be argued against the policy, not just added.
* Bad, because an issue rendered before the page could report has no duration, click or layer,
  so the first weeks of data under-count them.
* Neutral, because a read over MCP is counted but says nothing about whether the reader saw it.

### Confirmation

* `workers/app/test/hosted_legal.test.js` holds the policy's sentences: the cookie section's, the
  record in *What we keep*, the use, the operator's routine query, the item among what remains
  after a deletion, and the page's date.
* `workers/app/test/hosted_vote.test.js`, `hosted_pages.test.js` and `reading_script.test.js`, with
  `tests/test_html_digest.py`, hold what a row holds, what the page reports and the two URLs a
  token's page may reach.
* `docs/hosted-tenants.md` holds the operator's fixed statements; none selects a link address, an
  address or a device, because the table has none.

## Pros and Cons of the Options

### A record in each tenant's own object, with a de-identified daily copy

* Good, because deletion, backup and isolation are the tenant's own.
* Good, because the operator needs no new tool.
* Bad, because a BI platform needs a copy made on a schedule, and that copy is a second place.

### A third-party analytics script on the page

* Good, because it is quick and its dashboards exist.
* Bad, because the sandbox would need to let the page reach another site, the policy would name a
  new recipient and its data would stay after a deletion.

### Cloudflare Analytics Engine

* Good, because it needs no table.
* Bad, because it keeps its data for a fixed three months, not for the life of the account.

### A table in the registry

* Good, because one query reads every tenant.
* Bad, because every row would carry a tenant id outside its tenant, which a deletion would have to
  find, and the registry is what
  [ADR-0059](0059-a-deleted-hosted-tenant-keeps-only-its-operating-record.md) keeps.

## More Information

* The policy's text is `privacy.*` in `src/cyris/locales/en.json` and `zh-Hant.json`, and its date
  is `updated` in `workers/app/src/hosted_legal.json`.
* The route and the table are `workers/app/src/hosted_read.js` and
  `src/cyris/adapters/store/hosted_schema.sql`. The layers, the MCP channel and the daily copy are
  separate changes that ship in the same deploy as this text; until they do, the policy describes
  what the service is about to do.
