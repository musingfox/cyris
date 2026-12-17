---
status: superseded by [ADR-0109](0109-the-inbox-gives-no-notice-for-an-unread-forward.md)
date: 2026-12-17
decision-makers: "the owner"
---

# A migration step may add a column to a hosted tenant's newsletter queue, which the mail store writes only once it is there

> Superseded by [ADR-0109](0109-the-inbox-gives-no-notice-for-an-unread-forward.md) (2026-12-18): the notice and its two columns were reverted; tenants migrated before the revert keep the columns, unused.

## Context and Problem Statement

A reader who forwards a newsletter as a PDF, an Outlook `.msg` or any attachment other than a
mail, or whose forward names no original sender, sees nothing: a run cannot read the forward's
sender, keeps the mail queued for `UNMATCHED_HOLD_DAYS` and then deletes it. The hosted Inbox
([ADR-0062](0062-a-hosted-reader-sees-their-newsletter-address-and-the-mail-waiting-there.md))
lists that mail but cannot say why it waits. To say so, a queued mail must carry why a run held
it and, for a mail forwarded with attachments, the media types `workers/newsletter/src/record.js`
could not read as the original message. Both are facts about one row of the tenant's
`newsletters` table.

[ADR-0063](0063-a-hosted-tenants-database-is-migrated-as-its-object-wakes.md) kept that table out
of every migration step, so that a tenant whose step fails still stores its mail: the email()
handler never rejects a message ([ADR-0034](0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md)),
so a mail the store refuses is lost. A test held every step to leaving the table alone, and
ADR-0063 says a step that changes it must decide again. This is that decision.

## Decision Drivers

* No mail is lost: a tenant whose earlier step failed still stores every message mailed to it.
* One list of steps, `migrations.json`, which both runtimes read (ADR-0063): no second path that
  changes a tenant's tables.
* No new home for state (`docs/architecture.md` §4): what is said about a queued mail lives and
  goes with that mail.
* Nothing reads a table on a shape a step does not expect (ADR-0016, ADR-0063).

## Considered Options

* Two nullable columns on `newsletters`, added by steps; the mail store writes its column only
  once the table has it, and the Inbox's read refuses while a step is failing.
* The same columns, written by the store whether or not the table has them.
* A table of its own for why a mail was held and which attachments it carried, which no step
  changes.
* The same columns, added by the mail store itself when the table lacks them.

## Decision Outcome

Chosen option: "two nullable columns, written only once the table has them", because it is the
only one that keeps every mail, changes the table through the one list of steps and keeps what is
said about a mail in that mail's row.

* `hosted_schema.sql` gives `newsletters` two columns: `held_reason`, which a hosted run writes with
  `held_at` the first time it holds a mail (`unread_forward`, `source_not_made` or `unmatched`), and
  `skipped_attachments`, the JSON list of media types `record.js` keeps for a mail none of whose
  attachments it read as the original message, never a part's name or content. Steps
  `0008_newsletters_held_reason` and `0009_newsletters_skipped_attachments` add them to a tenant
  created before, one column a step, each with the precondition that the column is missing. On a
  self-hosted D1 or a local install there is no `newsletters` table, so each step is recorded and
  runs nothing.
* The mail store (`storeNewsletter`, `workers/app/src/tenant_inbound.js`) writes
  `skipped_attachments` only when the record lists a type and the table has the column. A tenant
  whose earlier step failed lacks it, and its mail is stored without the list.
* `workers/app/test/tenant_migrations.test.js` no longer forbids every step that names the queue: it
  allows a step that names it only when that step adds one `TEXT` column whose precondition is that
  the column is missing, and still stores a mail that lists a type, without its list, on a stuck
  tenant whose queue has the old shape.
* The Inbox's read of the queue (`TenantDb.inbox`) selects both columns, so it now tries the
  migration first and, while a step still fails, refuses with the step's reason, as a settings or
  sources read does. Before, it read the queue on any tenant.
* `held_reason` is written only by the run, through its gateway, which a stuck tenant refuses
  before any write, so the store never needs that column.

### Consequences

* Good, because the reader's Inbox says why a forward of theirs will not reach an issue, and how
  to forward it again, with nothing mailed or posted.
* Good, because a stuck tenant still stores every mail, as ADR-0063 promised.
* Bad, because a mail stored while a step was failing has no list: once the tenant is migrated and
  a run holds it as an unread forward, its card says the sender could not be read rather than that
  the attachment's type is not supported.
* Bad, because a stuck tenant's Inbox no longer loads until its step is fixed; its settings page
  already did not.
* Bad, because the store reads the table's columns once for each mail that lists a type.
* Neutral, because a mail held before this change has `held_at` and no `held_reason`, and a run
  writes neither again, so it shows no notice; it is deleted within `UNMATCHED_HOLD_DAYS`.
* Neutral, because a later step may add another column to the queue under the same rule, and one
  that does anything else to it must decide again.

### Confirmation

`workers/app/test/tenant_migrations.test.js` migrates an old tenant's queue to both columns, stores
a mail with a list on a stuck tenant whose queue lacks them, holds every step that names the queue
to adding one column, and refuses the Inbox's read with the step's reason.
`workers/app/test/hosted_inbound.test.js` stores a forwarded PDF's type and nothing of its name.
`tests/test_tenant_newsletter_source.py` holds a run to writing each reason with its stamp.

## Pros and Cons of the Options

### Two nullable columns, written only once the table has them

* Good, because no mail is refused, whatever step fails.
* Good, because the columns arrive through `migrations.json`, as every other change does.
* Bad, because the store must read whether the column is there.

### The same columns, written by the store whether or not the table has them

* Good, because the store stays one fixed statement.
* Bad, because a tenant whose earlier step failed refuses every mail, and the email() handler
  drops a refused mail for good.

### A table of its own, which no step changes

* Good, because ADR-0063's rule would hold unchanged: `hosted_schema.sql` creates the table on any
  tenant and no step touches the queue.
* Bad, because it is a second home for facts about one mail, whose rows the ack, the eviction of a
  full queue and the hold's end must each delete by the mail's id, or they outlive it.

### The same columns, added by the mail store itself

* Good, because a stuck tenant would get the column too.
* Bad, because it is a second path that changes a tenant's tables, outside the one list of steps
  ADR-0063 keeps, run on whatever shape the failing step left.

## More Information

* `docs/architecture.md` §4 records the two columns and the rule a step that changes the queue
  keeps; `docs/hosted-tenants.md` *The reader's inbox* says what the reader sees.
* What each hold reason means is `newsletter_worker_source.py`'s `HOLD_*` constants and the
  `newsletters` comment in `hosted_schema.sql`.
