---
status: accepted
date: 2026-11-30
decision-makers: ""
---

# Operator accesses are recorded in the registry before they act

## Context and Problem Statement

`POST /hosted/tenants/<tenant>/query` runs any SQL on a tenant's database (ADR-0036), and the
other operator routes of `workers/app/src/hosted_router.js` read or change tenant data too: seed,
report, page, restore, the schedule and budget, the newsletter address and sources, invite,
revoke, members, run, poll, and the spend list and backup that reach every tenant. Until now
nothing recorded who did what. Workers Logs keeps a request for 7 days (`log_days` in
`workers/app/src/hosted_legal.json`), too short for an audit log, and a log cannot be backfilled,
so it has to exist before the closed beta's first reader arrives.

Every operator route passes one point in `route()`: after `accessRefusal` has admitted an identity
the operator list names (ADR-0037) and before any route branches. Where does the record live,
what does it hold of a `/query`, and what happens when it cannot be written?

## Decision Drivers

* A record must never be missing for an access that was made, and none can be added afterwards.
* No operator route, `/query` above all, may delete or rewrite a record.
* The log must not copy a reader's data into a table that outlives the reader's deletion
  (`privacy.deletion` promises it within `deletion_days`).
* The log is backed up with what it records, and adds no binding, secret or account step.

## Considered Options

* Storage: a table in the registry Durable Object (`tenant_registry.js`)
* Storage: a separate Durable Object for the log alone
* Storage: D1, R2 or Analytics Engine
* Storage: a table in each tenant's own Durable Object
* For `/query`: the SQL text; a SHA-256 of it; the statement's shape, its literals replaced
* On a failed write: refuse the request; or act and record afterwards (`waitUntil`)

## Decision Outcome

Chosen option: "a table in the registry Durable Object", holding a `/query` as its statement's
shape, written before the route acts, and a request whose record cannot be written is refused,
because the registry is already the one place the operator's routes read the deployment's own
state, it is in the daily backup, and nothing a tenant or `/query` can reach holds it.

* **Where.** `audit_log` in the registry (`workers/app/src/hosted_audit.js`, created by
  `REGISTRY_SCHEMA`): an `AUTOINCREMENT` id, the time, the Access identity (the operator's email,
  lower-cased, or the service token's Client ID), the tenant the path names or null for a route
  that reaches every tenant (`/hosted/spend`, `/hosted/backup`), the other tenant whose data the
  route reads (`from_tenant_id`, a restore's source), the method, the path with its query string,
  and for `/query` the statement's shape. The registry's export in the daily backup
  (`hosted_backup.js`) carries it.
* **What a `/query` leaves.** `statementShape` keeps the verbs, tables and columns and replaces
  every string, blob and number literal and every comment; the bound `params` are never recorded.
  A quoted token, `"..."`, `` `...` `` or `[...]`, is kept only when it is closed and its content
  is shaped as a name (`[A-Za-z_][\w$]*`); any other is masked as a string, and so is an unclosed
  one. SQLite reads a double-quoted text that names no column as a string, and the record is
  written before SQLite parses the statement, so a value in double quotes would otherwise stay
  400 days even when the statement is refused. A bare word is kept only when it is shaped as a
  keyword, a name (qualified or not) or a bound parameter; any other, a number or a value such as
  `ana@example.com`, is masked. A backslash escapes the next character inside a single-quoted
  string, as SQLite's does not, so `'O\'Brien'` is masked whole. Without the tenant's schema a
  value written as a single word, quoted or bare, cannot be told from a column name, so `"ana"`
  and `ana` are kept; a value belongs in single quotes or in `params`.
  The text would say what was read but copy a reader's address or an article into a table kept
  400 days, past a deletion; a hash says nothing on its own, and the hash of a short value such
  as an email is confirmable by anyone who guesses it. The shape answers "what did the operator
  read or change" without holding the values.
* **Before the effect, and fail closed.** The record is awaited before any route acts; a write
  that throws or is refused answers 503 and the route never runs. Recording afterwards would let an
  access happen with no record when the registry fails, which a log that cannot be backfilled
  must not allow. A request Access or the operator list refuses is no access and leaves no record.
  A request the router later refuses for its method or as cross-site is recorded: it came from an
  admitted identity, and a cross-site post carrying the operator's sign-in is worth seeing.
* **Append-only by construction.** The registry's only statements on `audit_log` are its INSERT and
  the retention's DELETE by age; no route changes a row, and `/query` answers from the tenant's
  own object, which has no such table. `GET /hosted/tenants/<tenant>/audit` lists a tenant's
  records and the every-tenant ones, oldest first, for any tenant id, registered or not, and that
  read is itself recorded.
* **Retention.** `AUDIT_KEPT_DAYS`, 400 days, grade A beside the constant: a year of accesses
  and the longest answer to a reader's request about them. Each write clears older rows.
* **A restore is listed under both tenants.** It fills the new id the path names and reads the whole
  export of its `from=` tenant, so its one row names both, `tenant_id` and `from_tenant_id`, and
  each tenant's list shows it. One row and not two, so one access keeps one id and one time; a
  column and not a match on `path`, which would depend on the query string's encoding and order.
* **Not recorded.** The waitlist routes, which reach no tenant's data, and a path no route serves.
  Nor is a backup copy read straight from R2 with the account's own credentials
  (`docs/hosted-tenants.md` step 11.2): it never reaches the Worker. `privacy.operator` names only
  accesses through the service's operator tools, and says such a read is not recorded.

### Consequences

* Good, because every access past Access leaves one record before it acts, or does not happen.
* Good, because the log is in the backup the registry already has, with no new binding or step.
* Good, because a deleted reader's values reach the log through a `/query` only as a value written
  as a single word, which `privacy.operator` says can stay.
* Bad, because a registry that cannot be written stops every operator route that reaches tenant
  data, the restore drill and the backup route included, until it can.
* Bad, because the statement's shape alone cannot prove which rows a `WHERE` with values matched.
* Bad, because every recorded access is one more call on the one registry object.

### Confirmation

`workers/app/test/hosted.test.js` ("the hosted Worker's audit log at the operator's door")
records each route family once, before it acts, refuses on a failed write, and records nothing a
refused sign-in asked for. `workers/app/test/hosted_audit.test.js` holds the statement shape, the
retention, the guard that the registry's only writes to the table are the INSERT and the DELETE by
age, and that `/query` cannot reach the table. `workers/app/test/hosted_backup.test.js` restores
the log from the registry's export.

## Pros and Cons of the Options

### A table in the registry Durable Object

* Good, because only the hosted Worker holds the binding, and no run container reaches it (ADR-0030).
* Good, because the daily backup already exports it.
* Bad, because it shares the registry's single-threaded object with the run queue and sign-in.

### A separate Durable Object for the log alone

* Good, because the log's load and failures are its own.
* Bad, because it needs a new binding, a migration and its own export in the backup, for a log of
  a handful of operator requests a day.

### D1, R2 or Analytics Engine

* Good, because each is a store Cloudflare manages apart from the Worker's objects.
* Bad, because D1 brings back a database the hosted deployment does not use and its token;
  R2 has no append or query and Analytics Engine samples and keeps 3 months, neither an audit log.

### A table in each tenant's own Durable Object

* Bad, because `/query` writes that database, so the operator could rewrite the record of their
  own access, and a run container's gateway reaches it too.

## More Information

* The product owner accepted the 400-day period (`AUDIT_KEPT_DAYS`) on 2026-12-01, and had
  `privacy.operator` say that a value the operator writes as a single word can stay in a record. No
  reader notice was needed: the service had no readers yet.
* ADR-0030 (the registry), ADR-0036 (`/query`), ADR-0037 (the operator list), ADR-0041 and
  ADR-0045 (the backup).
