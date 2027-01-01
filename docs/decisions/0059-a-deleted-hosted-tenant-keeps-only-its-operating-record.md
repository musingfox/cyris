---
status: accepted
date: 2026-12-01
decision-makers: "the owner"
---

# A deleted hosted tenant keeps only its operating record

> Amended by [ADR-0128](0128-the-operator-is-handed-a-test-readers-sign-in-link.md) (2027-01-01): a test account's address, which the Worker made under `.invalid`, stays in the registry's `test_accounts` after its tenant's deletion.

> Amended by [ADR-0061](0061-a-hosted-reader-deletes-their-account-after-a-grace-period.md) (proposed, 2026-12-02): the hourly tick also deletes a tenant, this way, when its reader's own grace period ends.

> Amended by [ADR-0067](0067-a-hosted-tenants-digest-is-read-over-mcp-with-a-bearer-per-tenant.md) (proposed, 2026-12-05): *What goes* also takes the tenant's MCP token's row of `mcp_tokens`, in the same turn as its members, so the token opens nothing after the deletion.

## Context and Problem Statement

The privacy policy promises that a reader's data is deleted within `deletion_days` (30,
`workers/app/src/hosted_legal.json`) of their request, of the operator ending their access, or of
`inactive_months` without a sign-in (`privacy.deletion`, `privacy.retention`). Until now nothing
deleted a hosted tenant. The runbook had the operator revoke the reader, empty the tenant's
database through `/query` statement by statement, revoke its newsletter address and pause it: a
manual sequence that is easy to get wrong and leaves a paused tenant that `register` could resume.

A hosted tenant's data lives in three places: its own SQLite Durable Object (ADR-0028), its rows in
the operator's registry (ADR-0030), and its daily exports in R2 (ADR-0041, ADR-0045). What does a
deletion remove from each, what does it keep, what becomes of the tenant's id, and may a deleted
tenant's export still be restored?

## Decision Drivers

* A reader's personal data is erased on request (GDPR Art. 17; Article 11 of Taiwan's Personal
  Data Protection Act), within `deletion_days`.
* What stays after a deletion is what `privacy.deletion` lists: the backups until they expire, the
  run records, AI spend and schedule the registry holds under the digest's id, and the record of
  each operator access, none of which holds an email address.
* A tenant id names the tenant's Durable Objects and its daily exports in R2 (`<date>/<id>.jsonl.gz`),
  and is the key of its `runs`, `spend_rollup` and `audit_log` rows.
* The audit log keeps an access 400 days, also after a deletion, and records it before it acts
  (ADR-0056).
* Mail to an address that no tenant holds is dropped silently, never rejected (ADR-0034).
* An operator's mistaken deletion should stay recoverable while a backup holds the tenant.

## Considered Options

* Status: a new permanent status `deleted`; delete the tenant's `tenants` row; reuse `paused`
* R2: leave the exports to the bucket's lifecycle; delete the tenant's exports at once
* Restoring a deleted tenant's export: allowed into a new id; refused in code

## Decision Outcome

Chosen options: "a new permanent status `deleted`", "leave the exports to the bucket's lifecycle"
and "allowed into a new id", because together they erase every row that holds a reader's address
or lets a reader or a mail in, keep exactly the operating record the policy lists, keep the id
pointing at the one tenant it was made for, and leave a mistaken deletion recoverable for as long as
the policy already says a backup lives.

* **The status.** `DELETED` in `workers/app/src/tenant_status.js`, graded A with the others. Only
  the registry's `deleteTenant` sets it; `register` takes neither the status nor the id of a tenant
  that holds it, so the status never changes again and the id is never registered again: `register`
  answers it 400, and `restore` into the id 409, since the id is still registered. Every tenant route
  but `deletion`, `delete` and `audit` answers a deleted tenant 410, the tick neither polls nor
  schedules it, the daily backup does not export it, and its run object refuses a start for a
  tenant that is not active.
* **What goes.** In one synchronous turn of the registry: the tenant's `members`, `invites` (with
  any link to one of its members' addresses), `sessions`, `sign_in_asks` and `inbound_addresses`,
  and its `spend_reports`, the day's report ids that would expire within a day anyway. Then the
  tenant's own object is emptied with `storage.deleteAll()` (`TenantDb.erase`), every table with
  it, its newsletter and vote queues included. The registry goes first, so nothing looks the tenant
  up after it; but a mail or a vote looked up just before, an operator request in flight, or a run
  whose row the queue already holds `lost` while its container still runs can reach the object
  after it is emptied, and the hosted schema would come back with them.
* **The emptied object refuses every later write.** `erase` sets a flag before its first await and
  leaves an `erased` key in the object's own key-value storage after `deleteAll()`; the object reads
  it under `blockConcurrencyWhile` whenever it starts. While it is set, every entry that could
  create a table refuses: `query` (the run's gateway, the operator's routes), `pollRss`,
  `receiveNewsletter`, whose refusal the email handler drops as silently as any other (ADR-0034),
  `recordVote` and `restoreDump`. Every other write needs a table the tenant's schema made, so it
  refuses as not seeded. The guarantee holds by construction, whatever the timing. A key, not a
  table, because a key is in no tenant table count and no dump. A deletion cut short between the
  registry and the object, or between `deleteAll()` and the marker, is finished by deleting again,
  which is safe and leaves the marker.
* **What stays.** The `tenants` row, as `deleted`, with its schedule, run cap and allowance; its
  `runs`; its `spend_rollup`; and its `audit_log` rows, the deletion's own two requests among them.
  These are the operating record `privacy.deletion` lists, and none of them holds an email address,
  provided the tenant id was not derived from the reader's name or address: the runbook forbids
  that, since the id is what outlives the deletion.
* **The id is never reused.** A new tenant under the same id would inherit the old tenant's runs,
  spend and audit history, which would then describe someone else, and its exports would share
  the old tenant's R2 keys until those expire.
* **A held run refuses it.** A deletion while a run is starting or running answers 409: that run's
  container could write rows back into the database the deletion empties.
* **R2 is not touched.** The exports expire by the bucket's lifecycle rule, `backup_days` (30)
  after upload, and R2 removes an expired object typically within `backup_removal_hours`, as
  `privacy.retention` already says. Deleting a tenant's exports would give the Worker a write path
  into the bucket that nothing else needs, across one folder per day. The operator's command reads
  R2 only to print the tenant's last export, the date it expires, and the day R2 has removed it by.
* **Restore stays open for the operator's mistakes.** `restoreExport` still takes a deleted tenant
  as its source, and only into a new id, since the deleted id is still registered. That a tenant
  deleted at a reader's request is never restored is a runbook rule (`docs/hosted-tenants.md`, *The
  privacy policy and terms*), not code: the code cannot tell why a tenant was deleted.
* **Mail to a former address.** With its `inbound_addresses` rows gone, the address names no
  tenant, so the email handler takes the existing "no such address" path: dropped, no
  `setReject`, forward or reply, and no tenant's object reached.
* **The operator's door.** `GET /hosted/tenants/<tenant>/deletion` shows what a deletion removes,
  and `POST /hosted/tenants/<tenant>/delete` does it, on the operator host behind Access like every
  other tenant route; each is recorded in the audit log before it acts, and a failed record
  refuses it (ADR-0056). `scripts/hosted.sh delete-tenant TENANT` prints the counts, asks for the
  tenant id again, then deletes. It is not `delete`, which tears down the whole Worker.

### Consequences

* Good, because one command erases a tenant's personal data within `deletion_days`, leaving only
  what the policy lists and the backups until they expire.
* Good, because runs, spend, audit records and exports keep naming the one tenant they were made
  for.
* Good, because an operator's mistaken deletion can be undone into a new id for `backup_days`.
* Bad, because a deleted tenant's data stays in R2 for up to `backup_days` and about a day more,
  and only the runbook stops a restore of a tenant deleted at a reader's request.
* Bad, because a deleted tenant's row stays in the registry for good, and its id is never freed.
* Bad, because a tenant with a run in progress cannot be deleted until that run ends.

### Confirmation

`workers/app/test/tenant_registry.test.js` ("the registry's deletion of a tenant", and the
operator routes over the registry) holds what goes and what stays, that no session or sign-in
opens again, that `register` refuses the id, that every other route answers 410, that the tick
skips the tenant, that a held run refuses the deletion, and that deleting again is safe.
`workers/app/test/tenant_db.test.js` holds that `erase` leaves no table, and that a mail, a vote,
a query or a gateway write after it, also once the object is evicted, leaves none.
`workers/app/test/hosted_inbound.test.js` holds that a former address takes the unknown-address
drop, and that a mail looked up before the deletion and stored after it is dropped with no row.
`workers/app/test/hosted_backup.test.js` holds that the backup skips a deleted tenant, that its
export restores into a new id but not its own, and how the last export is dated.
`workers/app/test/hosted.test.js` records both routes before they act and refuses them on a failed
record. `tests/test_hosted_script.py` holds the subcommand's confirmation.

## Pros and Cons of the Options

### A new permanent status `deleted`

* Good, because the row the policy keeps (schedule, run cap, allowance) stays, and the id stays
  taken.
* Good, because the tick, the backup and the routes already branch on a tenant's status.
* Bad, because every check that admits a registered tenant must also refuse this status.

### Delete the tenant's `tenants` row

* Good, because the registry holds nothing more of the tenant than its runs, spend and audit rows.
* Bad, because the id becomes free, and a later `register` of it would inherit those rows and
  share the old tenant's export keys.
* Bad, because it removes the schedule the policy says is kept.

### Reuse `paused`

* Good, because it needs no new status.
* Bad, because `register` resumes a paused tenant, and a paused tenant's routes, invites and
  address still work, so a deletion could be undone by accident.

### Leave the exports to the bucket's lifecycle

* Good, because the Worker keeps no write path into the bucket beyond the backup's own puts.
* Good, because it is what `privacy.retention` already promises.
* Bad, because the deleted data is in R2 for up to about `backup_days` and a day.

### Delete the tenant's exports at once

* Good, because nothing of the tenant stays anywhere after the command.
* Bad, because a mistaken deletion could not be undone.
* Bad, because the Worker would delete across every day's folder of the bucket, a new destructive
  path for the one copy of every tenant outside its object.

### Restoring a deleted tenant's export refused in code

* Good, because a reader's deleted data could not be brought back by mistake.
* Bad, because an operator's mistaken deletion could not be undone, and the code cannot tell a
  mistake from a reader's request.

## More Information

* The product owner decided the status, what is kept and deleted, R2's lifecycle and the restore
  rule on 2026-12-01, and accepted this record the same day.
* `privacy.deletion` and `privacy.retention` describe this behaviour unchanged, so the policy's
  text and `updated` stay as they are.
* ADR-0028 (a tenant's Durable Object), ADR-0030 (the registry), ADR-0034 (the silent drop),
  ADR-0041 and ADR-0045 (the backup), ADR-0056 (the audit log).
