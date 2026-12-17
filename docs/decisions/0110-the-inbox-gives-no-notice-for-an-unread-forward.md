---
status: accepted
date: 2026-12-18
decision-makers: "the owner"
---

# The Inbox gives no notice for an unread forward, and the queue keeps no reason for a hold

## Context and Problem Statement

[ADR-0107](0107-a-step-may-add-a-column-to-a-hosted-tenants-newsletter-queue.md) (PR #312) let a
hosted reader's Inbox say why a forward of theirs was not read: an attachment type Cyris does not
read, or no original sender found. It added `held_reason` and `skipped_attachments` to a tenant's
`newsletters` table by migration steps `0008_newsletters_held_reason` and
`0009_newsletters_skipped_attachments`, made the mail store write a column only once the table had
it, relaxed the guard that kept every step off the queue, and made the Inbox read refuse on a
tenant whose migration had stalled. It was deployed on 2026-12-17 and reverted the next day.

## Decision Drivers

* A mail forwarded as an attachment is a reader's habit, not the way a newsletter is sent; reading
  it is kept, at the edge (`workers/newsletter/src/record.js`), but a notice for it is not worth
  its cost.
* The notice spread across the run, the tenant's object, the Inbox and the catalogs, and was the
  only reason a step touched the newsletter queue.

## Considered Options

* Keep the notice (ADR-0107).
* Revert it, and leave the two columns where steps already added them.
* Revert it, and add steps that drop the two columns.

## Decision Outcome

Chosen option: "Revert it, and leave the two columns", because a step that drops them would touch
the queue again, which [ADR-0063](0063-a-hosted-tenants-database-is-migrated-as-its-object-wakes.md)
keeps every step from doing, and two nullable columns nothing reads or writes cost nothing.

### Consequences

* Good, because no step touches the newsletter queue, and the Inbox reads a stalled tenant's mail
  as before.
* Bad, because a reader whose forward is not read again sees nothing until it expires.
* Neutral, because a tenant migrated between the deploy and the revert keeps `held_reason` and
  `skipped_attachments` (NULL, unused) and the two step ids in `schema_migrations`, which both
  runners leave alone; a later step must not reuse either id.
