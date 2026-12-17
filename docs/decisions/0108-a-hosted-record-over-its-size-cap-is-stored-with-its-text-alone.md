---
status: accepted
date: 2026-12-17
decision-makers: "the owner"
---

# A hosted record over its size cap is stored with its text alone before it is dropped

## Context and Problem Statement

[ADR-0034](0034-a-hosted-tenants-newsletters-arrive-at-a-random-address.md) drops a record over
1 MiB (`MAX_RECORD_BYTES`, `workers/app/src/hosted_inbound.js`). A mail forwarded as an
attachment carries the original's html and its text in one record
(`workers/newsletter/src/record.js`), so an html-only original of well under 1 MiB of its own can
make a record past the cap. The reader then sees nothing: the mail is accepted and discarded.

## Decision Drivers

* A reader's forward should not vanish when the issue it carries is still readable.
* `MAX_RECORD_BYTES` stays under a Durable Object's 2 MB row.

## Considered Options

* Store the record with its html cleared when that brings it under the cap; drop it otherwise.
* Truncate the html to fit.
* Keep dropping the record.

## Decision Outcome

Chosen option: "Store the record with its html cleared", because the text is what a run reads for
an issue's content, and a cut html is broken markup that no reader of the queue can use.

### Consequences

* Good, because an oversized forward still becomes an article.
* Bad, because with no html the run finds no link on the sender's host, so the article falls back
  to its `newsletter:` URL or the source's homepage.
* Neutral, because a record whose text is empty, or still over the cap, is dropped as before.

### Confirmation

`workers/app/test/hosted_inbound.test.js` holds both outcomes.
