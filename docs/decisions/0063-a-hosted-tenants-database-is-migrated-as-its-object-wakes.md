---
status: accepted
date: 2026-12-02
decision-makers: "the owner"
---

# A hosted tenant's database is migrated by its own Durable Object as it wakes

> Amended by [ADR-0107](0107-a-step-may-add-a-column-to-a-hosted-tenants-newsletter-queue.md) (2026-12-17), itself superseded by [ADR-0110](0110-the-inbox-gives-no-notice-for-an-unread-forward.md) (2026-12-18): no step touches the newsletter queue again; two columns the reverted steps added stay on the tenants they reached.

## Context and Problem Statement

[ADR-0016](0016-version-table-schema-migrations.md) changes an existing database with versioned
steps recorded in `schema_migrations`, run on every boot after `schema.sql`. On the hosted edition
each tenant has a database of its own, a SQLite Durable Object
([ADR-0028](0028-one-sqlite-durable-object-per-hosted-tenant.md)), so a schema change has N
databases to reach. Until now only a tenant's run applied the steps, at its container's boot
(`bootstrap.load_effective_config`). The hosted Worker reads and writes the same database outside
any run: the hourly poll writes the RSS buffer, the email() handler the newsletter queue, the vote
route the vote queue, and the settings page reads and writes `settings` and `sources`. After a
deploy that changes the schema, each of those met the old shape until that tenant's next run.

The tenant-onboarding card asks for the steps to reach an existing tenant before its next access,
with the choice between doing it as the object wakes and doing it as an operator's batch written
down with its reason.

## Decision Drivers

* An existing tenant's database is on this build's schema before any entry reads or writes it,
  whatever reaches it first: a run, the tick, a mail, a vote or the settings page.
* ADR-0016's rules hold unchanged: one list of steps, each run once, a failed step stops the run,
  unrecorded, and nothing runs against a shape a step does not expect.
* One list of steps, not one per runtime: the Python boot and the Worker cannot drift.
* A failed migration does not lock the operator out of the tenant: the backup still exports it, the
  report still counts its tables and the delete still empties it.

## Considered Options

* On wake: the `TenantDb` constructor applies both schemas and every pending step, synchronously,
  before any event is delivered.
* An operator's batch: a route or a tick step that walks every tenant and migrates each.
* Leave it to each tenant's next run, as before.

## Decision Outcome

Chosen option: "on wake", because it is the only one that holds the first driver by construction.
The runtime delivers no event to a Durable Object before its constructor returns, so a step the
constructor runs is done before the first entry of that wake, whichever entry it is, and the
object stays in memory between entries, so it costs one read of `schema_migrations` per wake. A
batch leaves a window between a deploy and the batch in which the new Worker meets old databases,
and walking N objects is N Durable Object calls from one invocation, which the tick already spends
on polls (ADR-0031). The next run leaves that window open for up to a day.

* The steps move from `migrations.py` to `src/cyris/adapters/store/migrations.json`, which
  `migrations.py` and `workers/app/src/tenant_migrations.js` both read.
* The object migrates only when it holds a tenant's schema (`schema_migrations` exists). An object
  never seeded, an erased one and one waiting for a restore stay empty, so a restore still finds no
  table and an erased object stays empty.
* Each step runs in one transaction, so a step that fails leaves none of its writes; the run's
  boot still applies the steps over the gateway, where they are already recorded and run nothing.
* A failed step is logged and kept. Every entry that reads or writes the tenant's tables tries the
  migration again first and, while it still fails, refuses with the step's reason: a query, a poll,
  a settings or sources read or write throws it, and a vote is refused 503. `tables()`,
  `exportDump()` and `erase()` read no table's shape and still answer. A newsletter is stored all
  the same: the queue is `hosted_schema.sql`'s `newsletters`, which no step touches, and a refused
  mail would be dropped for good, since the email() handler never rejects one (ADR-0034); a test
  holds every step to leaving that table alone, so a step that changes it must decide again.
* A dump restored into an object is migrated before the next entry reads it, as a wake would.

### Consequences

* Good, because no Worker code reads a tenant's database on a shape older than its own: the poll,
  the vote queue, the mail queue and the settings page all run after the constructor.
* Good, because a tenant restored from an older export, or one not woken for months, is brought up
  to date at its first access with nothing for the operator to run.
* Bad, because every wake runs `schema.sql` and `hosted_schema.sql`, about 30 `CREATE ... IF NOT
  EXISTS` statements, and reads `schema_migrations`, as every run's boot already does.
* Bad, because a step that cannot run on one tenant stops that tenant's runs, votes and pages
  until it is fixed, its mail waiting in its queue; the log line `tenant schema not migrated`
  names the step.
* Neutral, because ADR-0016's hazard holds here too: `schema.sql` runs before the steps, so it must
  not index a column a step adds.
* Neutral, because a run's container and the Worker each read the step list from their own build:
  they deploy together, and `migrations.json` only ever has steps appended, so neither meets a step
  the other knows under another id.

### Confirmation

`workers/app/test/tenant_migrations.test.js` runs each rule against the object over local SQLite:
an old tenant's database is migrated, its rows rewritten, before any entry; an old and a fresh one
end with the same tables and columns; an empty or erased object stays empty; a second wake runs
nothing; a restored old dump is migrated before the next entry; an added step runs once; a failed
step stops the run, keeps none of its writes and refuses every table entry but the mail queue's
until a later try succeeds, while the export, the counts and the erase still answer.
`tests/test_schema_migrations.py` holds `MIGRATIONS` to `migrations.json`.

## Pros and Cons of the Options

### On wake

* Good, because it holds "before the next access" for every entry at once.
* Good, because it needs no operator step after a deploy.
* Bad, because a failure is met by the first access rather than by the operator first.

### An operator's batch

* Good, because the operator sees every failure in one answer.
* Bad, because the window between the deploy and the batch is open, and a tenant restored or
  created after the batch is missed until the next one.
* Bad, because N Durable Object calls from one invocation, on a deployment that adds tenants.

### Leave it to each tenant's next run

* Good, because nothing changes.
* Bad, because the Worker meets the old shape for up to a day after every schema change.

## More Information

* `docs/architecture.md` §4 names `migrations.json` as the steps' home and §6 the boot order.
* The registry migrates its own tables the same way, in its constructor (`ADDED_COLUMNS` in
  `workers/app/src/tenant_registry.js`, ADR-0030).
